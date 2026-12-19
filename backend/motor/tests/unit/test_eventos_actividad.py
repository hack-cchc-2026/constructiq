"""Identidad lógica de ACTIVITY_DELAY: (tipo, actividad, supply_lot_id) y conciliación antes de aplicar."""
from constructiq.domain.models import DisruptionEvent, EventType
from constructiq.examples.synthetic_building import BuildingParams, build_project
from constructiq.planning.events import apply_event, detect_contradictions, reconcile_activity_delays


def ev(id_, act, nb, lote=None, t=0, grupo=None):
    mg = {"activity_id": act, "not_before_h": nb}
    if lote is not None:
        mg["supply_lot_id"] = lote
    if grupo is not None:
        mg["alternative_group"] = grupo
    return DisruptionEvent(id=id_, type=EventType.ACTIVITY_DELAY, effective_h=t, magnitude=mg, evidence=["ref"])


def test_dos_lotes_sobre_una_actividad_no_son_contradictorios_y_rige_el_maximo():
    eventos = [ev("a", "X", 100, "AC-P6"), ev("b", "X", 140, "HO-P6")]
    assert detect_contradictions(eventos) == []
    vigentes, dec = reconcile_activity_delays(eventos)
    assert [e.id for e in vigentes] == ["a", "b"]
    assert dec == [dict(tipo="materiales_obligatorios", actividad="X", lotes=["AC-P6", "HO-P6"], release_h=140)]
    p = build_project(BuildingParams(floors=1, wall_sectors=2, slab_sectors=1))
    aid = p.activities[0].id
    q = p
    for e in [ev("a", aid, 100, "AC-P6"), ev("b", aid, 140, "HO-P6")]:
        q = apply_event(q, e)
    assert q.activity(aid).release_h == max(140, p.activity(aid).release_h or 0)


def test_sin_supply_lot_id_se_conserva_la_identidad_anterior():
    eventos = [ev("a", "X", 100), ev("b", "X", 140)]
    assert detect_contradictions(eventos) == ["eventos a y b contradictorios sobre X"]


def test_mismo_lote_y_actividad_con_otro_valor_en_el_mismo_instante_es_contradiccion():
    assert detect_contradictions([ev("a", "X", 100, "AC-P6"), ev("b", "X", 140, "AC-P6")])


def test_duplicado_exacto_rige_uno():
    vigentes, dec = reconcile_activity_delays([ev("a", "X", 100, "AC-P6"), ev("b", "X", 100, "AC-P6")])
    assert [e.id for e in vigentes] == ["a"]
    assert dec == [dict(tipo="duplicado_exacto", evento="b", igual_a="a")]


def test_actualizacion_posterior_reemplaza_aunque_adelante_la_fecha():
    viejo, nuevo = ev("a", "X", 140, "AC-P6", t=10), ev("b", "X", 100, "AC-P6", t=20)
    assert detect_contradictions([viejo, nuevo]) == []
    vigentes, dec = reconcile_activity_delays([viejo, nuevo])
    assert [e.id for e in vigentes] == ["b"]
    assert dec == [dict(tipo="actualizacion_posterior", reemplazado="a", por=["b"])]


def test_proveedores_alternativos_rige_el_primero_que_llega_no_el_maximo():
    eventos = [ev("a", "X", 180, "AC-P6", grupo="acero-P6"), ev("b", "X", 120, "AC-P6-ALT", grupo="acero-P6"),
               ev("c", "X", 150, "HO-P6")]
    vigentes, dec = reconcile_activity_delays(eventos)
    assert sorted(e.id for e in vigentes) == ["b", "c"]
    assert dict(tipo="proveedores_alternativos", actividad="X", grupo="acero-P6", rige="b",
                descartados=["a"]) in dec
    assert any(d["tipo"] == "materiales_obligatorios" and d["release_h"] == 150 for d in dec)


def test_otros_tipos_pasan_sin_cambios():
    otro = DisruptionEvent(id="r", type=EventType.RESOURCE_UNAVAILABLE, effective_h=0,
                           magnitude={"resource_id": "grua", "start_h": 0, "end_h": 8}, evidence=["x"])
    vigentes, dec = reconcile_activity_delays([otro, ev("a", "X", 100, "AC-P6")])
    assert [e.id for e in vigentes] == ["r", "a"] and dec == []


def test_proveedores_alternativos_con_hechos_incompatibles_del_mismo_lote_no_ocultan_la_contradiccion():
    """Dos reportes del MISMO lote y mismo instante con distinto valor no son proveedores alternativos
    aunque traigan el mismo alternative_group: no rige el mínimo, quedan ambos y van a revisión."""
    eventos = [ev("a", "X", 100, "AC-P6", grupo="G"), ev("b", "X", 140, "AC-P6", grupo="G")]
    assert detect_contradictions(eventos) == ["eventos a y b contradictorios sobre X"]
    vigentes, dec = reconcile_activity_delays(eventos)
    assert [e.id for e in vigentes] == ["a", "b"]
    assert dec[-1]["tipo"] == "grupo_alternativo_con_hechos_incompatibles"
    assert detect_contradictions(vigentes)  # la conciliación no borra la contradicción
