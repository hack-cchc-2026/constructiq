"""Registro de eventos: aplicado vs abierto, correcciones, reintentos, reinicio y Loop 1."""
import pytest

from constructiq.agents.feedback import FeedbackConstraints, parse_feedback
from constructiq.domain.models import ApprovalStatus, DisruptionEvent, EventType
from constructiq.examples.synthetic_building import BuildingParams, build_project
from constructiq.planning.replanning import EngineConfig
from constructiq.storage.service import ReplanningService

FAST = EngineConfig(cp_time_s=2, hypothesis_cp_time_s=1, n_orders=4, epsilon_steps_h=(48,), max_hypotheses=2)


def crane(i, a, b, evidence=("parte",)):
    return DisruptionEvent(id=i, type=EventType.RESOURCE_UNAVAILABLE, effective_h=0, evidence=list(evidence),
                           confidence=0.9, magnitude={"resource_id": "grua", "start_h": a, "end_h": b})


def windows(s):
    return sorted((u.start_h, u.end_h) for u in s.ws.project.resource("grua").unavailability)


@pytest.fixture()
def svc(tmp_path):
    s = ReplanningService(build_project(BuildingParams(floors=1, wall_sectors=2, slab_sectors=1)), FAST,
                          db_path=str(tmp_path / "ciq.sqlite"))
    s.generate_baseline(time_s=1)
    return s


def test_superseded_proposal_event_is_carried_forward(svc):
    """Regresion: el evento de una propuesta reemplazada no debe perderse."""
    p1 = svc.submit_events([crane("E1", 0, 200)], cut_h=0)
    p2 = svc.submit_events([crane("E2", 300, 330)], cut_h=0)
    assert p1.status == ApprovalStatus.SUPERSEDED and set(p2.event_ids) == {"E1", "E2"}
    svc.approve(p2.id, p2.recommended_id, "jefe_obra")
    assert windows(svc) == [(0, 200), (300, 330)]
    assert svc.events["E1"].state == svc.events["E2"].state == "APPLIED"


def test_rejection_keeps_event_and_replan_applies_constraints(svc):
    p1 = svc.submit_events([crane("E1", 0, 400)], cut_h=0)
    svc.reject(p1.id, "jefe_obra", "no puedo contratar otra cuadrilla", category="RESOURCE")
    assert svc.events["E1"].state == "OPEN" and svc.ws.project.version == 1
    fc = parse_feedback("No puedo contratar otra cuadrilla. Tengo un presupuesto adicional de 500.000 CLP")
    p2 = svc.replan(cut_h=0, constraints=fc)
    assert p2.status == ApprovalStatus.PROPOSED and p2.event_ids == ["E1"]
    assert all(not (a.hypothesis_id or "").startswith("H-crew") for a in p2.alternatives)
    assert all(a.cost_clp <= 500_000 for a in p2.alternatives if a.approvable)
    assert any(t.get("action") == "restricciones_jefe_obra" for t in p2.trace)
    with pytest.raises(ValueError):
        svc.reject(p2.id, "jefe_obra", category="CUALQUIERA")


def test_correction_before_approval_replaces_event(svc):
    svc.submit_events([crane("E1", 0, 100, evidence=())], cut_h=0)  # sin evidencia
    assert svc.events["E1"].state == "NEEDS_EVIDENCE"
    p = svc.submit_events([crane("E1", 0, 100, evidence=("parte_firmado",))], cut_h=0)
    assert p.status in (ApprovalStatus.PROPOSED, ApprovalStatus.NO_ACTION_NEEDED)
    assert any(h["action"] == "evento_corregido" for h in svc.history)


def test_correction_after_approval_goes_to_manual_review(svc):
    p = svc.submit_events([crane("E1", 0, 400)], cut_h=0)
    svc.approve(p.id, p.recommended_id, "jefe_obra")
    q = svc.submit_events([crane("E1", 0, 500)], cut_h=0)
    assert q.status == ApprovalStatus.MANUAL_REVIEW and svc.ws.project.version == 2
    assert windows(svc) == [(0, 400)]  # no se aplica dos veces ni se cambia en silencio


def test_failure_during_calculation_allows_retry(svc, monkeypatch):
    from constructiq.agents import orchestrator as orch

    original = orch.Orchestrator.handle

    def boom(self, *a, **k):
        raise RuntimeError("solver caido")
    monkeypatch.setattr(orch.Orchestrator, "handle", boom)
    with pytest.raises(RuntimeError):
        svc.submit_events([crane("E1", 0, 400)], cut_h=0)
    assert svc.events["E1"].state == "RECEIVED"  # no queda marcado como procesado
    monkeypatch.setattr(orch.Orchestrator, "handle", original)
    p = svc.replan(cut_h=0)
    assert p.status == ApprovalStatus.PROPOSED and p.event_ids == ["E1"]


