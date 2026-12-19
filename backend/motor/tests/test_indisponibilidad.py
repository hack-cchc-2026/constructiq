"""Indisponibilidades superpuestas de un mismo recurso: se unen, no se suman.

Una grua, mantencion de 10 a 14 y viento de 12 a 16 del segundo dia (la obra parte a las 08:00,
asi que son las horas 26-30 y 28-32): entre 12 y 14 hay 0 gruas, no -1.
Antes CP-SAT, la heuristica y el verificador sumaban las dos y el modelo quedaba infactible
aunque ninguna actividad usara la grua en esas horas.
"""
from constructiq.domain.models import DisruptionEvent, EventType
from constructiq.examples.synthetic_building import BuildingParams, build_project
from constructiq.planning.compiled import compile_project
from constructiq.planning.events import apply_event
from constructiq.planning.replanning import EngineConfig, optimize_scenario
from constructiq.verification.independent_validator import verify_schedule


def _ev(i, rid, a, b, t=EventType.RESOURCE_UNAVAILABLE):
    mg = {"resource_id": rid, "start_h": a, "end_h": b} if t == EventType.RESOURCE_UNAVAILABLE \
        else {"resource_ids": [rid], "start_h": a, "end_h": b}
    return DisruptionEvent(id=i, type=t, effective_h=0, magnitude=mg, evidence=["prueba"], confidence=0.9)


def _aplicar(p, eventos):
    for e in eventos:
        p = apply_event(p, e)
    return p


def _proyecto():
    p = build_project(BuildingParams(floors=2, wall_sectors=3, slab_sectors=2))
    grua = next(r for r in p.resources if r.id == "grua")
    assert grua.capacity == 1
    return p


def test_superpuestas_se_unen_en_el_modelo_compilado():
    p = _aplicar(_proyecto(), [_ev("MANT", "grua", 26, 30), _ev("VIENTO", "grua", 28, 32, EventType.WEATHER)])
    cp = compile_project(p)
    grua = next(r for r in cp.res if r.id == "grua")
    assert grua.unavail, "las indisponibilidades deben caer en horas laborales"
    assert all(u <= grua.cap + grua.extra_max for _, _, u in grua.unavail)
    # Tramos sin solape: a lo mas una indisponibilidad vigente en cada hora laboral.
    tramos = sorted(grua.unavail)
    assert all(b1 <= a2 for (_, b1, _), (a2, _, _) in zip(tramos, tramos[1:]))


def test_superpuestas_no_vuelven_infactible_el_programa():
    p = _aplicar(_proyecto(), [_ev("MANT", "grua", 26, 30), _ev("VIENTO", "grua", 28, 32, EventType.WEATHER)])
    cfg = EngineConfig(cp_time_s=30, n_orders=4, workers=4, cp_deterministic_time=1.0)
    r = optimize_scenario(p, None, cfg, objectives=("makespan", "cost"))
    assert r.schedule is not None
    assert verify_schedule(p, r.schedule).passed


def test_union_respeta_la_suma_bajo_el_tope():
    from constructiq.planning.compiled import merge_unavailability

    # Una grua: 10-14 y 12-16 -> 0 gruas entre 10 y 16, en un solo tramo.
    assert merge_unavailability([(10, 14, 1), (12, 16, 1)], 1) == [(10, 16, 1)]
    # Dos gruas: cada evento saca una distinta; entre 12 y 14 faltan las dos.
    assert merge_unavailability([(10, 14, 1), (12, 16, 1)], 2) == [(10, 12, 1), (12, 14, 2), (14, 16, 1)]
    # Tramos separados no se mezclan; vacios e invalidos se ignoran.
    assert merge_unavailability([(0, 2, 1), (5, 6, 1), (7, 7, 1)], 1) == [(0, 2, 1), (5, 6, 1)]


def test_verificador_rechaza_uso_de_grua_en_ventana_bloqueada():
    """La union no debe ablandar el veto: usar la grua mientras esta bloqueada sigue siendo invalido."""
    base = _proyecto()
    cfg = EngineConfig(cp_time_s=30, n_orders=4, workers=4, cp_deterministic_time=1.0)
    s = optimize_scenario(base, None, cfg, objectives=("makespan", "cost")).schedule
    # Bloquear la grua justo cuando el programa la usa por primera vez (dos eventos superpuestos).
    from constructiq.planning.compiled import compile_project as _c
    acts = {a.id: a for a in base.activities}
    uso = min((x for x in s.activities if any(u.resource_id == "grua" for m in acts[x.activity_id].modes
                                              for u in m.resources)), key=lambda x: x.start_h)
    p = _aplicar(base, [_ev("MANT", "grua", uso.start_h, uso.end_h),
                        _ev("VIENTO", "grua", uso.start_h, uso.end_h, EventType.WEATHER)])
    rep = verify_schedule(p, s)
    assert not rep.passed and any(v.code == "RESOURCE_CAPACITY" for v in rep.violations)
