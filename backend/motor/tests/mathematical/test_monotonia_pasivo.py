"""Propiedades del programa pasivo con orden por recurso (EngineConfig.passive_order="por_recurso").

Bajo secuencia fija (el orden vigente en cada recurso y material compartido), calendario fijo y
restricciones de inicio crecientes, ningún inicio y por lo tanto ningún término puede bajar:
    release(d2) >= release(d1)  =>  inicio_i(d2) >= inicio_i(d1) para toda i, y C(d2) >= C(d1).
El esquema serial anterior ("serial") no cumple esto (docs/motor/monotonia_pasivo.md).
"""
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from constructiq.examples.synthetic_building import BuildingParams, build_project
from constructiq.planning.compiled import compile_project
from constructiq.planning.heuristic import _orden_por_recurso, passive_schedule, to_schedule
from constructiq.planning.replanning import EngineConfig, optimize_scenario


@pytest.fixture(scope="module")
def caso():
    p = build_project(BuildingParams(floors=3, wall_sectors=3, slab_sectors=2))
    cfg = EngineConfig(cp_time_s=30, n_orders=4, workers=4, cp_deterministic_time=1.0)
    ref = optimize_scenario(p, None, cfg, objectives=("makespan", "cost")).schedule
    orden = sorted(p.activities, key=lambda a: ref.by_id()[a.id].start_h)
    return p, ref, [a.id for a in orden]


def _pasivo(p, ref, atrasos: dict[str, int], politica="por_recurso"):
    q = p.model_copy(deep=True)
    refs = ref.by_id()
    for a in q.activities:
        if a.id in atrasos:
            a.release_h = max(a.release_h or 0, refs[a.id].start_h + atrasos[a.id])
    cp = compile_project(q)
    res = passive_schedule(cp, ref, politica)
    assert res.feasible
    return to_schedule(cp, res, "pasivo"), cp


@settings(max_examples=25, deadline=None, derandomize=True, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(k=st.integers(min_value=0, max_value=10**6), d1=st.integers(0, 240), extra=st.integers(0, 240))
def test_pasivo_por_recurso_es_monotono(caso, k, d1, extra):
    p, ref, ids = caso
    objetivo = ids[k % len(ids)]
    s1, _ = _pasivo(p, ref, {objetivo: d1})
    s2, _ = _pasivo(p, ref, {objetivo: d1 + extra})
    assert s2.makespan_h >= s1.makespan_h
    a1, a2 = s1.by_id(), s2.by_id()
    assert all(a2[i].start_h >= a1[i].start_h for i in a1)


@settings(max_examples=15, deadline=None, derandomize=True, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(k1=st.integers(0, 10**6), k2=st.integers(0, 10**6), d=st.integers(0, 200), e1=st.integers(0, 120),
       e2=st.integers(0, 120))
def test_pasivo_por_recurso_es_monotono_con_dos_atrasos(caso, k1, k2, d, e1, e2):
    """Dos lotes que afectan actividades distintas: subir cualquiera de los dos no baja nada."""
    p, ref, ids = caso
    x, y = ids[k1 % len(ids)], ids[k2 % len(ids)]
    s1, _ = _pasivo(p, ref, {x: d, y: d})
    s2, _ = _pasivo(p, ref, {x: d + e1, y: d + e2})
    assert s2.makespan_h >= s1.makespan_h


def test_pasivo_por_recurso_conserva_el_orden_vigente_y_no_adelanta(caso):
    p, ref, ids = caso
    objetivo = ids[len(ids) // 2]
    s, cp = _pasivo(p, ref, {objetivo: 168})
    refs, ss = ref.by_id(), s.by_id()
    assert all(ss[i].start_h >= refs[i].start_h for i in ss)       # nada se adelanta
    modos = {a.idx: next(m.k for m in a.modes if m.id == refs[a.id].mode_id) for a in cp.acts}
    orden = sorted(range(len(cp.acts)), key=lambda i: refs[cp.acts[i].id].start_h)
    for grupo in _orden_por_recurso(cp, modos, orden):
        inicios = [ss[cp.acts[i].id].start_h for i in grupo]
        assert all(b >= max(inicios[:n + 1]) for n, b in enumerate(inicios[1:])), "alguien adelantó a otra"


def test_sin_atraso_ambas_politicas_dan_el_programa_vigente(caso):
    p, ref, _ = caso
    for politica in ("serial", "por_recurso"):
        s, _ = _pasivo(p, ref, {}, politica)
        assert s.makespan_h == ref.makespan_h


def test_politica_desconocida_falla():
    p = build_project(BuildingParams(floors=1, wall_sectors=2, slab_sectors=1))
    with pytest.raises(ValueError, match="orden pasivo"):
        passive_schedule(compile_project(p), optimize_scenario(p, None, EngineConfig(cp_time_s=5)).schedule, "otro")
