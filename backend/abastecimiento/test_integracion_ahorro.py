"""La misma estimación vigente en el chat, la ficha y Gerencia V2."""
import re

import pytest

pytest.importorskip("constructiq.storage.service")
from fastapi.testclient import TestClient

from backend.integraciones import api
from .ahorro import EscenarioAhorro

OPCIONES = dict(pisos=2, motor_cfg=dict(cp_time_s=30, hypothesis_cp_time_s=1,
                                       max_hypotheses=1, cp_deterministic_time=1.0),
                baseline_s=30, time_budget_s=10)


def enviar(cliente):
    r = cliente.post("/terreno/mensaje", json=dict(mensaje_id="GG-1", remitente="jefe_obra",
                     texto="El hormigón del piso 2 viene atrasado 20 días"))
    r.raise_for_status()
    return r.json()


def accion(cliente, pid):
    resumen = cliente.get("/terreno/gerencia/resumen")
    resumen.raise_for_status()
    return next(a for a in resumen.json()["acciones"] if a["referencia"] == pid)


@pytest.fixture(scope="module")
def caso():
    sesion = api.nueva_sesion(**OPCIONES)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(api, "nueva_sesion", lambda **kw: sesion)
        cliente = TestClient(api.crear_app_demo(**OPCIONES))
    chat = enviar(cliente)
    assert chat["estado"] == "propuesta" and chat["estimacion_gg"]
    return cliente, sesion, chat


def test_chat_ficha_gerencia_y_plan_comparten_sesion(caso):
    cliente, sesion, chat = caso
    pid = chat["propuesta_id"]
    ficha = cliente.get(f"/abastecimiento/propuestas/{pid}/comparacion").json()
    assert ficha["vigente"]
    gg = chat["estimacion_gg"]
    gerencia = accion(cliente, pid)
    assert gerencia["estimacion_gg"] == gg
    assert "CLP históricos" in gg["resumen"]
    # El panel muestra «Nombre (HO-P2)» y el chat solo el nombre (nombres.presentar / presentar_chat).
    detalle = re.sub(r" \((?:HO|HL|AC)-P\d+\)", "", gerencia["detalle"])
    assert "CLP históricos" not in gerencia["detalle"] and detalle == chat["resumen"]
    assert "r.estimacion_gg.resumen" in cliente.get("/terreno/chat").text
    assert "a.estimacion_gg.resumen" in cliente.get("/terreno/gerencia").text
    rec = next(a for a in ficha["alternativas"] if a["recomendada"])
    assert gg["alternativa_id"] == rec["id"]
    assert all(gg[k] == v for k, v in rec["presupuesto"]["estimacion_gg"].items())
    assert sesion.motor.ws.project.version == 1
    assert cliente.get("/terreno/plan.xml", params=dict(remitente="jefe_obra", version=1)).is_success


@pytest.mark.parametrize("cambio", ["veto", "recomendacion"])
def test_no_publicar_monto_de_opcion_descartada(caso, monkeypatch, cambio):
    cliente, sesion, chat = caso
    pid = chat["propuesta_id"]
    aid = chat["estimacion_gg"]["alternativa_id"]
    if cambio == "veto":
        monkeypatch.setattr(sesion.integracion, "veto_logistico", lambda p: {"alternativas": {aid: [{}]}})
    else:
        # El jefe cambia la opción visible. No reutilizar el importe de la recomendación anterior.
        for o in sesion.mensajes["GG-1"][1].alternativas:
            monkeypatch.setattr(o, "recomendada", o.alternativa_id != aid)
    assert enviar(cliente)["estimacion_gg"] is None
    assert accion(cliente, pid)["estimacion_gg"] is None


@pytest.mark.parametrize("horas,concepto", [(0, "Ahorro bruto estimado de 0,00 UF"), (-24, "Sobrecosto")])
def test_sin_ahorro_y_sobrecosto(caso, monkeypatch, horas, concepto):
    cliente, sesion, chat = caso
    pid = chat["propuesta_id"]
    ficha = sesion.integracion.fichas[pid]["ficha"]
    rec = next(a for a in ficha["alternativas"] if a["recomendada"])
    estimacion = EscenarioAhorro().estimar(100, 120, 120 - horas)
    monkeypatch.setitem(rec["presupuesto"], "estimacion_gg", estimacion)
    r = enviar(cliente)
    assert concepto in r["estimacion_gg"]["resumen"]
    assert r["estimacion_gg"] == accion(cliente, pid)["estimacion_gg"]


def test_corte_nuevo_invalida_monto_incluso_al_repetir_y_reiniciar():
    sesion = api.nueva_sesion(**OPCIONES)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(api, "nueva_sesion", lambda **kw: sesion)
        cliente = TestClient(api.crear_app_demo(**OPCIONES))
    chat = enviar(cliente)
    pid = chat["propuesta_id"]
    assert chat["estimacion_gg"]
    ruta = f"/abastecimiento/propuestas/{pid}/comparacion"
    api._corte_demo(sesion.svc)
    f = cliente.get(ruta).json()
    assert f["estado_propuesta"] == "PROPOSED" and not f["vigente"]
    assert "no vigente" in f["mensaje"]
    assert all("estimacion_gg" not in a["presupuesto"] for a in f["alternativas"])
    original = sesion.integracion.fichas[pid]["ficha"]
    assert any(a["presupuesto"].get("estimacion_gg") for a in original["alternativas"])
    repetida = enviar(cliente)
    assert repetida["repetido"] and repetida["estimacion_gg"] is None
    assert "UF" not in repetida["resumen"] and "UF" not in repetida["texto"]
    gerencia = accion(cliente, pid)
    assert gerencia["estimacion_gg"] is None and "CLP históricos" not in gerencia["detalle"]
    assert cliente.post("/terreno/demo/reiniciar").is_success
    assert cliente.get(ruta).status_code == 404
    assert all(a["referencia"] != pid for a in cliente.get("/terreno/gerencia/resumen").json()["acciones"])
