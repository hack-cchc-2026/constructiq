"""Harness: maquina de estados explicita, actores humanos para decidir y trazas para el panel."""
import pytest

from constructiq.agents.harness import ALLOWED, IllegalTransition, RunState, RunTracker
from constructiq.domain.exceptions import PermissionDeniedError
from constructiq.domain.models import ApprovalStatus, DisruptionEvent, EventType
from constructiq.examples.synthetic_building import BuildingParams, build_project
from constructiq.planning.replanning import EngineConfig
from constructiq.storage.service import ReplanningService

FAST = EngineConfig(cp_time_s=2, hypothesis_cp_time_s=1, n_orders=4, epsilon_steps_h=(48,), max_hypotheses=2)
S = RunState


def crane(i, a, b, evidence=("parte",)):
    return DisruptionEvent(id=i, type=EventType.RESOURCE_UNAVAILABLE, effective_h=0, evidence=list(evidence),
                           confidence=0.9, magnitude={"resource_id": "grua", "start_h": a, "end_h": b})


@pytest.fixture()
def svc():
    s = ReplanningService(build_project(BuildingParams(floors=1, wall_sectors=2, slab_sectors=1)), FAST)
    s.generate_baseline(time_s=1)
    return s


def test_every_state_is_declared():
    assert set(ALLOWED) == set(RunState)
    for nxt in ALLOWED.values():
        assert nxt <= set(RunState)


def test_illegal_transition_raises():
    r = RunTracker("p")
    with pytest.raises(IllegalTransition):
        r.go(S.PROPOSED, "saltar", "agent:matematico")  # no se puede proponer sin calcular ni verificar
    r.go(S.EVENT_DETECTED, "x")
    with pytest.raises(IllegalTransition):
        r.go(S.APPLIED, "aplicar", "system")


@pytest.mark.parametrize("actor", ["agent:comunicador", "agent:investigador", "system", "llm:claude"])
def test_only_humans_can_approve_or_reject(actor):
    r = RunTracker("p")
    for st in (S.EVENT_DETECTED, S.INTERPRETING, S.READY, S.SIMULATING, S.OPTIMIZING, S.VERIFYING, S.PROPOSED,
               S.PENDING_APPROVAL):
        r.go(st, "paso")
    for st in (S.APPROVED, S.REJECTED):
        with pytest.raises(IllegalTransition):
            r.go(st, "decidir", actor)
    r.go(S.APPROVED, "aprobar", "human:jefe_obra")
    assert r.state == S.APPROVED


def test_full_cycle_records_audited_transitions(svc):
    p = svc.submit_events([crane("E1", 0, 400)], cut_h=0)
    assert p.status == ApprovalStatus.PROPOSED
    path = [t["to_state"] for t in svc.transitions(p.id)]
    assert path[:3] == ["EVENT_DETECTED", "INTERPRETING", "READY"]
    assert "SIMULATING" in path and "OPTIMIZING" in path and "VERIFYING" in path
    assert path[-2:] == ["PROPOSED", "PENDING_APPROVAL"]
    svc.approve(p.id, p.recommended_id, "jefe_obra")
    tr = svc.transitions(p.id)
    assert [t["to_state"] for t in tr][-3:] == ["APPROVED", "APPLIED", "MONITORING"]
    appr = next(t for t in tr if t["to_state"] == "APPROVED")
    assert appr["actor"] == "human:jefe_obra" and appr["proposal_id"] == p.id
    for t in tr:  # campos de auditoria completos
        assert t["run_id"] and t["timestamp"] and t["action"] and t["from_state"]
    # la traza persistida de la propuesta tambien los contiene, con metricas de la corrida
    kinds = {t["type"] for t in p.trace}
    assert {"decision", "tool", "transition", "run_metrics"} <= kinds
    m = next(t for t in p.trace if t["type"] == "run_metrics")
    assert m["tool_calls"] > 0 and m["solver_time_s"] >= 0 and m["run_id"] == appr["run_id"]
    tools = [t for t in p.trace if t["type"] == "tool"]
    assert all(t["run_id"] == appr["run_id"] and t["timestamp"] and "duration_ms" in t for t in tools)


