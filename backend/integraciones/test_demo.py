"""Ajustes de la demo: reloj de partida, reinicio con esa fecha, portada y rótulos de gerencia."""
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

pytest.importorskip("constructiq.adapters.caso_base_adapter")
from fastapi.testclient import TestClient

from constructiq.domain.models import ActivityStatus
from constructiq.planning.events import freeze_progress
from .api import ENV_DEMO_FECHA, FECHA_DEMO, crear_app_demo, fecha_demo_desde_entorno
from .gerencia import texto_recuperacion
from .test_api import opcion_a_aprobar

RAPIDO = dict(pisos=2, motor_cfg=dict(cp_time_s=2, hypothesis_cp_time_s=1, max_hypotheses=1),
              baseline_s=2, time_budget_s=10)
FRASE_PROPUESTA = "El hormigón del piso 2 viene atrasado 20 días"


def hoy(cliente) -> date:
    return date.fromisoformat(cliente.get("/terreno/demo/lotes").json()["hoy"])


@pytest.fixture(scope="module")
def inicio_caso() -> date:
    """Día con que parte el reloj del caso (sin avanzar)."""
    return hoy(TestClient(crear_app_demo(**RAPIDO, fecha=None)))


# ---------------------------------------------------------------------- reloj de la demo
def test_reloj_por_defecto(monkeypatch):
    monkeypatch.delenv(ENV_DEMO_FECHA, raising=False)
    assert FECHA_DEMO == date(2027, 7, 1)
    assert fecha_demo_desde_entorno() == FECHA_DEMO          # caso de 12 pisos
    assert fecha_demo_desde_entorno(pisos=2) is None          # otras fechas de entrega: reloj del caso
    monkeypatch.setenv(ENV_DEMO_FECHA, "2027-05-03")
    assert fecha_demo_desde_entorno() == fecha_demo_desde_entorno(pisos=2) == date(2027, 5, 3)
    monkeypatch.setenv(ENV_DEMO_FECHA, "inicio")
    assert fecha_demo_desde_entorno() is None
    monkeypatch.setenv(ENV_DEMO_FECHA, "1 de julio")
    with pytest.raises(ValueError, match=ENV_DEMO_FECHA):
        fecha_demo_desde_entorno()


def test_la_app_parte_con_la_fecha_del_entorno(monkeypatch, inicio_caso):
    fecha = inicio_caso + timedelta(days=4)
    monkeypatch.setenv(ENV_DEMO_FECHA, fecha.isoformat())
    assert hoy(TestClient(crear_app_demo(**RAPIDO))) == fecha


def test_reiniciar_mantiene_la_fecha_de_la_demo(inicio_caso):
    fecha = inicio_caso + timedelta(days=5)
    cliente = TestClient(crear_app_demo(**RAPIDO, fecha=fecha))
    assert hoy(cliente) == fecha
    cliente.post("/terreno/mensaje", json=dict(mensaje_id="WA-1", remitente="jefe_obra", texto="No llegó el hormigón"))
    # El botón «Reiniciar» del chat no manda fecha: vuelve a la de la demo, no al inicio del caso.
    estado = cliente.post("/terreno/demo/reiniciar").json()
    assert estado["hoy"] == fecha.isoformat() and not any(l["en_riesgo"] for l in estado["lotes"])
    assert cliente.post("/terreno/demo/reiniciar", json={}).json()["hoy"] == fecha.isoformat()
    # Una fecha pedida avanza el reloj; ``null`` vuelve al inicio del caso.
    otra = fecha + timedelta(days=3)
    assert cliente.post("/terreno/demo/reiniciar", json={"fecha": otra.isoformat()}).json()["hoy"] == otra.isoformat()
    assert cliente.post("/terreno/demo/reiniciar", json={"fecha": None}).json()["hoy"] == inicio_caso.isoformat()


