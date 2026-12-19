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


def test_passive_right_shift_does_not_push_unrelated_work():
    """Regresion: el pasivo no adelanta nada y un atraso no desplaza toda la obra.

    Antes se exigian inicios no decrecientes en todo el proyecto: retrasar una sola actividad
    empujaba a todas las que partian despues, aunque no dependieran de ella.
    """
    from constructiq.planning.compiled import compile_project
    from constructiq.planning.heuristic import passive_schedule, to_schedule

    p = build_project(BuildingParams(floors=3, wall_sectors=3, slab_sectors=2))
    cfg = EngineConfig(cp_time_s=30, n_orders=4, workers=4, cp_deterministic_time=1.0)
    ref = optimize_scenario(p, None, cfg, objectives=("makespan", "cost")).schedule
    refs = ref.by_id()
    q = p.model_copy(deep=True)
    # Atraso: la actividad que parte a mitad del programa queda disponible 1 semana despues.
    target = sorted(q.activities, key=lambda a: refs[a.id].start_h)[len(q.activities) // 2]
    target.release_h = refs[target.id].start_h + 168
    cp = compile_project(q)
    res = passive_schedule(cp, ref)
    assert res.feasible
    s = to_schedule(cp, res, "pasivo").by_id()
    assert all(s[k].start_h >= refs[k].start_h for k in s)  # nada se adelanta
    assert s[target.id].start_h >= refs[target.id].start_h + 168
    unmoved = [k for k in s if refs[k].start_h > refs[target.id].start_h and s[k].start_h == refs[k].start_h]
    assert unmoved, "un atraso local no debe mover todas las actividades posteriores"
