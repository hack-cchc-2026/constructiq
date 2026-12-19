"""Canal de terreno de punta a punta: mensaje -> abastecimiento -> motor -> aprobación.

Usa el caso base con 2 pisos (HO-P2) para que corra rápido; la demo con 12 pisos y HO-P6 está
en la prueba marcada como slow.
"""
from datetime import date

import pytest

pytest.importorskip("constructiq.adapters.caso_base_adapter")
from fastapi import FastAPI
from fastapi.testclient import TestClient

from constructiq.domain.models import DisruptionEvent, EventType
from .api import crear_app_demo, crear_router, nueva_sesion
from .canal import SesionTerreno, SolicitudAprobacion
from .config import ConfigTerreno

# Programa base reproducible: limite de CP-SAT en tiempo determinista (el de reloj, holgado, no
# corta antes). Con limite por reloj la holgura del base variaba y un atraso de 2 dias podia caber
# en ella (sin_cambios) o no (propuesta) segun la carga de la maquina.
RAPIDO = dict(pisos=2, motor_cfg=dict(cp_time_s=30, hypothesis_cp_time_s=1, max_hypotheses=1,
                                      cp_deterministic_time=1.0),
              baseline_s=30, time_budget_s=10)
FRASE_DEMO = "El hormigón del piso 2 viene atrasado 2 días"


@pytest.fixture
def app():
    return crear_app_demo(**RAPIDO)


@pytest.fixture
def cliente(app):
    return TestClient(app)


def enviar(cliente, texto, mid="WA-0001", remitente="jefe_obra"):
    return cliente.post("/terreno/mensaje", json=dict(mensaje_id=mid, remitente=remitente, texto=texto))


def test_demo_de_punta_a_punta(cliente):
    r = enviar(cliente, FRASE_DEMO)
    assert r.status_code == 200
    chat = r.json()
    assert chat["estado"] == "propuesta" and chat["lote_id"] == "HO-P2" and chat["novedad_registrada"]
    assert "2 días de atraso" in chat["resumen"]
    assert 1 <= len(chat["alternativas"]) <= 3
    primera = chat["alternativas"][0]
    assert primera["recomendada"] and primera["opcion"] == 1
    assert all({"dias_atraso", "costo_clp", "alternativa_id"} <= set(o) for o in chat["alternativas"])
    assert len(chat["texto"]) < 600 and "Toca una opción" in chat["texto"]

    # Reintento del mismo mensaje: misma respuesta, sin registrar otra novedad.
    otra = enviar(cliente, FRASE_DEMO).json()
    assert otra["repetido"] and otra["propuesta_id"] == chat["propuesta_id"]
    lotes = cliente.get("/terreno/demo/lotes").json()["lotes"]
    assert [l for l in lotes if l["id"] == "HO-P2"][0]["en_riesgo"]

    toque = dict(propuesta_id=chat["propuesta_id"], alternativa_id=primera["alternativa_id"],
                 remitente="jefe_obra")
    a = cliente.post("/terreno/aprobar", json=toque)
    assert a.status_code == 200 and a.json()["version"] == 2
    assert "Aprobado por Jefe de obra (demo)" in a.json()["texto"]
    assert cliente.post("/terreno/aprobar", json=toque).json()["repetido"]
    # Tras aprobar, el material debe estar disponible para todas las partidas del lote.
    lotes = cliente.get("/terreno/demo/lotes").json()["lotes"]
    assert not [l for l in lotes if l["id"] == "HO-P2"][0]["en_riesgo"]


def test_reintento_no_duplica_la_novedad():
    sesion = nueva_sesion(**RAPIDO)
    app = FastAPI()
    app.include_router(crear_router(lambda: sesion))
    cliente = TestClient(app)
    enviar(cliente, FRASE_DEMO)
    assert enviar(cliente, FRASE_DEMO).json()["repetido"]
    assert len(sesion.svc.novedades) == 1


def test_planta_avisa_nueva_fecha(cliente):
    chat = enviar(cliente, "La planta avisa que el hormigón del piso 2 llega el 4 de abril").json()
    assert chat["estado"] == "propuesta" and chat["lote_id"] == "HO-P2"
    assert "2 abr pasa al 4 abr (2 días de atraso)" in chat["resumen"]


def test_sin_piso_pregunta_en_vez_de_inventar(cliente):
    chat = enviar(cliente, "No llegó el hormigón").json()
    assert chat["estado"] == "falta_dato" and not chat["novedad_registrada"]
    assert "HO-P1" in chat["preguntas"][0] and "HO-P2" in chat["preguntas"][0]
    assert chat["propuesta_id"] is None and chat["alternativas"] == []


def test_sin_piso_usa_la_entrega_en_transito(cliente):
    hoy = cliente.post("/terreno/demo/reiniciar", json={"fecha": "2027-03-06"}).json()["hoy"]
    assert hoy == "2027-03-06"  # HO-P1 se entrega el 8: única entrega de hormigón en tránsito
    chat = enviar(cliente, "No llegó el hormigón").json()
    assert chat["estado"] == "falta_dato" and chat["lote_id"] == "HO-P1"
    assert "8 mar" in chat["preguntas"][0]


