"""Reproducibilidad: con tiempo determinista, CP-SAT entrega el mismo programa en corridas repetidas."""
from constructiq.examples.synthetic_building import BuildingParams, build_project
from constructiq.planning.replanning import EngineConfig, optimize_scenario


def test_deterministic_time_is_repeatable():
    p = build_project(BuildingParams(floors=2, wall_sectors=3, slab_sectors=2))
    cfg = EngineConfig(cp_time_s=30, n_orders=4, workers=4, cp_deterministic_time=1.0)
    runs = [optimize_scenario(p, None, cfg, objectives=("makespan", "cost")) for _ in range(2)]
    assert all(r.schedule is not None for r in runs)
    a, b = (r.schedule for r in runs)
    assert a.makespan_h == b.makespan_h
    assert [(x.activity_id, x.start_h, x.mode_id) for x in a.activities] == \
        [(x.activity_id, x.start_h, x.mode_id) for x in b.activities]


def test_passive_is_the_current_schedule_when_still_feasible():
    """Regresion (demo): sin contingencia, el pasivo debe ser el programa vigente, no un SSGS peor."""
    import json
    from pathlib import Path

    from constructiq.adapters.caso_base_adapter import build_from_caso_base
    from constructiq.planning.replanning import passive_impact

    datos = json.loads((Path(__file__).resolve().parents[3] / "data" / "caso_base.json").read_text())
    datos["demo"]["pisos_tipo"] = 2
    project, _, _ = build_from_caso_base(datos)
    cfg = EngineConfig(cp_time_s=30, n_orders=4, workers=4, cp_deterministic_time=2.0)
    approved = optimize_scenario(project, None, cfg, objectives=("makespan", "cost")).schedule
    s, rep = passive_impact(project, approved)
    assert rep.passed and s.n_changes == 0 and s.makespan_h == approved.makespan_h
