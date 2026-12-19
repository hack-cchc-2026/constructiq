"""Escalabilidad: el motor entrega un programa verificado para 1, 6 y 22 pisos y para un
proyecto sin pisos. Las de 22 pisos llevan la marca ``slow`` (pytest -m slow)."""
from pathlib import Path

import pytest

from constructiq.adapters.caso_base_adapter import build_from_caso_base, load_caso_base
from constructiq.examples.random_instances import random_project
from constructiq.examples.synthetic_building import BuildingParams, build_project
from constructiq.planning.replanning import EngineConfig, optimize_scenario

FIXTURE = Path(__file__).parents[1] / "fixtures" / "caso_base.json"
FAST = EngineConfig(cp_time_s=5, n_orders=6, workers=4)


def _check(p, cfg=FAST):
    r = optimize_scenario(p, cfg=cfg)
    assert r.schedule is not None and r.report.passed
    assert r.lower_bound <= r.schedule.makespan_h
    if r.heuristic_makespan is not None:
        assert r.schedule.makespan_h <= r.heuristic_makespan  # nunca peor que la heuristica
    return r


def test_one_floor_is_solved_to_optimality():
    r = _check(build_project(BuildingParams(floors=1)))
    assert r.cpsat_status == "OPTIMAL" and r.schedule.makespan_h == r.lower_bound


def test_caso_base_one_floor():
    _check(build_from_caso_base(load_caso_base(FIXTURE), floors=1)[0])


def test_six_floors():
    p = build_project(BuildingParams(floors=6))
    assert len(p.activities) == 6 * 32
    _check(p)


@pytest.mark.parametrize("seed", [1, 3, 7])
def test_project_without_floors(seed):
    """Red generica sin estructura de pisos: el motor no supone pisos."""
    _check(random_project(seed, n=40))


@pytest.mark.slow
def test_twenty_two_floors_synthetic():
    p = build_project(BuildingParams(floors=22))
    assert len(p.activities) == 704
    _check(p, EngineConfig(cp_time_s=15, n_orders=6, workers=8, lns_time_s=20))


@pytest.mark.slow
def test_twenty_two_floors_caso_base():
    _check(build_from_caso_base(load_caso_base(FIXTURE), floors=22)[0],
           EngineConfig(cp_time_s=15, n_orders=6, workers=8))
