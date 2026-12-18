"""Pruebas de mutacion: el verificador independiente debe detectar violaciones inyectadas."""
import pytest

from constructiq.domain.models import ScheduledActivity
from constructiq.planning.compiled import compile_project
from constructiq.planning.heuristic import best_of, run_portfolio, to_schedule
from constructiq.verification.independent_validator import verify_schedule


@pytest.fixture(scope="module")
def feasible(small_building):
    cp = compile_project(small_building)
    s = to_schedule(cp, best_of(run_portfolio(cp, n_orders=4)), "h")
    assert verify_schedule(small_building, s).passed
    return small_building, s


def _mut(s, aid, **upd):
    acts = [a.model_copy(update=upd) if a.activity_id == aid else a for a in s.activities]
    return s.model_copy(update={"activities": acts})


def test_shift_successor_before_predecessor(feasible):
    p, s = feasible
    sid = "P01-M1-MOL"
    a = s.by_id()[sid]
    pred_start = s.by_id()["P01-M1-ENF"].start_h
    m = _mut(s, sid, start_h=pred_start, end_h=pred_start + (a.end_h - a.start_h))
    assert {"PRECEDENCE"} & verify_schedule(p, m, check_cost_report=False).codes()


def test_shorten_duration(feasible):
    p, s = feasible
    a = s.by_id()["P01-M1-ENF"]
    assert "DURATION" in verify_schedule(p, _mut(s, a.activity_id, end_h=a.end_h - 1)).codes()


def test_physical_wait_shortened(feasible):
    p, s = feasible
    a = s.by_id()["P01-L1-CUR"]
    codes = verify_schedule(p, _mut(s, a.activity_id, end_h=a.end_h - 5)).codes()
    assert "DURATION" in codes


def test_resource_overlap_detected(feasible):
    p, s = feasible
    a, b = s.by_id()["P01-M1-ENF"], s.by_id()["P01-M2-ENF"]
    m = _mut(s, b.activity_id, start_h=a.start_h, end_h=a.end_h)
    assert "RESOURCE_CAPACITY" in verify_schedule(p, m).codes()


def test_start_in_non_working_hour(feasible):
    p, s = feasible
    a = s.by_id()["P01-M1-ENF"]
    m = _mut(s, a.activity_id, start_h=a.start_h - 1)
    assert {"CALENDAR", "DURATION"} & verify_schedule(p, m).codes()


def test_indivisible_split_detected(feasible):
    p, s = feasible
    a = s.by_id()["P01-M1-HOR"]
    # empezar a las 12:00 y terminar al dia siguiente a las 12:00 (8 h productivas, interrumpido)
    m = _mut(s, a.activity_id, start_h=a.start_h + 4, end_h=a.start_h + 28)
    assert "INDIVISIBLE" in verify_schedule(p, m).codes()


def test_missing_and_unknown_activity(feasible):
    p, s = feasible
    m = s.model_copy(update={"activities": s.activities[1:] + [ScheduledActivity(activity_id="X", mode_id="BASE",
                                                                                  start_h=0, end_h=1)]})
    codes = verify_schedule(p, m).codes()
    assert {"MISSING_ACTIVITY", "UNKNOWN_ACTIVITY"} <= codes


def test_disabled_mode_detected(feasible):
    p, s = feasible
    assert "INELIGIBLE_MODE" in verify_schedule(p, _mut(s, "P01-M1-HOR", mode_id="HRI_B"),
                                                check_cost_report=False).codes()


def test_coupling_violation_detected(feasible):
    p, s = feasible
    assert "COUPLING" in verify_schedule(p, _mut(s, "P01-L1-CUR", mode_id="HRI"),
                                         check_cost_report=False).codes()


def test_inventory_violation_detected(feasible):
    p, s = feasible
    q = p.model_copy(deep=True)
    q.lots[0].expected_arrival_h = 10_000
    assert "INVENTORY" in verify_schedule(q, s).codes()


def test_budget_and_cost_mismatch(feasible):
    p, s = feasible
    assert "COST_MISMATCH" in verify_schedule(p, s.model_copy(update={"cost_clp": 5})).codes()
    q = p.model_copy(deep=True)
    q.budget.committed_clp = (q.budget.limit_clp or 0) + 1
    assert "BUDGET" in verify_schedule(q, s).codes()


def test_makespan_mismatch(feasible):
    p, s = feasible
    assert "MAKESPAN_MISMATCH" in verify_schedule(p, s.model_copy(update={"makespan_h": 1})).codes()


def test_crane_unavailability_detected(feasible):
    from constructiq.domain.models import Unavailability
    p, s = feasible
    q = p.model_copy(deep=True)
    a = s.by_id()["P01-M1-ENF"]  # usa grua 2 h al inicio
    q.resource("grua").unavailability.append(Unavailability(start_h=a.start_h, end_h=a.start_h + 1, units=1))
    assert "RESOURCE_CAPACITY" in verify_schedule(q, s).codes()
