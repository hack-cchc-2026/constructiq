"""Servicio de replanificacion: versiones, eventos, propuestas, aprobacion humana.

- Cada evento opera sobre el ultimo programa APROBADO.
- Registro de eventos: un evento queda APLICADO solo cuando se aprueba una propuesta que lo
  incluye. Los eventos de propuestas reemplazadas, rechazadas, vencidas o fallidas siguen
  ABIERTOS y se arrastran a la siguiente replanificacion (el hecho sigue ocurriendo).
- Idempotencia: un evento aplicado con el mismo contenido se ignora; uno con el mismo id y
  contenido distinto es una correccion (se reemplaza si aun no se aplico; si ya se aplico va a
  revision manual). Un error durante el calculo no marca el evento: se puede reintentar.
- Una propuesta solo es aprobable si su version de origen sigue vigente (si no: EXPIRED).
- Una nueva propuesta deja SUPERSEDED a las propuestas pendientes anteriores.
- Aprobaciones concurrentes: un candado garantiza que solo una gana.
- Estado externo: cada propuesta guarda las versiones de las fuentes registradas (inventario,
  logistica). Si alguna cambio, la propuesta vence y debe recalcularse.
- Tras aprobar, los puertos externos siguen conectados (se les avisa del nuevo programa) y se
  notifica a los suscriptores para que concilien su estado.
- Persistencia opcional en SQLite (JSON de modelos Pydantic).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from contextlib import nullcontext
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

from constructiq.agents.llm import provider_from_env
from constructiq.agents.logistics_port import SimulatedLogisticsAdapter
from constructiq.agents.orchestrator import Orchestrator
from constructiq.agents.tools import Workspace
from constructiq.agents.harness import RunState, RunTracker
from constructiq.domain.exceptions import PermissionDeniedError, StaleProposalError
from constructiq.domain.integrity import proposal_hash, schedule_hash, sha256_hex
from constructiq.domain.models import ApprovalStatus, DisruptionEvent, Project, Proposal, Schedule
from constructiq.planning.replanning import EngineConfig, optimize_scenario

# SUPERSEDED: reemplazado por otro evento (actualizacion posterior, duplicado o proveedor alternativo
# descartado) en una propuesta APROBADA; conserva su historial y no vuelve a los calculos.
EventState = Literal["RECEIVED", "OPEN", "NEEDS_EVIDENCE", "APPLIED", "SUPERSEDED"]
OPEN_STATES = ("RECEIVED", "OPEN", "NEEDS_EVIDENCE")


class EventRecord(BaseModel):
    id: str
    fingerprint: str
    event: DisruptionEvent
    state: EventState = "RECEIVED"
    proposal_ids: list[str] = Field(default_factory=list)
    superseded_by: list[str] = Field(default_factory=list)
    received_order: int = 0
    updated: str = ""


def _reemplazados(prop: Proposal) -> dict[str, list[str]]:
    """Eventos que la conciliacion de la propuesta dejo fuera, con los que los reemplazan."""
    out: dict[str, list[str]] = {}
    for t in prop.trace:
        if t.get("type") != "decision" or t.get("action") != "conciliacion_evento":
            continue
        d = t.get("detail") or {}
        if d.get("tipo") == "duplicado_exacto":
            out[d["evento"]] = [d["igual_a"]]
        elif d.get("tipo") == "actualizacion_posterior":
            out[d["reemplazado"]] = list(d["por"])
        elif d.get("tipo") == "proveedores_alternativos":
            for x in d["descartados"]:
                out[x] = [d["rige"]]
    return out


def fingerprint(ev: DisruptionEvent) -> str:
    """Huella SHA-256 completa del contenido del evento (sin la hora de recepcion)."""
    payload = ev.model_dump(mode="json", exclude={"received_at"})
    return sha256_hex(payload)


def _legacy_fingerprint(ev: DisruptionEvent) -> str:
    payload = ev.model_dump(mode="json", exclude={"received_at"})
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def _same_event(stored: str, ev: DisruptionEvent, fp: str) -> bool:
    """Compatibilidad: los registros guardados antes usaban 16 hex de otro JSON."""
    return stored == fp or (len(stored) == 16 and stored == _legacy_fingerprint(ev))


class ReplanningService:
    def __init__(self, project: Project, cfg: EngineConfig | None = None, db_path: str | None = None, llm=None):
        self.cfg = cfg or EngineConfig()
        self.ws = Workspace(project=project)
        self.proposals: dict[str, Proposal] = {}
        # restricciones del jefe de obra con que se calculo cada propuesta (analisis ampliado las conserva)
        self.proposal_constraints: dict[str, Any] = {}
        self.events: dict[str, EventRecord] = {}
        self._proposal_projects: dict[str, dict] = {}
        self.history: list[dict] = []
        self.lock = threading.Lock()
        self.approval_context = nullcontext
        self.approval_guard = None
        # Sin proveedor explicito, el del entorno (CONSTRUCTIQ_LLM); si falta configuracion o la
        # clave, NullProvider: respaldo determinista, y la propuesta lo declara en llm_status.
        self.llm = llm if llm is not None else provider_from_env("chat")
        self.state_sources: dict[str, Callable[[], Any]] = {}
        self.approval_listeners: list[Callable[[dict], None]] = []
        self.runs: dict[str, RunTracker] = {}  # propuesta -> corrida del harness que la produjo
        self.db = sqlite3.connect(db_path, check_same_thread=False) if db_path else None
        if self.db:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS versions(project_id TEXT, version INT, created TEXT, project TEXT,
                    schedule TEXT, PRIMARY KEY(project_id, version));
                CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, project_id TEXT, payload TEXT, received TEXT);
                CREATE TABLE IF NOT EXISTS proposals(id TEXT PRIMARY KEY, project_id TEXT, status TEXT, payload TEXT);
                CREATE TABLE IF NOT EXISTS decisions(proposal_id TEXT, alternative_id TEXT, status TEXT, user TEXT,
                    at TEXT);
                CREATE TABLE IF NOT EXISTS event_ledger(id TEXT, project_id TEXT, state TEXT, payload TEXT,
                    PRIMARY KEY(project_id, id));""")

    @property
    def processed_events(self) -> set[str]:
        """Compatibilidad: eventos ya aplicados al programa vigente."""
        return {i for i, r in self.events.items() if r.state == "APPLIED"}

    @classmethod
    def resume(cls, db_path: str, project_id: str, cfg: EngineConfig | None = None, llm=None) -> ReplanningService:
        """Reanuda tras un reinicio: ultima version aprobada y registro de eventos. Las propuestas
        pendientes quedan EXPIRED (sus escenarios no se persisten); sus eventos siguen abiertos."""
        db = sqlite3.connect(db_path)
        row = db.execute("SELECT project, schedule FROM versions WHERE project_id=? ORDER BY version DESC LIMIT 1",
                         (project_id,)).fetchone()
        if row is None:
            raise ValueError(f"no hay versiones guardadas del proyecto {project_id}")
        svc = cls(Project.model_validate_json(row[0]), cfg, db_path=db_path, llm=llm)
        svc.ws.approved = Schedule.model_validate_json(row[1])
        for (payload,) in db.execute("SELECT payload FROM event_ledger WHERE project_id=?", (project_id,)):
            rec = EventRecord.model_validate_json(payload)
            svc.events[rec.id] = rec
        for pid, payload in db.execute("SELECT id, payload FROM proposals WHERE project_id=? AND status=?",
                                       (project_id, ApprovalStatus.PROPOSED.value)):
            prop = Proposal.model_validate_json(payload)
            prop.status = ApprovalStatus.EXPIRED
            svc._mark(prop, RunState.EXPIRED, "reinicio_del_servicio")
            svc.proposals[pid] = prop
            svc._save_proposal(prop)
        db.close()
        svc.history.append({"version": svc.ws.project.version, "action": "resume"})
        return svc

    # -------------------------------------------------------------- estado externo
    def register_approval_guard(self, context, guard) -> None:
        """Adquirir primero el candado del proveedor, igual que en el puente."""
        self.approval_context = context
        self.approval_guard = guard

    def register_state_source(self, name: str, version_fn: Callable[[], Any]) -> None:
        """Registra una fuente externa (p.ej. inventario) cuya version debe seguir vigente al aprobar."""
        self.state_sources[name] = version_fn

    def on_approved(self, listener: Callable[[dict], None]) -> None:
        """``listener({'version', 'project', 'schedule', 'proposal_id', 'alternative_id', 'user'})``."""
        self.approval_listeners.append(listener)

    def _snapshot(self) -> dict[str, str]:
        """Versiones vigentes. Una fuente que falla queda marcada y bloquea la aprobacion."""
        snap = {"project_version": str(self.ws.project.version)}
        port = self.ws.logistics
        sources = dict(self.state_sources)
        if port is not None and callable(getattr(port, "state_version", None)):
            sources.setdefault("logistics", port.state_version)
        for name, fn in sources.items():
            try:
                snap[name] = str(fn())
            except Exception as exc:  # la fuente no responde: no se puede confirmar el estado
                snap[name] = f"<no disponible: {type(exc).__name__}>"
        return snap

    # -------------------------------------------------------------- persistencia
    def _save_version(self):
        if self.db and self.ws.approved:
            self.db.execute("INSERT OR REPLACE INTO versions VALUES (?,?,?,?,?)",
                            (self.ws.project.id, self.ws.project.version, _now(),
                             self.ws.project.model_dump_json(), self.ws.approved.model_dump_json()))
            self.db.commit()

    def _save_event(self, rec: EventRecord):
        rec.updated = _now()
        if self.db:
            self.db.execute("INSERT OR REPLACE INTO event_ledger VALUES (?,?,?,?)",
                            (rec.id, self.ws.project.id, rec.state, rec.model_dump_json()))
            self.db.commit()

    def _save_proposal(self, p: Proposal):
        if self.db:
            self.db.execute("INSERT OR REPLACE INTO proposals VALUES (?,?,?,?)",
                            (p.id, p.project_id, p.status.value, p.model_dump_json()))
            self.db.commit()

    # -------------------------------------------------------------- flujo
    def generate_baseline(self, time_s: float | None = None) -> Schedule:
        r = optimize_scenario(self.ws.project, None, self.cfg, label="base", time_s=time_s,
                              objectives=("makespan", "cost"))
        if r.schedule is None:
            raise RuntimeError("no fue posible generar un programa base factible verificado")
        self.ws.approved = r.schedule
        self.history.append({"version": self.ws.project.version, "action": "baseline",
                             "makespan_h": r.schedule.makespan_h, "trace": r.trace})
        self._save_version()
        return r.schedule

    def _register(self, events: list[DisruptionEvent]) -> tuple[list[str], list[str], int]:
        """Incorpora eventos al registro.
        Devuelve (duplicados_aplicados, correcciones_bloqueadas, n_novedades)."""
        dup, blocked, news = [], [], 0
        for e in events:
            fp = fingerprint(e)
            rec = self.events.get(e.id)
            if rec is None:
                rec = EventRecord(id=e.id, fingerprint=fp, event=e, received_order=len(self.events))
                self.events[e.id] = rec
                news += 1
            elif _same_event(rec.fingerprint, e, fp):
                if rec.state in ("APPLIED", "SUPERSEDED"):
                    dup.append(e.id)
                continue
            elif rec.state in ("APPLIED", "SUPERSEDED"):
                blocked.append(e.id)
                self.history.append({"version": self.ws.project.version, "action": "correccion_bloqueada",
                                     "event": e.id, "reason": "el evento ya se aplico en una version aprobada"})
                continue
            else:
                self.history.append({"version": self.ws.project.version, "action": "evento_corregido",
                                     "event": e.id, "old": rec.fingerprint, "new": fp})
                rec.event, rec.fingerprint, rec.state = e, fp, "RECEIVED"
                news += 1
            self._save_event(rec)
        return dup, blocked, news

    def open_events(self) -> list[DisruptionEvent]:
        return [r.event for r in sorted(self.events.values(), key=lambda r: r.received_order)
                if r.state in OPEN_STATES]

    def submit_events(self, events: list[DisruptionEvent], cut_h: int | None = None,
                      time_budget_s: float | None = None, constraints=None, *, cfg: EngineConfig | None = None,
                      supersede_previous: bool = True, recompute: bool = False) -> Proposal:
        """Replanifica con los eventos nuevos MAS los eventos abiertos anteriores.
        ``constraints``: restricciones del jefe de obra (FeedbackConstraints).
        ``cfg``: configuracion del motor para este calculo (None = la del servicio).
        ``recompute``: recalcula aunque los eventos ya tengan una propuesta vigente (analisis ampliado
        pedido por el jefe de obra), en vez de la respuesta idempotente de un reenvio.
        ``supersede_previous=False``: la propuesta nueva no deja SUPERSEDED a las vigentes; aprobar
        cualquiera deja vencidas a las demas por version."""
        if self.db:
            for e in events:
                self.db.execute("INSERT OR IGNORE INTO events VALUES (?,?,?,?)",
                                (e.id, self.ws.project.id, e.model_dump_json(), _now()))
            self.db.commit()
        if self.ws.approved is None:
            raise ValueError("no existe programa aprobado sobre el cual replanificar")
        with self.lock:
            dup, blocked, news = self._register(events)
            batch = self.open_events()
            if events and news == 0 and not blocked and not recompute:
                # reenvio sin informacion nueva (p.ej. reintento de red): respuesta idempotente
                active = next((p for p in self.proposals.values() if p.status == ApprovalStatus.PROPOSED
                               and set(e.id for e in events) <= set(p.event_ids)), None)
                if active is not None:
                    self.history.append({"version": self.ws.project.version, "action": "reenvio_idempotente",
                                         "events": [e.id for e in events], "proposal": active.id})
                    return active
                if dup and len(dup) == len(events):
                    batch = []
        if not batch:
            status = ApprovalStatus.MANUAL_REVIEW if blocked else ApprovalStatus.NO_ACTION_NEEDED
            msg = (f"Correccion de eventos ya aplicados ({', '.join(blocked)}): requiere revision manual."
                   if blocked else f"Eventos ya aplicados al programa vigente ({', '.join(dup)}): sin cambios.")
            prop = self._plain_proposal(status, [*blocked, *dup], msg)
            with self.lock:
                self.proposals[prop.id] = prop
            self._save_proposal(prop)
            return prop
        version_at_start = self.ws.project.version
        snap_at_start = self._snapshot()
        orch = Orchestrator(self.ws, cfg or self.cfg, llm=self.llm, processed_event_ids=self.processed_events)
        try:
            prop = orch.handle(batch, cut_h=cut_h, time_budget_s=time_budget_s, constraints=constraints)
        except Exception as exc:
            # el evento no queda marcado: se puede reintentar
            self.history.append({"version": version_at_start, "action": "fallo_calculo",
                                 "events": [e.id for e in batch], "error": repr(exc)[:300],
                                 "run_id": orch.run.run_id if orch.run else None})
            raise
        prop.state_snapshot = snap_at_start
        if orch.run is not None:
            self.runs[prop.id] = orch.run
        with self.lock:
            if self.ws.project.version != version_at_start:
                prop.status = ApprovalStatus.SUPERSEDED  # llego una aprobacion/cambio mientras se calculaba
                self._mark(prop, RunState.SUPERSEDED, "version_cambio_durante_calculo")
            elif prop.status == ApprovalStatus.PROPOSED and self._snapshot() != snap_at_start:
                prop.status = ApprovalStatus.SUPERSEDED  # cambio el estado externo durante el calculo
                prop.summary += "\nEl estado externo cambio durante el calculo: recalcular."
                self._mark(prop, RunState.SUPERSEDED, "estado_externo_cambio_durante_calculo")
            for other in self.proposals.values() if supersede_previous else ():
                if other.status == ApprovalStatus.PROPOSED and prop.status == ApprovalStatus.PROPOSED:
                    other.status = ApprovalStatus.SUPERSEDED
                    self._mark(other, RunState.SUPERSEDED, f"reemplazada_por_{prop.id}")
                    self._save_proposal(other)
            if prop.status == ApprovalStatus.PROPOSED:
                self._mark(prop, RunState.PENDING_APPROVAL, "esperar_decision_humana")
            prop.content_hash = proposal_hash(prop)
            self.proposals[prop.id] = prop
            if constraints is not None:
                self.proposal_constraints[prop.id] = constraints
            self._proposal_projects[prop.id] = {a.id: self.ws.scenario_projects.get(a.id) for a in prop.alternatives}
            used = set(prop.event_ids) if prop.status not in (ApprovalStatus.NEEDS_EVIDENCE,
                                                                ApprovalStatus.MANUAL_REVIEW) else set()
            # reemplazados por la conciliacion: siguen abiertos (y ligados a la propuesta) hasta que una
            # aprobacion confirme el reemplazo; si la propuesta se rechaza o vence, se vuelven a conciliar
            reemplazados = set(_reemplazados(prop)) if used else set()
            for e in batch:
                rec = self.events[e.id]
                if rec.state in ("APPLIED", "SUPERSEDED"):
                    continue
                rec.state = "OPEN" if e.id in used | reemplazados else "NEEDS_EVIDENCE"
                if e.id in used | reemplazados:
                    rec.proposal_ids.append(prop.id)
                self._save_event(rec)
        self._save_proposal(prop)
        return prop

    def replan(self, cut_h: int | None = None, constraints=None, time_budget_s: float | None = None) -> Proposal:
        """Recalcula con los eventos abiertos (p.ej. tras un rechazo con nuevas restricciones)."""
        return self.submit_events([], cut_h=cut_h, time_budget_s=time_budget_s, constraints=constraints)

    def _plain_proposal(self, status: ApprovalStatus, event_ids: list[str], summary: str) -> Proposal:
        import uuid

        a = self.ws.approved
        return Proposal(id=f"PR-{uuid.uuid4().hex[:8]}", project_id=self.ws.project.id,
                        source_version=self.ws.project.version, event_ids=event_ids,
                        baseline_makespan_h=a.makespan_h, passive_makespan_h=a.makespan_h, original_schedule=a,
                        alternatives=[], status=status, expires_at_version=self.ws.project.version,
                        summary=summary)

    # ------------------------------------------------------------------ harness: ciclo de vida
    def _mark(self, prop: Proposal, to: RunState, action: str, actor: str = "system", result: str = "") -> None:
        """Registra la transicion en la corrida de la propuesta (si la produjo este servicio) y en su traza."""
        run = self.runs.get(prop.id)
        if run is None:  # propuesta calculada por otro servicio o cargada tras reiniciar
            run = RunTracker.from_trace(prop.project_id, prop.trace)
            if run is not None:
                run.proposal_id = prop.id
                self.runs[prop.id] = run
        if run is None or run.state == to:
            return
        if not run.can(to):
            self.history.append({"version": self.ws.project.version, "action": "transicion_no_permitida",
                                 "proposal": prop.id, "from": run.state.value, "to": to.value})
            return
        rec = run.go(to, action, actor, result=result)
        prop.trace.append({"type": "transition", **rec.model_dump(mode="json")})

    def transitions(self, proposal_id: str) -> list[dict]:
        """Transiciones auditadas de la corrida que produjo la propuesta (para el panel)."""
        run = self.runs.get(proposal_id)
        return run.dump() if run else [t for t in self.proposals[proposal_id].trace if t.get("type") == "transition"]

    def proposal_projects(self, proposal_id: str) -> dict[str, Project]:
        """Proyecto de cada alternativa de una propuesta (mapa nuevo; los proyectos no se copian)."""
        with self.lock:
            return dict(self._proposal_projects.get(proposal_id, {}))

    def register_external_proposal(self, proposal: Proposal, scenario_projects: dict[str, Project],
                                   supersede_previous: bool = False, constraints=None) -> Proposal:
        """Registra una propuesta calculada fuera de este servicio (p.ej. el puente de abastecimiento).

        Fija su huella de contenido y los proyectos por alternativa, sin tocar atributos privados.
        ``supersede_previous``: si la propuesta queda PROPOSED, las demás PROPOSED pasan a
        SUPERSEDED, igual que en ``submit_events``.
        """
        with self.lock:
            if supersede_previous and proposal.status == ApprovalStatus.PROPOSED:
                for other in self.proposals.values():
                    if other.id != proposal.id and other.status == ApprovalStatus.PROPOSED:
                        other.status = ApprovalStatus.SUPERSEDED
                        self._mark(other, RunState.SUPERSEDED, f"reemplazada_por_{proposal.id}")
                        self._save_proposal(other)
            proposal.content_hash = proposal_hash(proposal)
            self.proposals[proposal.id] = proposal
            if constraints is not None:
                self.proposal_constraints[proposal.id] = constraints
            self._proposal_projects[proposal.id] = dict(scenario_projects)
        self._save_proposal(proposal)
        return proposal

    def approve(self, proposal_id: str, alternative_id: str, user: str,
                expected_hash: str | None = None) -> Schedule:
        """Aplica la alternativa elegida por un humano.

        ``expected_hash``: huella que vio quien aprueba (``Proposal.content_hash``). Si se entrega y
        no coincide, o si el contenido guardado ya no corresponde a su huella, se rechaza.
        """
        actor = human_actor(user)  # un agente o el modelo de lenguaje no pueden aprobar
        with self.approval_context(), self.lock:
            prop = self.proposals[proposal_id]
            if prop.status != ApprovalStatus.PROPOSED:
                raise StaleProposalError(f"propuesta en estado {prop.status.value}")
            actual = proposal_hash(prop)
            if prop.content_hash is not None and actual != prop.content_hash:
                raise StaleProposalError("el contenido de la propuesta cambio desde que se calculo: recalcular")
            if expected_hash is not None and expected_hash != (prop.content_hash or actual):
                raise StaleProposalError("la propuesta aprobada no es la que se mostro (huella distinta)")
            if prop.source_version != self.ws.project.version:
                prop.status = ApprovalStatus.EXPIRED
                self._mark(prop, RunState.EXPIRED, "version_proyecto_cambio")
                self._save_proposal(prop)
                raise StaleProposalError("la version del proyecto cambio: propuesta vencida")
            now = self._snapshot()
            unavailable = [k for k, v in now.items() if v.startswith("<no disponible")]
            if unavailable:
                raise StaleProposalError(f"no se pudo confirmar el estado vigente de {unavailable}; reintentar")
            if prop.state_snapshot:
                changed = [k for k in set(prop.state_snapshot) | set(now)
                           if prop.state_snapshot.get(k) != now.get(k)]
                if changed:
                    prop.status = ApprovalStatus.EXPIRED
                    self._mark(prop, RunState.EXPIRED, "estado_externo_cambio", result=",".join(sorted(changed)))
                    self._save_proposal(prop)
                    raise StaleProposalError(f"cambio el estado de {sorted(changed)} desde que se calculo la "
                                             "propuesta: debe recalcularse")
            alt = next(a for a in prop.alternatives if a.id == alternative_id)
            if not alt.approvable:
                raise StaleProposalError(f"alternativa {alternative_id} no aprobable: "
                                         f"falta {alt.missing_evidence} / verificacion {alt.schedule.verification_status.value}")
            if self.approval_guard is not None:
                self.approval_guard(prop, alt)
            proj = self._proposal_projects[proposal_id][alternative_id]
            new_version = self.ws.project.version + 1
            self.ws.project = proj.model_copy(update={"version": new_version})
            self.ws.approved = alt.schedule.model_copy(update={"project_version": new_version})
            self._refresh_logistics()
            prop.status = ApprovalStatus.APPROVED
            prop.decided_by = user
            sched_hash = schedule_hash(self.ws.approved)
            self._mark(prop, RunState.APPROVED, "aprobar", actor,
                       result=f"{alternative_id} propuesta={prop.content_hash or actual} programa={sched_hash}")
            self._mark(prop, RunState.APPLIED, "aplicar_programa", result=f"version {new_version}")
            if self.approval_listeners:
                self._mark(prop, RunState.SYNC_PENDING, "notificar_suscriptores",
                           result=f"{len(self.approval_listeners)} suscriptor(es)")
            for eid in prop.event_ids:
                rec = self.events.get(eid)
                if rec is None:  # evento calculado por otro servicio (p.ej. el puente de abastecimiento)
                    continue
                rec.state = "APPLIED"
                self._save_event(rec)
            for eid, por in _reemplazados(prop).items():
                rec = self.events.get(eid)
                if rec is None or rec.state == "APPLIED":
                    continue
                rec.state, rec.superseded_by = "SUPERSEDED", por
                self._save_event(rec)
            self.history.append({"version": new_version, "action": "approve", "proposal": proposal_id,
                                 "alternative": alternative_id, "user": user, "makespan_h": alt.makespan_h,
                                 "proposal_hash": prop.content_hash or actual, "schedule_hash": sched_hash})
            if self.db:
                self.db.execute("INSERT INTO decisions VALUES (?,?,?,?,?)",
                                (proposal_id, alternative_id, "APPROVED", user, _now()))
            self._save_proposal(prop)
            self._save_version()
            info = {"version": new_version, "project": self.ws.project, "schedule": self.ws.approved,
                    "proposal_id": proposal_id, "alternative_id": alternative_id, "user": user}
        # fuera del candado: un suscriptor que falla no revierte la decision humana ya registrada
        sync_ok = True
        for listener in list(self.approval_listeners):
            try:
                listener(info)
            except Exception as exc:
                sync_ok = False
                self.history.append({"version": new_version, "action": "listener_error", "error": repr(exc)[:300]})
        if sync_ok:  # si un suscriptor fallo, queda en SYNC_PENDING para reintento
            with self.lock:
                self._mark(prop, RunState.MONITORING, "sincronizado")
                self._save_proposal(prop)
        return self.ws.approved

    def _refresh_logistics(self) -> None:
        """El adaptador simulado lee el proyecto: se recrea. Un puerto externo se conserva y, si
        lo implementa, recibe ``on_project_changed(project, schedule)``."""
        port = self.ws.logistics
        if port is None or type(port) is SimulatedLogisticsAdapter:
            self.ws.logistics = None
            return
        hook = getattr(port, "on_project_changed", None)
        if callable(hook):
            hook(self.ws.project, self.ws.approved)

    def reject(self, proposal_id: str, user: str, reason: str = "", category: str = "OTHER") -> Proposal:
        """Rechazo humano. Los eventos siguen abiertos; ``category`` en REJECTION_CATEGORIES."""
        if category not in REJECTION_CATEGORIES:
            raise ValueError(f"categoria de rechazo desconocida: {category}")
        with self.lock:
            prop = self.proposals[proposal_id]
            if prop.status != ApprovalStatus.PROPOSED:
                raise StaleProposalError(f"propuesta en estado {prop.status.value}")
            actor = human_actor(user)
            prop.status = ApprovalStatus.REJECTED
            prop.decided_by = user
            self._mark(prop, RunState.REJECTED, "rechazar", actor, result=f"{category}: {reason}"[:200])
            self.history.append({"version": self.ws.project.version, "action": "reject", "proposal": proposal_id,
                                 "user": user, "reason": reason, "category": category,
                                 "recommended": prop.recommended_id})
            self._save_proposal(prop)
            return prop


REJECTION_CATEGORIES = ("COST", "RESOURCE", "SAFETY", "CONTRACT", "DATA", "STABILITY", "PREFERENCE",
                        "OTHER")


def human_actor(user: str) -> str:
    """Las decisiones de aprobar o rechazar son solo humanas: rechaza identidades de agente o sistema."""
    u = (user or "").strip()
    if not u or u.split(":")[0].lower() in ("agent", "llm", "system", "bot", "auto"):
        raise PermissionDeniedError(f"solo una persona responsable puede decidir (usuario={user!r})")
    return u if u.startswith("human:") else f"human:{u}"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
