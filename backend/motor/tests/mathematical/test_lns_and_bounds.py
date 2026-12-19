"""LNS: nunca empeora, cada aceptacion pasa el verificador; cota inferior valida."""
import pytest

from constructiq.examples.random_instances import random_project
from constructiq.examples.synthetic_building import BuildingParams, build_project
from constructiq.planning.compiled import compile_project
from constructiq.planning.cp_sat_solver import SolveConfig, solve
from constructiq.planning.critical_path import makespan_lower_bound
from constructiq.planning.heuristic import best_of, run_portfolio, to_schedule
from constructiq.planning.lns import lns_improve
from constructiq.planning.replanning import EngineConfig, optimize_scenario
from constructiq.verification.independent_validator import verify_schedule


def _start(p):
    cp = compile_project(p)
    h = best_of([r for r in run_portfolio(cp, n_orders=4) if r.feasible])
    return cp, to_schedule(cp, h, "heuristica")


def test_lns_never_worsens_and_is_verified():
    p = build_project(BuildingParams(floors=3))
    cp, inc = _start(p)
    calls = []

    def verify(s):
        ok = verify_schedule(p, s).passed
        calls.append(ok)
        return ok

    best, log = lns_improve(cp, inc, verify, time_budget_s=8, per_window_s=1.0, workers=4)
    assert best.makespan_h <= inc.makespan_h
    assert (best.makespan_h, best.cost_clp) <= (inc.makespan_h, inc.cost_clp)
    assert verify_schedule(p, best).passed
    assert log.improvements == sum(calls)  # solo se acepta lo que el verificador aprueba


def test_lns_respects_veto():
    p = build_project(BuildingParams(floors=2))
    cp, inc = _start(p)
    best, log = lns_improve(cp, inc, lambda s: False, time_budget_s=4, per_window_s=0.5, workers=4)
    assert best is inc and log.improvements == 0


def test_optimize_scenario_with_lns_is_monotone():
    p = build_project(BuildingParams(floors=2))
    base = optimize_scenario(p, cfg=EngineConfig(cp_time_s=3, n_orders=4, workers=4))
    lns = optimize_scenario(p, cfg=EngineConfig(cp_time_s=3, n_orders=4, workers=4, lns_time_s=4,
                                                lns_min_activities=1, lns_window_s=0.5),
                            seeds=[base.schedule])
    assert any(t["tool"] == "run_lns" for t in lns.trace)
    assert lns.report.passed
    assert lns.schedule.makespan_h <= base.schedule.makespan_h


@pytest.mark.parametrize("seed", range(10))
def test_lower_bound_never_exceeds_optimum(seed):
    p = random_project(seed, n=8)
    cp = compile_project(p)
    r = solve(cp, SolveConfig(time_limit_s=10, objectives=("makespan",), workers=4))
    if r.status.value == "OPTIMAL":
        assert makespan_lower_bound(cp) <= r.makespan
