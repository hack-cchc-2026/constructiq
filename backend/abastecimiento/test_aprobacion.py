"""P1-3: la aprobación registra la identidad autenticada del jefe de obra."""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from .api import Actor
from .panel import montar_aprobacion

RUTA = "/abastecimiento/aprobar"


class Puente:
    def __init__(self):
        self.llamadas = []

    def aprobar(self, propuesta_id, alternativa_id, responsable):
        if propuesta_id == "vencida":
            raise ValueError("La propuesta venció: actualizar datos y volver a calcular")
        self.llamadas.append((propuesta_id, alternativa_id, responsable))
        return {"aprobada": alternativa_id}


def _cliente(puente, actor=None, con_identidad=True):
    identidad = (lambda: actor) if con_identidad else None
    return TestClient(montar_aprobacion(FastAPI(), puente, identidad))


def test_modo_demo_pide_responsable():
    puente = Puente()
    c = _cliente(puente, con_identidad=False)
    assert c.post(RUTA, json=dict(propuesta_id="P1", alternativa_id="A")).status_code == 422
    assert c.post(RUTA, json=dict(propuesta_id="P1", alternativa_id="A", responsable="  ")).status_code == 422
    assert c.post(RUTA, json=dict(propuesta_id="P1", alternativa_id="A", responsable="Ana")).status_code == 200
    assert puente.llamadas == [("P1", "A", "Ana")]


def test_identidad_exige_jefe_de_obra_y_sustituye_responsable():
    puente = Puente()
    cuerpo = dict(propuesta_id="P1", alternativa_id="A", responsable="Suplantado")
    assert _cliente(puente, None).post(RUTA, json=cuerpo).status_code == 401
    terreno = Actor(nombre="Alexis", rol="terreno")
    assert _cliente(puente, terreno).post(RUTA, json=cuerpo).status_code == 403
    assert puente.llamadas == []
    jefe = Actor(nombre="Ana", rol="jefe_obra")
    sin_nombre = dict(propuesta_id="P1", alternativa_id="A")
    assert _cliente(puente, jefe).post(RUTA, json=cuerpo).status_code == 200
    assert _cliente(puente, jefe).post(RUTA, json=sin_nombre).status_code == 200
    assert puente.llamadas == [("P1", "A", "Ana"), ("P1", "A", "Ana")]


def test_rechazo_del_puente_es_409():
    jefe = Actor(nombre="Ana", rol="jefe_obra")
    r = _cliente(Puente(), jefe).post(RUTA, json=dict(propuesta_id="vencida", alternativa_id="A"))
    assert r.status_code == 409 and "venció" in r.json()["detail"]
