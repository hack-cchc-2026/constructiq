"""Validacion agentica y de replanificacion (seccion 25)."""
import threading

import pytest

from constructiq.agents.llm import LLMError
from constructiq.domain.exceptions import StaleProposalError
from constructiq.domain.models import ActivityStatus, ApprovalStatus, DisruptionEvent, EventType
from constructiq.examples.synthetic_building import BuildingParams, build_project
from constructiq.planning.events import freeze_progress
from constructiq.planning.replanning import EngineConfig
from constructiq.storage.service import ReplanningService

FAST = EngineConfig(cp_time_s=2, hypothesis_cp_time_s=1, n_orders=4, epsilon_steps_h=(48,), max_hypotheses=2)


def ev(i, typ, eff, conf=0.9, evidence=("doc",), **mag):
    return DisruptionEvent(id=i, type=typ, effective_h=eff, magnitude=mag, evidence=list(evidence), confidence=conf)


@pytest.fixture()
def svc(tmp_path):
    p = build_project(BuildingParams(floors=2, floors_per_steel_lot=1))
    s = ReplanningService(p, FAST, db_path=str(tmp_path / "ciq.sqlite"))
    s.generate_baseline(time_s=2)
    return s


def _lot_event(s, i="EV-L", delay=400):
    lot = s.ws.project.lots[-1]  # lote del piso 2, llega despues del corte
    return ev(i, EventType.SUPPLY_DELAY, 0, lot_id=lot.id, delay_h=delay)


def test_full_flow_supply_and_crane(svc):
    cut = 80
    # atraso mayor que cualquier holgura del programa base (el pasivo ahora es exacto: si el
    # programa vigente siguiera factible, lo correcto seria NO_ACTION_NEEDED)
    evs = [_lot_event(svc, delay=400), ev("EV-G", EventType.RESOURCE_UNAVAILABLE, cut, resource_id="grua",
                                start_h=cut + 24, end_h=cut + 72)]
    prop = svc.submit_events(evs, cut_h=cut)
    assert prop.status == ApprovalStatus.PROPOSED
    assert prop.alternatives and prop.recommended_id
    rec = next(a for a in prop.alternatives if a.id == prop.recommended_id)
    assert rec.approvable and rec.schedule.verification_status.value == "PASSED"
    # el optimizado nunca es peor que mantener el orden
    a1 = next(a for a in prop.alternatives if a.id == "A1")
    assert a1.makespan_h <= prop.passive_makespan_h
    # actividades terminadas antes del corte quedan congeladas
    frozen = [s for s in rec.schedule.activities if s.fixed]
    assert frozen and all(s.start_h < cut for s in frozen)
    tools = {t["tool"] for t in prop.trace if t["type"] == "tool"}
    assert {"calculate_passive_impact", "run_cp_sat", "verify_schedule", "get_quality_certificates"} <= tools
    # aprobacion humana y replanificacion posterior
    new = svc.approve(prop.id, rec.id, "jefe_obra")
    assert svc.ws.project.version == 2 and new.project_version == 2
    prop2 = svc.submit_events([ev("EV-C", EventType.RESOURCE_UNAVAILABLE, cut + 100, resource_id="mol",
                                  start_h=cut + 100, end_h=cut + 140)], cut_h=cut + 100)
    assert prop2.status == ApprovalStatus.PROPOSED and prop2.source_version == 2


def test_duplicate_event_is_idempotent(svc):
    e = _lot_event(svc)
    first = svc.submit_events([e], cut_h=0)
    again = svc.submit_events([e], cut_h=0)  # reintento: misma propuesta, sin recalcular
    assert again.id == first.id and first.status == ApprovalStatus.PROPOSED
    assert any(h["action"] == "reenvio_idempotente" for h in svc.history)
    svc.approve(first.id, first.recommended_id, "jefe_obra")
    after = svc.submit_events([e], cut_h=0)  # ya aplicado: no se aplica dos veces
    assert after.status == ApprovalStatus.NO_ACTION_NEEDED and svc.ws.project.version == 2


def test_event_without_evidence_needs_confirmation(svc):
    lot = svc.ws.project.lots[0]
    prop = svc.submit_events([ev("EV-X", EventType.SUPPLY_DELAY, 0, conf=0.3, evidence=(), lot_id=lot.id,
                                 delay_h=48)])
    assert prop.status == ApprovalStatus.NEEDS_EVIDENCE and not prop.alternatives


def test_delay_of_already_received_lot_is_rejected(svc):
    lot = svc.ws.project.lots[0]  # llega en t=0
    prop = svc.submit_events([ev("EV-R", EventType.SUPPLY_DELAY, 10, lot_id=lot.id, delay_h=48)], cut_h=10)
    assert prop.status == ApprovalStatus.NEEDS_EVIDENCE


def test_incomplete_and_invalid_information(svc):
    p1 = svc.submit_events([ev("EV-I", EventType.RESOURCE_UNAVAILABLE, 0, resource_id="grua")])
    assert p1.status == ApprovalStatus.NEEDS_EVIDENCE
    p2 = svc.submit_events([ev("EV-J", EventType.RESOURCE_UNAVAILABLE, 0, resource_id="no_existe",
                               start_h=0, end_h=5)])
    assert p2.status == ApprovalStatus.NEEDS_EVIDENCE


def test_contradictory_messages_go_to_manual_review(svc):
    lot = svc.ws.project.lots[-1]
    prop = svc.submit_events([ev("EV-A", EventType.SUPPLY_DELAY, 0, lot_id=lot.id, delay_h=48),
                              ev("EV-B", EventType.SUPPLY_DELAY, 0, lot_id=lot.id, delay_h=200)])
    assert prop.status == ApprovalStatus.MANUAL_REVIEW