def test_resume_after_restart(svc, tmp_path):
    p = svc.submit_events([crane("E1", 0, 400)], cut_h=0)
    svc.approve(p.id, p.recommended_id, "jefe_obra")
    pending = svc.submit_events([crane("E2", 500, 700)], cut_h=0)
    db = str(tmp_path / "ciq.sqlite")
    again = ReplanningService.resume(db, svc.ws.project.id, FAST)
    assert again.ws.project.version == 2 and windows(again) == [(0, 400)]
    assert again.events["E1"].state == "APPLIED" and again.events["E2"].state in ("OPEN", "NEEDS_EVIDENCE")
    assert again.proposals[pending.id].status == ApprovalStatus.EXPIRED
    dup = again.submit_events([crane("E1", 0, 400)], cut_h=0)  # reenvio tras reinicio
    assert dup.status in (ApprovalStatus.NO_ACTION_NEEDED, ApprovalStatus.PROPOSED)
    assert again.ws.project.version == 2 and windows(again) == [(0, 400)]


def test_event_without_impact_needs_no_action(svc):
    late = svc.ws.approved.makespan_h + 500
    p = svc.submit_events([crane("E9", late, late + 10)], cut_h=0)
    assert p.status == ApprovalStatus.NO_ACTION_NEEDED and not p.alternatives


def test_parse_feedback():
    fc = parse_feedback("No puedo contratar otra cuadrilla. Tengo un presupuesto adicional de 500.000 CLP")
    assert fc.forbid_kinds == ["add_crew"] and fc.max_incremental_cost_clp == 500_000 and not fc.unparsed
    fc = parse_feedback("Sin costo extra. El sabado llueve")
    assert fc.max_incremental_cost_clp == 0 and fc.unparsed == ["El sabado llueve"]
    with pytest.raises(ValueError):
        FeedbackConstraints(forbid_kinds=["teletransporte"])


def delay(i, act, nb, t, lote="AC-X", grupo=None):
    mg = {"activity_id": act, "not_before_h": nb, "supply_lot_id": lote}
    if grupo:
        mg["alternative_group"] = grupo
    return DisruptionEvent(id=i, type=EventType.ACTIVITY_DELAY, effective_h=t, evidence=["parte"],
                           confidence=0.9, magnitude=mg)


def _actividad(svc):
    s = svc.ws.approved
    return min((a for a in s.activities if a.start_h >= 40), key=lambda a: a.start_h).activity_id


def test_actualizacion_reemplazada_no_reaparece_tras_aprobar(svc):
    """A (no antes de 140) y luego B, actualización del mismo lote (no antes de 100): rige B. Al aprobar,
    A queda SUPERSEDED con su historial y no vuelve a los cálculos."""
    act = _actividad(svc)
    svc.submit_events([delay("A", act, 140, 0)], cut_h=0)
    p = svc.submit_events([delay("B", act, 100, 10)], cut_h=0)
    assert p.status == ApprovalStatus.PROPOSED and p.event_ids == ["B"]
    assert svc.events["A"].state == "OPEN" and p.id in svc.events["A"].proposal_ids  # no NEEDS_EVIDENCE
    svc.approve(p.id, p.recommended_id, "jefe_obra")
    assert svc.events["B"].state == "APPLIED"
    assert svc.events["A"].state == "SUPERSEDED" and svc.events["A"].superseded_by == ["B"]
    assert [e.id for e in svc.open_events()] == []
    # reenviar A no lo resucita
    assert svc.submit_events([delay("A", act, 140, 0)], cut_h=0).status == ApprovalStatus.NO_ACTION_NEEDED


def test_si_se_rechaza_la_propuesta_el_reemplazo_no_se_confirma(svc):
    act = _actividad(svc)
    svc.submit_events([delay("A", act, 140, 0)], cut_h=0)
    p = svc.submit_events([delay("B", act, 100, 10)], cut_h=0)
    svc.reject(p.id, "jefe_obra", "no")
    assert svc.events["A"].state == "OPEN" and svc.events["B"].state == "OPEN"
    assert {e.id for e in svc.open_events()} == {"A", "B"}  # se vuelven a conciliar en el próximo cálculo


def test_reportes_incompatibles_con_grupo_alternativo_van_a_revision(svc):
    """Mismo lote, mismo instante, 100 y 140 con alternative_group: contradicción, no proveedores."""
    act = _actividad(svc)
    p = svc.submit_events([delay("A", act, 100, 0, grupo="G"), delay("B", act, 140, 0, grupo="G")], cut_h=0)
    assert p.status == ApprovalStatus.MANUAL_REVIEW
    assert any(t.get("action") == "contradiccion" for t in p.trace)
    assert not any(t.get("action") == "conciliacion_evento" and (t.get("detail") or {}).get("tipo")
                   == "proveedores_alternativos" for t in p.trace)
