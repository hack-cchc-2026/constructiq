import pytest
from fastapi.testclient import TestClient

from .api import crear_app
from .logistica import simular

URL = "/abastecimiento/inventario"


@pytest.fixture
def cliente():
    with TestClient(crear_app(simular("alertas"))) as cliente:
        yield cliente


def corte(**cambios):
    return dict(dict(version_base=0, fecha="2027-02-13", fisico_kg=38000,
                     certificado_kg=35000, reservas_kg={"AC-P7": 12000},
                     evidencia_bodega="B-1", evidencia_calidad="C-1"), **cambios)


def test_cobertura_conjunta(cliente):
    antes = cliente.get("/abastecimiento/eventos").json()
    r = cliente.put(URL, json=corte()).json()
    assert (r["retenido_kg"], r["reservado_kg"], r["libre_kg"]) == (3000, 12000, 23000)
    seis, siete = r["evaluaciones"]
    assert (seis["lote_id"], seis["deficit_kg"]) == ("AC-P6", 6000)
    assert siete["deficit_kg"] == 17000
    assert sum(e["cobertura_propuesta_kg"] for e in r["evaluaciones"]) == 35000
    assert cliente.get("/logistica").json()["tareas"][0]["cobertura"] == seis
    assert cliente.get("/abastecimiento/eventos").json() == antes


def test_reserva_futura_y_actualizacion(cliente):
    r = cliente.put(URL, json=corte(reservas_kg={"AC-P8": 12000})).json()
    assert [e["deficit_kg"] for e in r["evaluaciones"]] == [6000, 29000]
    assert cliente.put(URL, json=corte()).status_code == 409
    r = cliente.put(URL, json=corte(version_base=1, reservas_kg={})).json()
    assert [e["deficit_kg"] for e in r["evaluaciones"]] == [0, 23000]
    assert len(cliente.get(URL+"/historial").json()) == 2


@pytest.mark.parametrize("cambios", [
    {"certificado_kg": 39000}, {"reservas_kg": {"AC-P7": 30000}},
    {"reservas_kg": {"AC-P7": 20000, "AC-P8": 20000}},
    {"reservas_kg": {"HO-P6": 10}}, {"reservas_kg": {"AC-P99": 10}},
    {"fisico_kg": -1}, {"fecha": "2027-02-12"}, {"reservas_kg": {"AC-P7": -3}},
])
def test_rechazo_atomico(cliente, cambios):
    assert cliente.put(URL, json=corte(**cambios)).status_code in (409, 422)
    assert cliente.get(URL).json()["version"] == 0


def test_sin_datos_o_corte_vencido(cliente):
    assert cliente.get(URL).json()["libre_kg"] is None
    cliente.put(URL, json=corte())
    cliente.post("/abastecimiento/reloj", json={"fecha": "2027-02-14"})
    r = cliente.get(URL).json()
    assert r["faltantes"] and r["evaluaciones"][0]["deficit_kg"] is None


@pytest.mark.parametrize("escenario,deficits", [
    ("deficit", [6000, 17000]), ("cubierto", [0, 0]), ("sin_evidencia", [None, None])
])
def test_demo_independiente(cliente, escenario, deficits):
    r = cliente.get(URL+"/demo", params={"escenario": escenario}).json()
    assert [e["deficit_kg"] for e in r["evaluaciones"]] == deficits
    assert cliente.get(URL).json()["corte"] is None