# ---------------------------------------------------------------------- portada
def test_portada():
    cliente = TestClient(crear_app_demo(**RAPIDO, fecha=None))
    r = cliente.get("/")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    for esperado in ('href="/terreno/chat"', 'href="/terreno/gerencia"', "Chat del jefe de obra", "Gerencia",
                     "ConstructIQ", "#050607", "#FF6B1A", "Mona Sans"):
        assert esperado in r.text
    assert "<script" not in r.text  # portada estática: dos enlaces, sin lógica
    assert cliente.get("/terreno/chat").status_code == cliente.get("/terreno/gerencia").status_code == 200


# ---------------------------------------------------------------------- gerencia
def test_reiniciar_limpia_el_piso_reprogramado_y_el_motivo():
    cliente = TestClient(crear_app_demo(**RAPIDO, fecha=None))
    chat = cliente.post("/terreno/mensaje", json=dict(mensaje_id="WA-1", remitente="jefe_obra",
                                                      texto=FRASE_PROPUESTA)).json()
    assert chat["estado"] == "propuesta", chat
    opcion = opcion_a_aprobar(chat)
    r = cliente.post("/terreno/aprobar", json=dict(propuesta_id=chat["propuesta_id"],
                                                   alternativa_id=opcion["alternativa_id"], remitente="jefe_obra"))
    assert r.status_code == 200, r.text
    antes = cliente.get("/terreno/gerencia/resumen").json()
    assert antes["version"] == 2 and antes["visor"]["pisos"][1]["afectado"]
    assert any(a["estado"] == "aprobada" for a in antes["acciones"])

    cliente.post("/terreno/demo/reiniciar")
    r = cliente.get("/terreno/gerencia/resumen").json()
    assert r["version"] == 1 and r["estado"]["titular"] == "Al día"
    # El visor 3D rotula «reprogramado» un piso afectado sin imprevisto abierto ni atraso, y el panel
    # escribe «Piso N: motivó una propuesta del chat» para un piso afectado: tras reiniciar, ninguno.
    assert not any(p["afectado"] or p["imprevisto_abierto"] or p["atraso_dias"] > 0 for p in r["visor"]["pisos"])
    assert not r["desviaciones"] and not any(a["tipo"] == "replanificacion" for a in r["acciones"])
    assert r["visor"]["tipo_avance"] == "programado"


def test_avance_simulado_a_la_fecha():
    cliente = TestClient(crear_app_demo(**RAPIDO, fecha=None))
    sesion = cliente.app.state.sesion()
    # El motor congela el avance al corte de una propuesta: las partidas anteriores quedan terminadas.
    ws = sesion.motor.ws
    ws.project = freeze_progress(ws.project, ws.approved, 24 * 21)
    assert any(a.status == ActivityStatus.COMPLETED for a in ws.project.activities)
    v = cliente.get("/terreno/gerencia/resumen").json()["visor"]
    assert v["tipo_avance"] == "simulado" and v["rotulo"].startswith("Avance simulado al ")
    assert "Avance simulado a la fecha" in cliente.get("/terreno/gerencia").text
    # Sin la simulación de abastecimiento, el estado de las partidas es avance real.
    sesion.svc.auto_avance = False
    assert cliente.get("/terreno/gerencia/resumen").json()["visor"]["tipo_avance"] == "real"


@pytest.mark.parametrize("pasivo, queda, texto", [
    (7, 0, "Recupera los 7 días: el término no se mueve"),
    (1, 0, "Recupera el día: el término no se mueve"),
    (7, 6, "Recupera 1 de 7 días (término +6 días)"),
    (7, 2.5, "Recupera 4,5 de 7 días (término +2,5 días)"),
    (7, 7, "No recupera el atraso: término +7 días"),
    (7, -1, "Recupera los 7 días y adelanta el término 1 día"),
    (0, 0, "El término no se mueve"),
    (0, 2, "Término +2 días frente al programa de entonces"),
])
def test_texto_de_la_reprogramacion_aprobada(pasivo, queda, texto):
    base = 1000
    propuesta = SimpleNamespace(baseline_makespan_h=base, passive_makespan_h=base + 24 * pasivo)
    assert texto_recuperacion(propuesta, SimpleNamespace(makespan_h=base + 24 * queda)) == texto
