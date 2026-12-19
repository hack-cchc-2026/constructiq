"""Servicio de replanificacion: versiones, eventos, propuestas, aprobacion humana.

- Cada evento opera sobre el ultimo programa APROBADO.
- Idempotencia: un evento con id ya procesado se ignora.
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

import json
import sqlite3
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from constructiq.agents.logistics_port import SimulatedLogisticsAdapter
from constructiq.agents.orchestrator import Orchestrator
from constructiq.agents.tools import Workspace
from constructiq.domain.exceptions import StaleProposalError
from constructiq.domain.models import ApprovalStatus, DisruptionEvent, Project, Proposal, Schedule
from constructiq.planning.replanning import EngineConfig, optimize_scenario


class ReplanningService:
    def __init__(self, project: Project, cfg: EngineConfig | None = None, db_path: str | None = None, llm=None):
        self.cfg = cfg or EngineConfig()
        self.ws = Workspace(project=project)
        self.proposals: dict[str, Proposal] = {}
        self.processed_events: set[str] = set()
        self.history: list[dict] = []
        self.lock = threading.Lock()
        self.llm = llm
        self.state_sources: dict[str, Callable[[], Any]] = {}
        self.approval_listeners: list[Callable[[dict], None]] = []
        self.db = sqlite3.connect(db_path, check_same_thread=False) if db_path else None
        if self.db:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS versions(project_id TEXT, version INT, created TEXT, project TEXT,
                    schedule TEXT, PRIMARY KEY(project_id, version));
                CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, project_id TEXT, payload TEXT, received TEXT);
                CREATE TABLE IF NOT EXISTS proposals(id TEXT PRIMARY KEY, project_id TEXT, status TEXT, payload TEXT);
                CREATE TABLE IF NOT EXISTS decisions(proposal_id TEXT, alternative_id TEXT, status TEXT, user TEXT,
                    at TEXT);""")

    # -------------------------------------------------------------- estado externo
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

    def submit_events(self, events: list[DisruptionEvent], cut_h: int | None = None,
                      time_budget_s: float | None = None) -> Proposal:
        if self.db:
            for e in events:
                self.db.execute("INSERT OR IGNORE INTO events VALUES (?,?,?,?)",
                                (e.id, self.ws.project.id, e.model_dump_json(), _now()))
            self.db.commit()
        version_at_start = self.ws.project.version
        snap_at_start = self._snapshot()
        orch = Orchestrator(self.ws, self.cfg, llm=self.llm, processed_event_ids=self.processed_events)
        prop = orch.handle(events, cut_h=cut_h, time_budget_s=time_budget_s)
        prop.state_snapshot = snap_at_start
        with self.lock:
            if self.ws.project.version != version_at_start:
                prop.status = ApprovalStatus.SUPERSEDED  # llego una aprobacion/cambio mientras se calculaba
            elif prop.status == ApprovalStatus.PROPOSED and self._snapshot() != snap_at_start:
                prop.status = ApprovalStatus.SUPERSEDED  # cambio el estado externo durante el calculo
                prop.summary += "\nEl estado externo cambio durante el calculo: recalcular."
            for other in self.proposals.values():
                if other.status == ApprovalStatus.PROPOSED and prop.status == ApprovalStatus.PROPOSED:
                    other.status = ApprovalStatus.SUPERSEDED
                    self._save_proposal(other)
            self.proposals[prop.id] = prop
            self._scenario_projects = dict(self.ws.scenario_projects)
            prop_projects = {a.id: self.ws.scenario_projects.get(a.id) for a in prop.alternatives}
            self._proposal_projects = getattr(self, "_proposal_projects", {})
            self._proposal_projects[prop.id] = prop_projects
        self._save_proposal(prop)
        return prop

    def approve(self, proposal_id: str, alternative_id: str, user: str) -> Schedule:
        with self.lock:
            prop = self.proposals[proposal_id]
            if prop.status != ApprovalStatus.PROPOSED:
                raise StaleProposalError(f"propuesta en estado {prop.status.value}")
            if prop.source_version != self.ws.project.version:
                prop.status = ApprovalStatus.EXPIRED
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
                    self._save_proposal(prop)
                    raise StaleProposalError(f"cambio el estado de {sorted(changed)} desde que se calculo la "
                                             "propuesta: debe recalcularse")
            alt = next(a for a in prop.alternatives if a.id == alternative_id)
            if not alt.approvable:
                raise StaleProposalError(f"alternativa {alternative_id} no aprobable: "
                                         f"falta {alt.missing_evidence} / verificacion {alt.schedule.verification_status.value}")
            proj = self._proposal_projects[proposal_id][alternative_id]
            new_version = self.ws.project.version + 1
            self.ws.project = proj.model_copy(update={"version": new_version})
            self.ws.approved = alt.schedule.model_copy(update={"project_version": new_version})
            self._refresh_logistics()
            prop.status = ApprovalStatus.APPROVED
            prop.decided_by = user
            self.history.append({"version": new_version, "action": "approve", "proposal": proposal_id,
                                 "alternative": alternative_id, "user": user, "makespan_h": alt.makespan_h})
            if self.db:
                self.db.execute("INSERT INTO decisions VALUES (?,?,?,?,?)",
                                (proposal_id, alternative_id, "APPROVED", user, _now()))
            self._save_proposal(prop)
            self._save_version()
            info = {"version": new_version, "project": self.ws.project, "schedule": self.ws.approved,
                    "proposal_id": proposal_id, "alternative_id": alternative_id, "user": user}
        # fuera del candado: un suscriptor que falla no revierte la decision humana ya registrada
        for listener in list(self.approval_listeners):
            try:
                listener(info)
            except Exception as exc:
                self.history.append({"version": new_version, "action": "listener_error", "error": repr(exc)[:300]})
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

    def reject(self, proposal_id: str, user: str, reason: str = "") -> Proposal:
        with self.lock:
            prop = self.proposals[proposal_id]
            if prop.status != ApprovalStatus.PROPOSED:
                raise StaleProposalError(f"propuesta en estado {prop.status.value}")
            prop.status = ApprovalStatus.REJECTED
            prop.decided_by = user
            self.history.append({"version": self.ws.project.version, "action": "reject", "proposal": proposal_id,
                                 "user": user, "reason": reason})
            self._save_proposal(prop)
            return prop


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
