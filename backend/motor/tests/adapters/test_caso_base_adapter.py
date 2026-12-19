"""Adaptador del caso base del equipo (fixture copiado de main:data/caso_base.json)."""
import copy
import json
from pathlib import Path

import pytest

from constructiq.adapters.caso_base_adapter import (
    CasoBaseAssumptions, build_from_caso_base, floor_cycle_metrics, load_caso_base,
)
from constructiq.domain.models import DataStatus
from constructiq.planning.capacity import capacity_analysis
from constructiq.planning.compiled import compile_project
from constructiq.planning.heuristic import best_of, run_portfolio, to_schedule
from constructiq.verification.independent_validator import verify_schedule

FIX = Path(__file__).parents[1] / "fixtures" / "caso_base.json"


@pytest.fixture(scope="module")
def data():
    return load_caso_base(FIX)


def expected_count(d, floors):
    seq = d["secuencia_piso_tipo"]
    n = 0
    for g in ("muros", "losas"):
        tasks = seq[g]["partidas_por_ciclo"]
        cures = sum(1 for t in tasks if "hormig" in t["id"] and not any(t["id"] in s["predecesoras"] for s in tasks))
        n += seq[g]["ciclos_por_piso"] * (len(tasks) + cures)
    return floors * n


@pytest.mark.parametrize("floors", [None, 2, 22])
def test_activity_count_is_data_driven(data, floors):
    p, rep, _ = build_from_caso_base(data, floors=floors)
    F = floors or data["demo"]["pisos_tipo"]
    assert len(p.activities) == expected_count(data, F)
    compile_project(p)  # aciclico y consistente


def test_durations_converted_from_days(data):
    p, rep, _ = build_from_caso_base(data, floors=1)
    assert p.activity("P01-MUR1-enfierradura_muros").modes[0].duration_h == 16
    assert p.activity("P01-LOS1-moldaje_losa").modes[0].duration_h == 24
    hor = p.activity("P01-LOS1-hormigon_losa")
    assert not hor.divisible and [m.id for m in hor.modes if m.enabled] == ["CONV_A"]


def test_mapping_report_flags_assumptions_and_never_applies_day_factors(data):
    p, rep, hyps = build_from_caso_base(data)
    assert rep.status == DataStatus.NEEDS_CONFIRMATION
    assert {h.kind for h in hyps} == {"add_crew", "material_option", "extended_shift"}
    assert all("NO se aplican" in h["note"] for h in rep.hypotheses)
    assert any(e.original_field == "precios_unitarios_uf" and e.status == DataStatus.MISSING_DATA for e in rep.not_used)
    assert "Informe de mapeo" in rep.to_markdown()
    assert p.budget.limit_clp is None and p.budget.daily_avoidable_cost_clp is None  # sin inventar


def test_schedule_from_base_case_is_verified(data):
    p, _, _ = build_from_caso_base(data, floors=3)
    cp = compile_project(p)
    s = to_schedule(cp, best_of(run_portfolio(cp, n_orders=4)), "h")
    assert verify_schedule(p, s).passed
    m = floor_cycle_metrics(p, s)
    assert len(m["floor_start_offset_days"]) == 2


def test_capacity_analysis_detects_impossible_target(data):
    p, _, _ = build_from_caso_base(data)
    c = capacity_analysis(p, target_floor_offset_days=8)
    assert c.target_feasible is False
    req = {x.resource_id: x.required_capacity_for_target for x in c.resources}
    assert req["mol"] == 3 and req["enf"] == 3
    p3, _, _ = build_from_caso_base(data, CasoBaseAssumptions(crews_per_kind=3, crane_use={}))
    assert capacity_analysis(p3, target_floor_offset_days=8).target_feasible is True


def test_equivalent_inputs_produce_equivalent_models(data):
    """Reordenar claves y partidas (respetando ids) no cambia el modelo."""
    d2 = copy.deepcopy(data)
    for g in ("muros", "losas"):
        d2["secuencia_piso_tipo"][g]["partidas_por_ciclo"].reverse()
    d2 = json.loads(json.dumps(d2, sort_keys=True))
    a, _, _ = build_from_caso_base(data, floors=2)
    b, _, _ = build_from_caso_base(d2, floors=2)
    assert {x.id: x.modes[0].duration_h for x in a.activities} == {x.id: x.modes[0].duration_h for x in b.activities}
    assert {(p.pred, p.succ) for p in a.precedences} == {(p.pred, p.succ) for p in b.precedences}


def test_changed_quantities_and_unknown_task_kind(data):
    d2 = copy.deepcopy(data)
    d2["secuencia_piso_tipo"]["muros"]["ciclos_por_piso"] = 2
    d2["secuencia_piso_tipo"]["losas"]["partidas_por_ciclo"].append(
        {"id": "impermeabilizacion_losa", "predecesoras": ["hormigon_losa"], "dias": 1})
    p, rep, _ = build_from_caso_base(d2, floors=2)
    assert "crew_impermeabilizacion_losa" in {r.id for r in p.resources}
    assert any(e.original_field.endswith("impermeabilizacion_losa") for e in rep.entries)
    compile_project(p)


def test_maturity_shortens_alternative_waits(data):
    p, _, _ = build_from_caso_base(data, floors=1)
    w = p.metadata["alt_waits_h"]
    assert w["losas/HRI_B"] < 48 and w["muros/ACEL_A"] < 24
