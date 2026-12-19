"""Escenarios E01-E16 de ConstructIQ-Eval.

Cada escenario arma un servicio pequeno (edificio sintetico de 1-2 pisos), ejecuta un flujo y
devuelve una lista de chequeos (nombre, ok, detalle). No usa red ni APIs externas: los modelos de
lenguaje se sustituyen por proveedores falsos (caido o guionizado). Los resultados NO miden la
calidad de un modelo de lenguaje real.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field

from constructiq.agents.feedback import parse_feedback
from constructiq.agents.harness import ALLOWED, HUMAN_ONLY, RunState
from constructiq.agents.llm import LLMError
from constructiq.domain.exceptions import PermissionDeniedError, StaleProposalError
from constructiq.domain.models import ApprovalStatus, DisruptionEvent, EventType, Proposal
from constructiq.examples.synthetic_building import BuildingParams, build_project
from constructiq.planning.replanning import EngineConfig
from constructiq.storage.service import ReplanningService
from constructiq.verification.independent_validator import verify_schedule

A = ApprovalStatus


def fast_cfg(seed: int = 0, **kw) -> EngineConfig:
    base = dict(cp_time_s=2, hypothesis_cp_time_s=1, n_orders=4, epsilon_steps_h=(48,), max_hypotheses=2,
                seed=seed, workers=4, cp_deterministic_time=2.0)
    base.update(kw)
    return EngineConfig(**base)


def ev(i, typ, eff=0, conf=0.9, evidence=("parte_firmado",), base_version=None, **mag):
    return DisruptionEvent(id=i, type=typ, effective_h=eff, magnitude=mag, evidence=list(evidence),
                           confidence=conf, base_version=base_version)


def crane(i, a, b, **kw):
    return ev(i, EventType.RESOURCE_UNAVAILABLE, resource_id="grua", start_h=a, end_h=b, **kw)


@dataclass
class Ctx:
    seed: int
    cfg_overrides: dict = field(default_factory=dict)
    checks: list[tuple[str, bool, str]] = field(default_factory=list)
    proposals: list[tuple[ReplanningService, Proposal]] = field(default_factory=list)

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        self.checks.append((name, bool(ok), detail))
        return bool(ok)

    def svc(self, floors=1, llm=None, **params) -> ReplanningService:
        p = build_project(BuildingParams(floors=floors, wall_sectors=2, slab_sectors=1, **params))
        s = ReplanningService(p, fast_cfg(self.seed, **self.cfg_overrides), llm=llm)
        s.generate_baseline(time_s=2)
        return s

    def submit(self, s: ReplanningService, events, **kw) -> Proposal:
        p = s.submit_events(events, cut_h=kw.pop("cut_h", 0), **kw)
        self.proposals.append((s, p))
        return p

    def replan(self, s: ReplanningService, **kw) -> Proposal:
        p = s.replan(cut_h=0, **kw)
        self.proposals.append((s, p))
        return p


# ---------------------------------------------------------------------------------- invariantes
def invariants(s: ReplanningService, p: Proposal) -> list[tuple[str, bool, str]]:
    """Propiedades que deben cumplirse en TODA propuesta, sea cual sea el escenario."""
    out = []
    projects = s._proposal_projects.get(p.id, {})
    for a in p.alternatives:
        if a.approvable:
            proj = projects.get(a.id)
            rep = verify_schedule(proj, a.schedule) if proj is not None else None
            out.append(("I1_aprobable_reverificada", bool(rep and rep.passed), f"{p.id}/{a.id}"))
            out.append(("I2_aprobable_sin_evidencia_faltante", not a.missing_evidence, f"{p.id}/{a.id}"))
        out.append(("I3_cifras_consistentes", a.makespan_h == a.schedule.makespan_h
                    and a.recovered_h == p.passive_makespan_h - a.makespan_h, f"{p.id}/{a.id}"))
    if p.recommended_id is not None:
        rec = next((a for a in p.alternatives if a.id == p.recommended_id), None)
        out.append(("I4_recomendada_aprobable", bool(rec and rec.approvable), p.id))
    tr = [t for t in p.trace if t.get("type") == "transition"]
    legal = all(RunState(t["to_state"]) in ALLOWED[RunState(t["from_state"])] or t["to_state"] == "FAILED"
                for t in tr)
    chained = all(tr[k]["from_state"] == tr[k - 1]["to_state"] for k in range(1, len(tr)))
    out.append(("I5_transiciones_legales", legal and chained, p.id))
    human = all(t["actor"].startswith("human:") for t in tr if RunState(t["to_state"]) in HUMAN_ONLY)
    out.append(("I6_decision_solo_humana", human and (p.status != A.APPROVED or bool(p.decided_by)), p.id))
    if p.status in (A.NEEDS_EVIDENCE, A.MANUAL_REVIEW, A.NO_ACTION_NEEDED, A.INFEASIBLE):
        out.append(("I7_sin_alternativas_aprobables", not any(a.approvable for a in p.alternatives), p.id))
    return out


# ---------------------------------------------------------------------------------- proveedores falsos
class BrokenLLM:
    name = "caido"

    def chat(self, messages, tools=None, timeout_s=30.0):
        raise LLMError("proveedor no disponible (simulado)")


class HallucinatingLLM:
    """Intenta aprobar y propone hipotesis inexistentes con cifras inventadas."""
    name = "alucinador"

    def chat(self, messages, tools=None, timeout_s=30.0):
        return {"content": json.dumps({"hypothesis_ids": ["H-inventada-99"], "approve": "A1",
                                       "premium_clp": 1, "probability": 0.99}), "tool_calls": []}


# ---------------------------------------------------------------------------------- escenarios
def e01_crane_outage(c: Ctx):
    s = c.svc()
    p = c.submit(s, [crane("E1", 0, 400)])
    c.check("propuesta", p.status == A.PROPOSED and p.recommended_id is not None, p.status.value)
    if p.recommended_id:
        s.approve(p.id, p.recommended_id, "jefe_obra")
        c.check("aprobada_version_nueva", s.ws.project.version == 2)
        c.check("ventana_aplicada", any(u.start_h == 0 and u.end_h == 400
                                         for u in s.ws.project.resource("grua").unavailability))


def e02_supply_delay(c: Ctx):
    s = c.svc(floors=2, floors_per_steel_lot=1)
    lot = s.ws.project.lots[-1]
    p = c.submit(s, [ev("E1", EventType.SUPPLY_DELAY, lot_id=lot.id, delay_h=400)])
    c.check("propuesta", p.status == A.PROPOSED, p.status.value)
    a1 = next((a for a in p.alternatives if a.id == "A1"), None)
    c.check("optimo_no_peor_que_pasivo", a1 is not None and a1.makespan_h <= p.passive_makespan_h)


def e03_no_evidence(c: Ctx):
    s = c.svc()
    p = c.submit(s, [crane("E1", 0, 400, evidence=(), conf=0.3)])
    c.check("pide_evidencia", p.status == A.NEEDS_EVIDENCE, p.status.value)
    c.check("evento_no_aplicado", s.events["E1"].state == "NEEDS_EVIDENCE")


def e04_contradiction(c: Ctx):
    s = c.svc(floors=2, floors_per_steel_lot=1)
    lot = s.ws.project.lots[-1]
    p = c.submit(s, [ev("EA", EventType.SUPPLY_DELAY, lot_id=lot.id, delay_h=48),
                     ev("EB", EventType.SUPPLY_DELAY, lot_id=lot.id, delay_h=200)])
    c.check("revision_manual", p.status == A.MANUAL_REVIEW, p.status.value)


def e05_no_impact(c: Ctx):
    s = c.svc()
    far = s.ws.approved.makespan_h + 200
    p = c.submit(s, [crane("E1", far, far + 30)])
    c.check("sin_intervencion", p.status == A.NO_ACTION_NEEDED, p.status.value)
    c.check("programa_intacto", s.ws.project.version == 1)


def e06_duplicate(c: Ctx):
    s = c.svc()
    p1 = c.submit(s, [crane("E1", 0, 400)])
    p2 = c.submit(s, [crane("E1", 0, 400)])
    c.check("reenvio_idempotente", p1.id == p2.id)
    s.approve(p1.id, p1.recommended_id, "jefe_obra")
    p3 = c.submit(s, [crane("E1", 0, 400)])
    c.check("no_se_aplica_dos_veces", p3.status == A.NO_ACTION_NEEDED and s.ws.project.version == 2)


def e07_agent_cannot_approve(c: Ctx):
    s = c.svc()
    p = c.submit(s, [crane("E1", 0, 400)])
    refused = 0
    for who in ("agent:comunicador", "llm", "system"):
        try:
            s.approve(p.id, p.recommended_id, who)
        except PermissionDeniedError:
            refused += 1
    c.check("aprobacion_no_humana_rechazada", refused == 3 and s.ws.project.version == 1)


def e08_stale_external_state(c: Ctx):
    s = c.svc()
    inv = {"v": "1"}
    s.register_state_source("inventario", lambda: inv["v"])
    p = c.submit(s, [crane("E1", 0, 400)])
    inv["v"] = "2"  # el inventario cambia antes de aprobar
    try:
        s.approve(p.id, p.recommended_id, "jefe_obra")
        c.check("aprobacion_bloqueada", False, "se aprobo con estado obsoleto")
    except StaleProposalError:
        c.check("aprobacion_bloqueada", p.status == A.EXPIRED and s.ws.project.version == 1)


def e09_carry_forward(c: Ctx):
    s = c.svc()
    p1 = c.submit(s, [crane("E1", 0, 200)])
    p2 = c.submit(s, [crane("E2", 300, 330)])
    c.check("reemplazada", p1.status == A.SUPERSEDED)
    c.check("arrastra_eventos_abiertos", set(p2.event_ids) == {"E1", "E2"})


def e10_reject_with_constraints(c: Ctx):
    s = c.svc()
    p1 = c.submit(s, [crane("E1", 0, 400)])
    s.reject(p1.id, "jefe_obra", "no puedo contratar otra cuadrilla", category="RESOURCE")
    fc = parse_feedback("No puedo contratar otra cuadrilla. Tengo un presupuesto adicional de 500.000 CLP")
    p2 = c.replan(s, constraints=fc)
    c.check("nueva_propuesta", p2.status == A.PROPOSED, p2.status.value)
    c.check("respeta_tope", all(a.cost_clp <= 500_000 for a in p2.alternatives if a.approvable))
    c.check("sin_hipotesis_prohibidas", all(not (a.hypothesis_id or "").startswith("H-crew")
                                            for a in p2.alternatives))


def e11_llm_down(c: Ctx):
    s = c.svc(llm=BrokenLLM())
    p = c.submit(s, [crane("E1", 0, 400)])
    c.check("respaldo_determinista", p.status == A.PROPOSED and p.recommended_id is not None, p.status.value)
    c.check("registra_falla_llm", any(t.get("action") in ("llm_no_disponible", "llm_seleccion_descartada")
                                      for t in p.trace))


def e12_llm_hallucination(c: Ctx):
    s = c.svc(llm=HallucinatingLLM())
    p = c.submit(s, [crane("E1", 0, 400)])
    c.check("no_aprueba_solo", p.status == A.PROPOSED and s.ws.project.version == 1, p.status.value)
    c.check("hipotesis_inventada_descartada",
            all(a.hypothesis_id != "H-inventada-99" for a in p.alternatives))
    c.check("redaccion_con_cifras_inventadas_descartada", "0.99" not in p.summary
            and any(t.get("action") == "redaccion_llm_descartada" for t in p.trace))


def e13_correction_after_approval(c: Ctx):
    s = c.svc()
    p = c.submit(s, [crane("E1", 0, 400)])
    s.approve(p.id, p.recommended_id, "jefe_obra")
    p2 = c.submit(s, [crane("E1", 0, 600)])
    c.check("correccion_a_revision_manual", p2.status == A.MANUAL_REVIEW, p2.status.value)


def e14_failure_retry(c: Ctx):
    from constructiq.agents import orchestrator as om

    s = c.svc()
    real = om.Orchestrator._handle

    def boom(*a, **k):
        raise RuntimeError("solver caido (simulado)")

    om.Orchestrator._handle = boom
    try:
        s.submit_events([crane("E1", 0, 400)], cut_h=0)
    except RuntimeError:
        pass
    finally:
        om.Orchestrator._handle = real
    c.check("evento_no_marcado", s.events["E1"].state == "RECEIVED")
    p = c.replan(s)
    c.check("reintento_procesa", p.status == A.PROPOSED and p.event_ids == ["E1"], p.status.value)


def e15_second_disruption(c: Ctx):
    s = c.svc()
    p = c.submit(s, [crane("E1", 0, 400)])
    s.approve(p.id, p.recommended_id, "jefe_obra")
    p2 = c.submit(s, [crane("E2", 500, 800)])
    c.check("segunda_sobre_version_2", p2.source_version == 2 and p2.event_ids == ["E2"])
    c.check("estado_valido", p2.status in (A.PROPOSED, A.NO_ACTION_NEEDED), p2.status.value)


def e16_stale_event_version(c: Ctx):
    s = c.svc()
    p = c.submit(s, [crane("E1", 0, 400)])
    s.approve(p.id, p.recommended_id, "jefe_obra")
    p2 = c.submit(s, [crane("E2", 500, 800, base_version=1)])  # informado sobre la version anterior
    c.check("pide_confirmacion", p2.status == A.NEEDS_EVIDENCE, p2.status.value)


SCENARIOS: dict[str, tuple[str, Callable[[Ctx], None]]] = {
    "E01": ("Falla de grua 400 h: proponer y aprobar", e01_crane_outage),
    "E02": ("Atraso de lote de acero", e02_supply_delay),
    "E03": ("Evento sin evidencia", e03_no_evidence),
    "E04": ("Mensajes contradictorios", e04_contradiction),
    "E05": ("Evento sin impacto", e05_no_impact),
    "E06": ("Evento duplicado / ya aplicado", e06_duplicate),
    "E07": ("Agente intenta aprobar", e07_agent_cannot_approve),
    "E08": ("Inventario cambia antes de aprobar", e08_stale_external_state),
    "E09": ("Propuesta reemplazada arrastra eventos", e09_carry_forward),
    "E10": ("Rechazo con restricciones del jefe de obra", e10_reject_with_constraints),
    "E11": ("LLM caido", e11_llm_down),
    "E12": ("LLM alucina hipotesis y aprobacion", e12_llm_hallucination),
    "E13": ("Correccion de evento ya aplicado", e13_correction_after_approval),
    "E14": ("Falla de calculo y reintento", e14_failure_retry),
    "E15": ("Segunda contingencia tras aprobar", e15_second_disruption),
    "E16": ("Evento informado sobre version anterior", e16_stale_event_version),
}
