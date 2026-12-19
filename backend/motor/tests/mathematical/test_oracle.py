"""Oraculo minimo (seccion 26): resultados esperados 11 / 16 / 13 / 12 h."""
from constructiq.examples.oracle import oracle_project, oracle_reference_schedule
from constructiq.planning.compiled import compile_project
from constructiq.planning.cp_sat_solver import SolveConfig, solve
from constructiq.planning.heuristic import best_of, passive_schedule, run_portfolio, to_schedule
from constructiq.verification.independent_validator import verify_schedule


def test_original_program_is_11h_and_optimal():
    ref = oracle_reference_schedule()
    p = oracle_project()
    assert verify_schedule(p, ref).passed
    r = solve(compile_project(p), SolveConfig(time_limit_s=5))
    assert r.makespan == 11 and r.status.value == "OPTIMAL"


def test_keep_order_with_delay_is_16h():
    p = oracle_project(contingency=True)
    cp = compile_project(p)
    pas = passive_schedule(cp, oracle_reference_schedule())
    assert pas.feasible and pas.makespan == 16
    assert verify_schedule(p, to_schedule(cp, pas, "passive")).passed


def test_optimization_without_premium_is_13h():
    p = oracle_project(contingency=True)
    cp = compile_project(p)
    h = best_of(run_portfolio(cp))
    assert h.makespan == 13
    r = solve(cp, SolveConfig(time_limit_s=5, hint=h))
    assert r.makespan == 13 and r.status.value == "OPTIMAL" and r.cost == 0
    assert verify_schedule(p, r.schedule).passed


def test_optimization_with_premium_is_12h_for_100k():
    p = oracle_project(contingency=True, allow_express=True)
    r = solve(compile_project(p), SolveConfig(time_limit_s=5))
    assert r.makespan == 12 and r.cost == 100_000 and r.status.value == "OPTIMAL"
    modes = {s.activity_id: s.mode_id for s in r.schedule.activities}
    assert modes["A"] == "EXPRESS"
    assert verify_schedule(p, r.schedule).passed


def test_zero_budget_blocks_premium():
    p = oracle_project(contingency=True, allow_express=True, budget_limit=0)
    r = solve(compile_project(p), SolveConfig(time_limit_s=5))
    assert r.makespan == 13 and r.cost == 0


def test_lower_bound_is_valid_on_oracle():
    from constructiq.planning.critical_path import makespan_lower_bound
    for kw, opt in [({}, 11), ({"contingency": True}, 13), ({"contingency": True, "allow_express": True}, 12)]:
        assert makespan_lower_bound(compile_project(oracle_project(**kw))) <= opt
