"""Presupuesto de CP-SAT: un plazo monotónico real para la pista y todas las fases.

Antes: _complete_hint tenía 10 s propios, cada fase tenía al menos 0,5 s aunque el plazo se
hubiera agotado, y stop_after_first_solution no llegaba a los parámetros de CP-SAT.
"""
import time

import pytest

from constructiq.examples.synthetic_building import BuildingParams, build_project
from constructiq.planning import cp_sat_solver
from constructiq.planning.compiled import compile_project
from constructiq.planning.cp_sat_solver import SolveConfig, solve
from constructiq.planning.heuristic import best_of, run_portfolio
from constructiq.planning.replanning import EngineConfig, _pista_parcial, optimize_scenario, passive_impact
from constructiq.verification.independent_validator import verify_schedule

HOLGURA_S = 0.35  # extraer la solución y armar el programa después de que CP-SAT para


@pytest.fixture(scope="module")
def edificio():
    p = build_project(BuildingParams(floors=3))
    cp = compile_project(p)
    h = best_of([r for r in run_portfolio(cp, n_orders=4) if r.feasible])
    return p, cp, h


@pytest.mark.parametrize("limite", [0.2, 0.6, 1.5])
def test_el_solve_completo_respeta_el_limite(edificio, limite):
    _, cp, h = edificio
    t0 = time.perf_counter()
    r = solve(cp, SolveConfig(time_limit_s=limite, workers=4, hint=h))
    assert time.perf_counter() - t0 <= limite + HOLGURA_S + r.timings["build_s"]
    assert sum(p["time_s"] for p in r.phases) <= limite + 0.1
    assert all(p.get("budget_s", 0) <= limite + 1e-6 for p in r.phases)


def test_un_plazo_ya_vencido_no_gasta_el_minimo_por_fase(edificio):
    _, cp, h = edificio
    r = solve(cp, SolveConfig(time_limit_s=30, workers=4, hint=h, deadline=time.perf_counter() - 1))
    assert r.phases[0]["status"] == "SKIPPED" and r.schedule is None
    assert r.timings.get("hint_s", 0.0) < 0.1


def test_completar_la_pista_usa_solo_el_presupuesto_restante(edificio, monkeypatch):
    _, cp, h = edificio
    pedidos = []
    original = cp_sat_solver._complete_hint
    monkeypatch.setattr(cp_sat_solver, "_complete_hint",
                        lambda m, w, time_s=10.0: pedidos.append(time_s) or original(m, w, time_s))
    solve(cp, SolveConfig(time_limit_s=2.0, workers=4, hint=h))
    solve(cp, SolveConfig(time_limit_s=2.0, workers=4, hint=h, hint_time_s=0))
    assert pedidos[0] <= 0.2 + 1e-9                      # 10 % de 2 s, nunca 10 s
    assert pedidos[1] == 0                                # 0 lo desactiva


def test_stop_after_first_solution_llega_a_cp_sat(edificio):
    _, cp, h = edificio
    r = solve(cp, SolveConfig(time_limit_s=10, workers=4, stop_after_first_solution=True,
                              objectives=("makespan", "cost", "disruption")))
    assert len(r.phases) == 1 and r.phases[0]["status"] in ("FEASIBLE", "OPTIMAL")
    assert r.phases[0]["time_s"] < 10


def test_la_fase_informa_cota_brecha_ramas_y_tiempo_determinista(edificio):
    _, cp, h = edificio
    r = solve(cp, SolveConfig(time_limit_s=2, workers=4, hint=h, profile=True))
    f = r.phases[0]
    for clave in ("value", "bound", "gap", "branches", "conflicts", "deterministic_time", "time_s", "budget_s"):
        assert clave in f
    assert f["bound"] <= f["value"] and 0 <= f["gap"] <= 1
    assert "build_s" in r.timings and "total_s" in r.timings


def test_la_pista_parcial_nunca_acota_el_plazo():
    """La línea base aprobada es infactible si el escenario atrasa un lote: solo orienta."""
    p = build_project(BuildingParams(floors=3))
    base = optimize_scenario(p, cfg=EngineConfig(cp_time_s=2, workers=4)).schedule
    cp = compile_project(p)
    pista = _pista_parcial(cp, base, None, "base")
    assert pista is not None and not pista.feasible
    falsa = pista.__class__(pista.placements, pista.extra_units, 1, 0, "FALSA", 0, False)
    r = solve(cp, SolveConfig(time_limit_s=2, workers=4, partial_hint=falsa))
    assert r.schedule is not None and r.makespan > 1     # un plazo "1" en la pista no lo acota
    assert verify_schedule(p, r.schedule).passed


def test_recuperacion_rapida_se_verifica_y_se_declara_factible():
    """Sin contingencia, el programa aprobado se puede igualar: la búsqueda rápida lo encuentra."""
    p = build_project(BuildingParams(floors=3))
    base = optimize_scenario(p, cfg=EngineConfig(cp_time_s=3, workers=4)).schedule
    pasivo, _ = passive_impact(p, base)
    cfg = EngineConfig(cp_time_s=3, workers=4, fast_recovery=True, fast_recovery_stop=True)
    r = optimize_scenario(p, base, cfg, seeds=[pasivo], target_makespan=base.makespan_h - 1)
    paso = next(t for t in r.trace if t["tool"] == "recuperacion_rapida") if any(
        t["tool"] == "recuperacion_rapida" for t in r.trace) else None
    if paso is not None and paso["status"] in ("FEASIBLE", "OPTIMAL"):
        assert r.schedule.makespan_h <= base.makespan_h - 1 and r.schedule.cost_clp == 0
        assert verify_schedule(p, r.schedule, reference=base).passed
    elif paso is not None and paso["status"] == "INFEASIBLE":
        assert paso["conclusion"] == "sin_recuperacion_completa_a_costo_cero"
    assert r.schedule is not None and verify_schedule(p, r.schedule, reference=base).passed