def test_remitente_no_autorizado(cliente):
    r = enviar(cliente, FRASE_DEMO, remitente="+56900000000")
    assert r.status_code == 403
    assert not any(l["en_riesgo"] for l in cliente.get("/terreno/demo/lotes").json()["lotes"])
    r = cliente.post("/terreno/aprobar", json=dict(propuesta_id="x", alternativa_id="A1",
                                                   remitente="+56900000000"))
    assert r.status_code == 403


def test_mismo_id_con_otro_texto(cliente):
    enviar(cliente, "No llegó el hormigón")
    assert enviar(cliente, FRASE_DEMO).status_code == 409


def test_propuesta_reemplazada_no_se_aprueba(cliente):
    primera = enviar(cliente, FRASE_DEMO, mid="WA-1").json()
    segunda = enviar(cliente, "El acero del piso 2 viene atrasado 3 días", mid="WA-2").json()
    assert segunda["estado"] == "propuesta"
    toque = dict(propuesta_id=primera["propuesta_id"],
                 alternativa_id=primera["alternativas"][0]["alternativa_id"], remitente="jefe_obra")
    r = cliente.post("/terreno/aprobar", json=toque)
    assert r.status_code == 409 and "recalcular" in r.json()["detail"]


def test_reiniciar_deja_la_sesion_limpia(cliente):
    enviar(cliente, FRASE_DEMO)
    estado = cliente.post("/terreno/demo/reiniciar").json()
    assert estado["hoy"] == "2027-03-01" and not any(l["en_riesgo"] for l in estado["lotes"])
    assert not enviar(cliente, FRASE_DEMO).json()["repetido"]
    assert cliente.post("/terreno/demo/reiniciar", json={"fecha": "2027-01-01"}).status_code == 400


def test_config_desde_entorno(monkeypatch):
    monkeypatch.setenv("CONSTRUCTIQ_TERRENO_REMITENTES", "+56911111111=Ana Pérez; jefe_obra")
    config = ConfigTerreno.desde_entorno()
    assert config.remitentes == {"+56911111111": "Ana Pérez", "jefe_obra": "jefe_obra"}
    assert not config.autorizado("otro")


def test_aprobar_evento_directo_al_motor_y_conciliar():
    """Camino de grúa o clima: la propuesta no sale de Integracion.proponer."""
    sesion: SesionTerreno = nueva_sesion(**RAPIDO)
    motor = sesion.motor
    evento = DisruptionEvent(id="EV-GRUA", type=EventType.RESOURCE_UNAVAILABLE, effective_h=0,
                             magnitude={"resource_id": "grua", "start_h": 24, "end_h": 120},
                             evidence=["prueba"], confidence=0.9, base_version=1)
    propuesta = motor.submit_events([evento], cut_h=0, time_budget_s=10)
    alternativa = next(a for a in propuesta.alternatives if a.approvable)
    r = sesion.aprobar(SolicitudAprobacion(propuesta_id=propuesta.id, alternativa_id=alternativa.id,
                                           remitente="jefe_obra"))
    assert r.version == motor.ws.project.version == 2
    assert sesion.integracion.version == 2  # abastecimiento conciliado con el programa nuevo


@pytest.mark.slow
def test_demo_ho_p6_con_doce_pisos():
    from time import perf_counter
    t0 = perf_counter()
    # Presupuesto medio: con 5 s quedan 5 dias residuales en 3/3 corridas; con este, 0 dias en 3/3
    # (docs/motor/calibracion_constructiva.md, seccion 4).
    sesion = nueva_sesion(pisos=12, time_budget_s=30,
                          motor_cfg=dict(cp_time_s=10, hypothesis_cp_time_s=3, n_orders=8,
                                         max_hypotheses=1, epsilon_steps_h=(48,)))
    ws = sesion.motor.ws
    tramos = ws.approved.by_id()
    pisos = sorted({a.floor for a in ws.project.activities if a.floor is not None})
    assert len(pisos) == 12
    for piso in pisos:
        filas = [tramos[a.id] for a in ws.project.activities if a.floor == piso]
        print("PISO_H", piso, min(t.start_h for t in filas), max(t.end_h for t in filas))
    app = FastAPI()
    app.include_router(crear_router(lambda: sesion))
    cliente = TestClient(app)
    t1 = perf_counter()
    chat = enviar(cliente, "El hormigón del piso 6 viene atrasado 2 días").json()
    print("DEMO_S", round(t1 - t0, 3), round(perf_counter() - t1, 3), chat.get("texto"))
    assert sesion.motor.ws.project.version == 1
    assert chat["estado"] == "propuesta" and chat["lote_id"] == "HO-P6"
    o = chat["alternativas"][0]
    assert o["recomendada"] and o["dias_atraso"] == 0 and not o["advertencias"]
    a = cliente.post("/terreno/aprobar", json=dict(propuesta_id=chat["propuesta_id"],
                                                   alternativa_id=o["alternativa_id"], remitente="jefe_obra"))
    assert a.status_code == 200 and a.json()["version"] == 2
