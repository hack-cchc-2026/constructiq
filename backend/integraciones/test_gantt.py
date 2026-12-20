"""Mini Gantt del chat: plan aprobado y cada opción de una propuesta, sin recalcular."""
from datetime import date, datetime, time, timedelta

import pytest

pytest.importorskip("constructiq.adapters.caso_base_adapter")
from fastapi.testclient import TestClient

from .api import crear_app_demo
from .gantt import ANTES_DIAS, MAX_FILAS, MAX_VISIBLES, VENTANA_DIAS, etiqueta
from .test_api import opcion_a_aprobar

RAPIDO = dict(pisos=2, motor_cfg=dict(cp_time_s=2, hypothesis_cp_time_s=1, max_hypotheses=1),
              baseline_s=2, time_budget_s=10)
FRASE_PROPUESTA = "El hormigón del piso 2 viene atrasado 20 días"
JEFE = dict(remitente="jefe_obra")


def dias(horas):
    d = round(horas / 24, 1)
    return int(d) if d == int(d) else d


@pytest.fixture
def cliente():
    return TestClient(crear_app_demo(**RAPIDO, fecha=None))


def proponer(cliente):
    chat = cliente.post("/terreno/mensaje", json=dict(mensaje_id="WA-1", texto=FRASE_PROPUESTA, **JEFE)).json()
    assert chat["estado"] == "propuesta", chat
    return chat


def cambiadas(antes, nuevo):
    previo = antes.by_id()
    return {s.activity_id for s in nuevo.activities if s.activity_id in previo
            and (previo[s.activity_id].start_h, previo[s.activity_id].end_h, previo[s.activity_id].mode_id)
            != (s.start_h, s.end_h, s.mode_id)}


def revisar(g, proyecto, antes, nuevo, hoy):
    """Lo que el chat necesita para dibujar, calculado aparte de gantt.py."""
    movidas = cambiadas(antes, nuevo)
    assert g["total_cambios"] == len(movidas)
    assert g["termino_dias"] == dias(nuevo.makespan_h - antes.makespan_h)
    assert g["termino_nuevo"] == str((proyecto.start + timedelta(hours=nuevo.makespan_h)).date())
    assert g["dias_ventana"] == VENTANA_DIAS and g["hoy"] == str(hoy)
    filas = g["filas"]
    assert len(filas) <= MAX_FILAS and sum(f["principal"] for f in filas) <= MAX_VISIBLES
    assert g["cambios_fuera"] == len(movidas) - sum(f["movida"] for f in filas)
    assert {f["actividad_id"] for f in filas if f["movida"]} <= movidas
    assert not any(f["actividad_id"] in movidas for f in filas if not f["movida"])
    # Todas tocan la ventana, ordenadas por inicio nuevo; las que se movieron llevan su etiqueta.
    for f in filas:
        assert min(f["antes"][0], f["nuevo"][0]) < VENTANA_DIAS and max(f["antes"][1], f["nuevo"][1]) > 0
        assert bool(f["etiqueta"]) == f["movida"]
        assert " h" not in f["etiqueta"] and "," not in f["etiqueta"]  # días redondeados
        assert f["nombre"] and not f["nombre"].startswith("P0")  # nombre amigable, no el código
    assert [f["inicio_nuevo"] for f in filas] == sorted(f["inicio_nuevo"] for f in filas)
    # Primero las que cambiaron: si hay más cambios en la ventana que filas visibles, todas las
    # visibles son cambios.
    if sum(f["movida"] for f in filas) >= MAX_VISIBLES:
        assert all(f["movida"] for f in filas if f["principal"])
    if movidas:
        # La ventana parte una semana antes del primer cambio, o en hoy si está cerca.
        primero = min(min(antes.by_id()[i].start_h, nuevo.by_id()[i].start_h) for i in movidas)
        esperado = (proyecto.start + timedelta(hours=primero - ANTES_DIAS * 24)).date()
        desde = date.fromisoformat(g["desde"])
        assert desde == esperado or desde == hoy - timedelta(days=2)
        hoy_h = (datetime.combine(hoy, time.min) - proyecto.start.replace(tzinfo=None)).total_seconds() / 3600
        desde_h = (datetime.combine(desde, time.min) - proyecto.start.replace(tzinfo=None)).total_seconds() / 3600
        assert g["hoy_x"] == pytest.approx((hoy_h - desde_h) / 24, abs=1e-3)
        assert any(f["movida"] for f in filas)