def test_two_suppliers_delayed_simultaneously(svc):
    l1 = svc.ws.project.lots[-1]
    evs = [ev("EV-S1", EventType.SUPPLY_DELAY, 0, lot_id=l1.id, delay_h=48),
           ev("EV-S2", EventType.RESOURCE_UNAVAILABLE, 0, resource_id="despacho_A", start_h=100, end_h=260)]
    prop = svc.submit_events(evs, cut_h=0)
    assert prop.status == ApprovalStatus.PROPOSED
    assert all(a.schedule.verification_status.value == "PASSED" for a in prop.alternatives if a.approvable)


def test_stale_proposal_cannot_be_approved(svc):
    p1 = svc.submit_events([_lot_event(svc, "EV-1")], cut_h=0)
    p2 = svc.submit_events([ev("EV-2", EventType.RESOURCE_UNAVAILABLE, 0, resource_id="grua", start_h=10, end_h=40)],
                           cut_h=0)
    assert p1.status == ApprovalStatus.SUPERSEDED
    with pytest.raises(StaleProposalError):
        svc.approve(p1.id, p1.recommended_id, "jefe")
    svc.approve(p2.id, p2.recommended_id, "jefe")
    with pytest.raises(StaleProposalError):
        svc.approve(p2.id, p2.recommended_id, "otro")


def test_concurrent_approvals_only_one_wins(svc):
    prop = svc.submit_events([_lot_event(svc)], cut_h=0)
    results = []

    def go(u):
        try:
            svc.approve(prop.id, prop.recommended_id, u)
            results.append(("ok", u))
        except StaleProposalError:
            results.append(("stale", u))
    ts = [threading.Thread(target=go, args=(f"u{i}",)) for i in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sum(1 for r in results if r[0] == "ok") == 1
    assert svc.ws.project.version == 2


def test_reject_all_proposals(svc):
    prop = svc.submit_events([_lot_event(svc)], cut_h=0)
    svc.reject(prop.id, "jefe", "no convence")
    assert svc.ws.project.version == 1 and prop.status == ApprovalStatus.REJECTED


def test_budget_change_event(svc):
    prop = svc.submit_events([ev("EV-B0", EventType.BUDGET_CHANGE, 0, limit_clp=0), _lot_event(svc, "EV-L2")],
                             cut_h=0)
    assert all(a.cost_clp == 0 for a in prop.alternatives if a.approvable)


def test_llm_failure_falls_back_to_deterministic(tmp_path):
    class Broken:
        name = "broken"

        def chat(self, *a, **k):
            raise LLMError("caida del proveedor")
    p = build_project(BuildingParams(floors=1, wall_sectors=2, slab_sectors=1))
    s = ReplanningService(p, FAST, llm=Broken())
    s.generate_baseline(time_s=1)
    prop = s.submit_events([ev("E", EventType.RESOURCE_UNAVAILABLE, 0, resource_id="grua", start_h=0, end_h=30)],
                           cut_h=0)
    assert prop.status == ApprovalStatus.PROPOSED and "jefe de obra" in prop.summary
    assert any(t.get("action") == "llm_no_disponible" for t in prop.trace)


def test_freeze_progress_states(small_building):
    from constructiq.planning.compiled import compile_project
    from constructiq.planning.heuristic import best_of, run_portfolio, to_schedule
    cp = compile_project(small_building)
    s = to_schedule(cp, best_of(run_portfolio(cp, n_orders=2)), "h")
    cut = s.makespan_h // 2
    f = freeze_progress(small_building, s, cut)
    st = {a.status for a in f.activities}
    assert ActivityStatus.COMPLETED in st and ActivityStatus.PLANNED in st
    # el programa vigente sigue siendo factible tras congelar (consistencia del corte)
    from constructiq.verification.independent_validator import verify_schedule
    rep = verify_schedule(f, s.model_copy(update={"activities": [a.model_copy(update={"fixed": True}) for a in s.activities]}))
    assert rep.passed, rep.violations[:3]


def test_crew_absence_pauses_in_progress_activity(small_building):
    """Ausencia parcial de cuadrilla durante una actividad iniciada: se pausa y se reanuda."""
    from constructiq.domain.models import Unavailability
    from constructiq.planning.compiled import compile_project
    from constructiq.planning.heuristic import best_of, run_portfolio, to_schedule
    from constructiq.planning.replanning import optimize_scenario
    from constructiq.verification.independent_validator import verify_schedule
    cp = compile_project(small_building)
    s = to_schedule(cp, best_of(run_portfolio(cp, n_orders=2)), "h")
    enf = s.by_id()["P01-M2-ENF"]
    cut = enf.start_h + 2  # iniciada, 2 h productivas ejecutadas
    f = freeze_progress(small_building, s, cut)
    assert f.activity("P01-M2-ENF").status == ActivityStatus.IN_PROGRESS
    f.resource("enf").unavailability.append(Unavailability(start_h=cut, end_h=cut + 24, units=1))
    r = optimize_scenario(f, s, FAST)
    assert r.schedule is not None and r.report.passed
    a = r.schedule.by_id()["P01-M2-ENF"]
    assert a.start_h == enf.start_h and a.resume_h >= cut + 24
    # mutacion: reanudar durante la ausencia debe ser detectado
    bad = r.schedule.model_copy(update={"activities": [
        x.model_copy(update={"resume_h": cut, "end_h": enf.end_h}) if x.activity_id == a.activity_id else x
        for x in r.schedule.activities]})
    codes = verify_schedule(f, bad, reference=s).codes()
    assert codes & {"RESOURCE_CAPACITY", "DURATION", "MAKESPAN_MISMATCH"}
