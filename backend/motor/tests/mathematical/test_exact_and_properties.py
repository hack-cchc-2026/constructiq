"""Validacion matematica: enumeracion exhaustiva, heuristica vs CP-SAT, cotas, propiedades."""
import itertools

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from constructiq.examples.random_instances import random_project
from constructiq.planning.compiled import compile_project
from constructiq.planning.cp_sat_solver import SolveConfig, solve
from constructiq.planning.critical_path import makespan_lower_bound
from constructiq.planning.heuristic import SerialScheduler, best_of, run_portfolio, to_schedule
from constructiq.verification.independent_validator import verify_schedule


def exhaustive_optimum(cp) -> int:
    """Optimo exacto para objetivo regular: el espacio de SSGS sobre todas las listas
    topologicas contiene un programa optimo (Kolisch 1996). Enumeracion completa."""
    n = len(cp.acts)
    preds = {i: {cp.edges[e].i for e in cp.acts[i].preds} for i in range(n)}
    best = None
    for perm in itertools.permutations(range(n)):
        pos = {a: k for k, a in enumerate(perm)}
        if any(pos[p] > pos[i] for i in range(n) for p in preds[i]):
            continue
        order = list(perm)
        modes_lists = [range(len(cp.acts[i].modes)) for i in range(n)]
        for modes in itertools.product(*modes_lists):
            class S(SerialScheduler):
                def _mode_candidates(self, a, pl, _m=modes):
                    return [a.modes[_m[a.idx]]]
            r = S(cp).run(lambda cand, pl, s, o=order: min(cand, key=o.index), "ENUM", 0)
            if r.feasible and (best is None or r.makespan < best):
                best = r.makespan
    return best


@pytest.mark.parametrize("seed", range(12))
def test_cpsat_matches_exhaustive_enumeration(seed):
    p = random_project(seed, n=6)
    cp = compile_project(p)
    opt = exhaustive_optimum(cp)
    r = solve(cp, SolveConfig(time_limit_s=10, objectives=("makespan",)))
    assert r.status.value == "OPTIMAL"
    assert r.makespan == opt
    assert makespan_lower_bound(cp) <= opt
    assert verify_schedule(p, r.schedule).passed


@pytest.mark.parametrize("seed", range(6))
def test_multimode_cpsat_matches_exhaustive(seed):
    p = random_project(100 + seed, n=5, multimode=True)
    cp = compile_project(p)
    opt = exhaustive_optimum(cp)
    r = solve(cp, SolveConfig(time_limit_s=10, objectives=("makespan",)))
    assert r.status.value == "OPTIMAL" and r.makespan == opt
    assert verify_schedule(p, r.schedule).passed


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.integers(0, 10_000), st.booleans(), st.booleans())
def test_property_heuristic_cpsat_bounds_and_verifier(seed, continuous, multimode):
    """Para instancias aleatorias (calendario laboral o continuo, fisicas incluidas):
    LB <= CP-SAT <= mejor heuristica, y ambos programas pasan el verificador independiente."""
    p = random_project(seed, n=8, continuous=continuous, multimode=multimode, physical_prob=0.2)
    cp = compile_project(p)
    h = best_of(run_portfolio(cp, n_orders=8, mode_policies=("cheapest", "fastest")))
    assert h is not None
    hs = to_schedule(cp, h, "h")
    rep = verify_schedule(p, hs)
    assert rep.passed, rep.violations
    r = solve(cp, SolveConfig(time_limit_s=5, hint=h, objectives=("makespan", "cost")))
    assert r.schedule is not None
    assert verify_schedule(p, r.schedule).passed
    assert makespan_lower_bound(cp) <= r.makespan <= h.makespan


def test_infeasible_resource_requirement_detected():
    from constructiq.domain.models import ExecutionMode, ResourceUsage
    p = random_project(3, n=4)
    a = p.activities[0]
    a.modes[0] = ExecutionMode(id="m0", duration_h=2, resources=[ResourceUsage(resource_id="R0", quantity=99)])
    r = solve(compile_project(p), SolveConfig(time_limit_s=5))
    assert r.status.value == "INFEASIBLE" and r.schedule is None


def test_infeasible_deadline_detected():
    p = random_project(5, n=5)
    p.activities[-1].deadline_h = 0
    r = solve(compile_project(p), SolveConfig(time_limit_s=5))
    assert r.status.value == "INFEASIBLE"


def test_zero_slack_chain_is_exact():
    """Cadena sin holgura: plazo = suma de duraciones + desfases, sin recursos."""
    from datetime import datetime
    from constructiq.domain.models import Activity, CalendarSpec, ExecutionMode, Precedence, Project
    acts = [Activity(id=f"c{i}", modes=[ExecutionMode(id="m", duration_h=d)]) for i, d in enumerate([3, 5, 2, 7])]
    prec = [Precedence(pred=f"c{i}", succ=f"c{i+1}", lag_h=1) for i in range(3)]
    p = Project(id="chain", name="c", start=datetime(2027, 1, 4), calendar=CalendarSpec.always(),
                activities=acts, precedences=prec)
    cp = compile_project(p)
    r = solve(cp, SolveConfig(time_limit_s=5))
    assert r.makespan == 3 + 5 + 2 + 7 + 3 == makespan_lower_bound(cp)