def test_cada_opcion_de_la_propuesta_sin_recalcular(cliente):
    chat = proponer(cliente)
    sesion = cliente.app.state.sesion()
    propuesta = sesion.motor.proposals[chat["propuesta_id"]]
    llamadas = len(sesion.motor.proposals)
    for o in chat["alternativas"]:
        r = cliente.get(f"/terreno/propuesta/{chat['propuesta_id']}/gantt", params=dict(alternativa=o["alternativa_id"], **JEFE))
        assert r.status_code == 200, r.text
        g = r.json()
        alt = next(a for a in propuesta.alternatives if a.id == o["alternativa_id"])
        assert (g["tipo"], g["version"], g["alternativa_id"], g["alternativa"]) == ("alternativa", 1, alt.id, o["nombre"])
        revisar(g, sesion.motor.ws.project, propuesta.original_schedule, alt.schedule, sesion.svc.hoy)
    assert len(sesion.motor.proposals) == llamadas  # no se calculó otra propuesta


def test_plan_aprobado(cliente):
    sin_aprobar = cliente.get("/terreno/plan/gantt", params=JEFE).json()
    assert sin_aprobar["version"] == 1 and sin_aprobar["total_cambios"] == 0 and sin_aprobar["termino_dias"] == 0
    assert sin_aprobar["termino_texto"] == "sin cambios"
    assert all(not f["movida"] for f in sin_aprobar["filas"])

    chat = proponer(cliente)
    opcion = opcion_a_aprobar(chat)
    r = cliente.post("/terreno/aprobar", json=dict(propuesta_id=chat["propuesta_id"],
                                                   alternativa_id=opcion["alternativa_id"], **JEFE))
    assert r.status_code == 200, r.text
    sesion = cliente.app.state.sesion()
    propuesta = sesion.motor.proposals[chat["propuesta_id"]]
    g = cliente.get("/terreno/plan/gantt", params=dict(version=2, **JEFE)).json()
    assert (g["tipo"], g["version"], g["propuesta_id"], g["alternativa"]) == ("aprobado", 2, chat["propuesta_id"], opcion["nombre"])
    revisar(g, sesion.motor.ws.project, propuesta.original_schedule, sesion.motor.ws.approved, sesion.svc.hoy)
    # Las mismas partidas que /terreno/plan/cambios (y que el XML para MS Project).
    cambios = cliente.get("/terreno/plan/cambios", params=JEFE).json()["cambios"]
    assert g["total_cambios"] == len(cambios)


def test_errores(cliente):
    assert cliente.get("/terreno/plan/gantt", params=dict(remitente="intruso")).status_code == 403
    r = cliente.get("/terreno/plan/gantt", params=dict(version=3, **JEFE))
    assert r.status_code == 409 and "versión 1" in r.json()["detail"]
    assert cliente.get("/terreno/propuesta/PR-x/gantt", params=dict(alternativa="A1", **JEFE)).status_code == 404
    chat = proponer(cliente)
    url = f"/terreno/propuesta/{chat['propuesta_id']}/gantt"
    assert cliente.get(url, params=dict(alternativa="A9", **JEFE)).status_code == 404
    assert cliente.get(url, params=dict(alternativa="A1", remitente="intruso")).status_code == 403


@pytest.mark.parametrize("horas, modo, texto", [
    (120, False, "+5 d"), (-48, False, "−2 d"), (36, False, "+2 d"), (3, False, "<1 d"), (-8, False, "<1 d"),
    (0, True, "modo"), (0, False, ""), (3, True, "<1 d"),
])
def test_etiqueta(horas, modo, texto):
    assert etiqueta(horas, modo) == texto


def test_el_chat_dibuja_el_plan(cliente):
    html = cliente.get("/terreno/chat").text
    for esperado in ("/terreno/plan/gantt", "/gantt?remitente=", "Ver plan", "Ver cambios", "Ver ${extra} más",
                     "Descargar plan para MS Project", "Plan versión ${g.version}", "g.termino_texto", '"hoy"',
                     "Piso ${p}", "sector ${s}", "data-corto", "::-webkit-scrollbar-thumb:hover",
                     "scrollbar-color: #2a2f33 #0b0d0e", "o.costo_texto", "o.cambios_texto", "resumen_chat"):
        assert esperado in html
