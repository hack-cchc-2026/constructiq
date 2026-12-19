from fastapi.testclient import TestClient

from .api import crear_app
from .logistica import simular

RUTA = "/abastecimiento/acciones"


def preparar():
    cliente = TestClient(crear_app(simular("alertas")))
    plan = cliente.get(RUTA).json()
    assert plan["indicadores"]["sin_fecha"] == 1
    assert plan["indicadores"]["atraso_max_dias"] == 3  # acero: se usa el día siguiente a liberarse
    datos = {k: plan["sugeridas"][0][k] for k in ("lote", "evento", "accion")}
    datos.update(responsable="Alexis", limite=plan["hoy"])
    assert cliente.post(RUTA, json=datos).status_code == 201
    return cliente, datos


def mover(cliente, version, operacion, **extra):
    return cliente.post(RUTA + "/PA-001/movimientos",
                        json=dict(version=version, operacion=operacion, autor="Ana", **extra))


def test_respaldo_y_devolucion():
    c, datos = preparar()
    assert c.post(RUTA, json=datos).status_code == 409
    assert mover(c, 1, "validar").status_code == 409
    assert mover(c, 1, "iniciar").status_code == 200
    assert mover(c, 1, "presentar", referencia="Doc").status_code == 409
    assert mover(c, 2, "presentar", referencia="  ").status_code == 409
    assert mover(c, 2, "presentar", referencia="Guía 1").status_code == 200
    assert c.get(RUTA).json()["indicadores"]["en_revision"] == 1
    assert mover(c, 3, "devolver").status_code == 409
    assert mover(c, 3, "devolver", nota="Falta firma").status_code == 200
    assert mover(c, 4, "presentar", referencia="Guía firmada").status_code == 200
    assert mover(c, 5, "validar").status_code == 200
    assert mover(c, 6, "iniciar").status_code == 409
    plan = c.get(RUTA).json()
    assert plan["indicadores"]["cumplimiento_pct"] == 100
    assert plan["acciones"][0]["riesgo_activo"]
    assert len(plan["acciones"][0]["historial"]) == 6
    assert c.post(RUTA, json=datos).status_code == 409


def test_cierre_fuera_de_plazo():
    c, _ = preparar()
    assert c.post("/abastecimiento/reloj", json={"fecha": "2027-02-14"}).status_code == 200
    k = c.get(RUTA).json()["indicadores"]
    assert k["vencidas"] == 1 and k["cumplimiento_pct"] is None
    mover(c, 1, "iniciar")
    mover(c, 2, "presentar", referencia="Acta")
    mover(c, 3, "validar")
    k = c.get(RUTA).json()["indicadores"]
    assert k["vencidas"] == 0 and k["cumplimiento_pct"] == 0
