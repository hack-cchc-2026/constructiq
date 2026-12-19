from fastapi.testclient import TestClient

from .api import Actor, crear_app
from .logistica import simular

RUTA = "/abastecimiento/acciones"
COSTO = "/abastecimiento/presupuesto"


def test_valores_del_caso_y_cotizacion():
    c = TestClient(crear_app(simular("alertas")))
    base = c.get(COSTO).json()
    assert base["base_uf"] == "18753.6000" and len(base["lotes"]) == 24
    assert base["en_riesgo_uf"] == "2630.0000" and base["variacion_uf"] is None
    oferta = dict(precio_unitario_uf="0.0400", adicional_uf="10", referencia="SIM-1")
    def calcular(lote):
        return c.post(COSTO + "/simular", json={"cotizaciones": {lote: oferta}})
    resultado = calcular("AC-P6").json()
    assert resultado["variacion_uf"] == "102.8000"
    assert resultado["escenario_uf"] == "18856.4000"
    assert calcular("X").status_code == 422
    oferta["referencia"] = " "
    assert calcular("AC-P6").status_code == 422
    assert c.get(COSTO).json() == base


def test_persistencia_permisos_y_versiones(tmp_path):
    archivo = tmp_path / "obra.sqlite3"
    def cliente(actor):
        return TestClient(crear_app(simular("alertas"), archivo=archivo, identidad=lambda: actor))
    jefe = Actor(nombre="Ana", rol="jefe_obra")
    terreno = Actor(nombre="Alexis", rol="terreno")
    c = cliente(jefe)
    t = cliente(terreno)
    assert cliente(None).get(RUTA).status_code == 401
    plan = c.get(RUTA).json()
    datos = {k: plan["sugeridas"][0][k] for k in ("lote", "evento", "accion")}
    datos.update(responsable="Alexis", limite=plan["hoy"])
    assert t.post(RUTA, json=datos).status_code == 403
    assert c.post(RUTA, json=datos).status_code == 201
    assert cliente(jefe).post(RUTA, json=datos).status_code == 409
    def mover(usuario, op, version):
        return usuario.post(RUTA + "/PA-001/movimientos", json=dict(
            version=version, operacion=op, autor="Suplantado", referencia="Acta 1"))
    otro = cliente(Actor(nombre="Luis", rol="terreno"))
    assert mover(otro, "iniciar", 1).status_code == 403
    assert mover(t, "iniciar", 1).status_code == 200
    assert mover(cliente(terreno), "iniciar", 1).status_code == 409
    assert mover(t, "presentar", 2).status_code == 200
    assert mover(t, "validar", 3).status_code == 403
    assert mover(c, "validar", 3).status_code == 200
    a = cliente(jefe).get(RUTA).json()["acciones"][0]
    assert a["estado"] == "cerrada"
    assert a["historial"][0]["asignada_por"] == "Ana"
    assert [h["autor"] for h in a["historial"][1:]] == ["Alexis", "Alexis", "Ana"]


def test_escrituras_simultaneas(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    archivo = tmp_path / "compartida.sqlite3"
    clientes = [TestClient(crear_app(simular("alertas"), archivo=archivo)) for _ in range(2)]
    plan = clientes[0].get(RUTA).json()
    datos = {k: plan["sugeridas"][0][k] for k in ("lote", "evento", "accion")}
    datos.update(responsable="Alexis", limite=plan["hoy"])
    clientes[0].post(RUTA, json=datos).raise_for_status()
    barrera = Barrier(2)

    def iniciar(c):
        barrera.wait(timeout=5)
        return c.post(RUTA + "/PA-001/movimientos",
                      json=dict(version=1, operacion="iniciar", autor="Alexis")).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(iniciar, clientes)) == [200, 409]
    assert len(clientes[0].get(RUTA).json()["acciones"][0]["historial"]) == 2