@pytest.mark.parametrize("user", ["agent:comunicador", "llm", "system:auto", "", "  "])
def test_service_refuses_non_human_approver(svc, user):
    p = svc.submit_events([crane("E1", 0, 400)], cut_h=0)
    with pytest.raises(PermissionDeniedError):
        svc.approve(p.id, p.recommended_id, user)
    with pytest.raises(PermissionDeniedError):
        svc.reject(p.id, user, "x")
    assert p.status == ApprovalStatus.PROPOSED and svc.ws.project.version == 1


def test_rejection_supersede_and_expire_are_terminal(svc):
    p1 = svc.submit_events([crane("E1", 0, 400)], cut_h=0)
    svc.reject(p1.id, "jefe_obra", "muy caro", category="COST")
    assert [t["to_state"] for t in svc.transitions(p1.id)][-1] == "REJECTED"
    p2 = svc.replan(cut_h=0)
    p3 = svc.submit_events([crane("E2", 500, 700)], cut_h=0)
    assert [t["to_state"] for t in svc.transitions(p2.id)][-1] == "SUPERSEDED"
    svc.register_state_source("inventario", lambda: "v2")  # cambia el estado externo tras calcular p3
    with pytest.raises(Exception):
        svc.approve(p3.id, p3.recommended_id, "jefe_obra")
    assert [t["to_state"] for t in svc.transitions(p3.id)][-1] == "EXPIRED"


def test_no_action_and_needs_evidence_end_the_run(svc):
    p = svc.submit_events([crane("E1", 0, 100, evidence=())], cut_h=0)
    assert p.status == ApprovalStatus.NEEDS_EVIDENCE
    assert [t["to_state"] for t in svc.transitions(p.id)][-1] == "NEEDS_EVIDENCE"


def test_failure_marks_run_failed(svc, monkeypatch):
    from constructiq.agents import orchestrator as orch_mod

    def boom(*a, **k):
        raise RuntimeError("solver caido")

    monkeypatch.setattr(orch_mod.Orchestrator, "_handle", boom)
    with pytest.raises(RuntimeError):
        svc.submit_events([crane("E1", 0, 400)], cut_h=0)
    fail = next(h for h in svc.history if h["action"] == "fallo_calculo")
    assert fail["run_id"] and svc.events["E1"].state == "RECEIVED"


def test_llm_draft_with_invented_figures_or_approval_is_discarded():
    from constructiq.agents.orchestrator import ungrounded_claims

    verified = "Recomendada A1: termino 412 h, costo 1.500.000 CLP. Requiere decision del jefe de obra."
    assert ungrounded_claims("Se recomienda A1: 412 h y 1.500.000 CLP.", verified) == []
    assert "0.99" in ungrounded_claims("Probabilidad de exito 0.99", verified)
    assert ungrounded_claims("La alternativa A1 queda aprobada.", verified)
    # "1,5" no es "15": la normalizacion respeta decimales y separadores de miles.
    assert ungrounded_claims("recupera 1,5 dias", "recupera 15 dias") == ["1,5"]
    assert ungrounded_claims("cuesta 1.500.000 CLP", "costo 1,500,000 CLP") == []


def test_redaccion_del_llm_es_solo_cualitativa():
    """Aunque use cifras que existen, el borrador se descarta: podria intercambiarlas de campo."""
    from constructiq.agents.orchestrator import qualitative_violations

    verified = "Recomendacion: A1 recupera 48 h, atraso residual 24 h. La decision final corresponde al jefe."
    assert qualitative_violations("A1 recupera 24 h y deja 48 h de atraso.", verified) == ["24", "48"]
    assert qualitative_violations("Conviene A1: recupera parte del atraso sin costo.", verified) == []
    assert qualitative_violations("A1 queda autorizada.", verified) == ["autorizada"]


def test_eval_suite_subset_passes():
    from constructiq.evals.runner import run_one

    for sid in ("E03", "E05", "E07", "E12"):
        r = run_one(sid, 0)
        assert r["passed"], (sid, r["checks"], r["invariants_failed"])
