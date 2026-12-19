from datetime import date

import pytest
from fastapi.testclient import TestClient

from .api import crear_app
from .caso import cargar, servicio_base
from .reglas import severidad


@pytest.fixture
def cliente():
    with TestClient(crear_app()) as c:
        yield c


def test_datos(cliente):
    lotes = cliente.get("/abastecimiento/lotes").json()
    assert len(lotes) == 24
    assert lotes[0]["cantidad"] == "29000 kg"
    assert lotes[1]["cantidad"] == "141.6 m³"
    assert lotes[1]["fecha_necesaria"] == "2027-01-08"
    assert lotes[2]["fecha_necesaria"] == "2027-01-12"
    assert cliente.get("/abastecimiento/caso").json()["cantidades"]["hormigon_losas_m3"]["valor"] == 94.9


def test_parametros():
    caso = cargar()
    caso["demo"]["pisos_tipo"] = 2
    caso["cantidades_por_piso_tipo"]["acero_kg"]["valor"] = 23000
    caso["secuencia_piso_tipo"]["desfase_entre_pisos_dias"]["valor"] = 10
    svc = servicio_base(caso=caso)
    assert len(svc.lotes) == 4
    assert svc.lote("AC-P2").cantidad == "23000 kg"
    assert svc.lote("HO-P2").fecha_necesaria == date(2027, 1, 18)


def test_demo(cliente):
    def foto(modo):
        return cliente.get("/logistica", params={"modo": modo}).json()

    antes = foto("sesion")
    d = foto("alertas")
    assert (d["total"], d["liberados"], d["riesgos"]) == (24, 10, 3)
    assert [(t["lote"], t["atraso"], t["prioridad"]) for t in d["tareas"]] == [
        ("AC-P6", None, "alta"), ("HO-P6", 2, "media"), ("AC-P7", 3, "media")]
    assert d["tareas"][0]["disponible"] is None
    assert d["tareas"][1]["alternativas_por_confirmar"] == ["Planta 2 (simulada)"]
    t = foto("reposicion")["tareas"][0]
    assert (t["responsable"], t["atraso"], t["disponible"]) == ("Bodega de obra", 6, "2027-02-19")
    t = foto("certificado")["tareas"][0]
    assert (t["estado"], t["responsable"], t["llegada"]) == ("retenido", "Control de calidad", "2027-02-16")
    cierre = foto("cierre")
    assert cierre["riesgos"] == 0
    assert [(t["lote"], t["prioridad"]) for t in cierre["tareas"]] == [("HO-P7", "preventiva")]
    fin = [e for e in cierre["eventos"] if e["lote_id"] == "AC-P6"][-1]
    assert (fin["estado_alerta"], fin["dias_atraso"]) == ("resuelta", 6)
    assert foto("sesion") == antes


def test_sesion(cliente):
    def avanzar(fecha):
        return cliente.post("/abastecimiento/reloj", json={"fecha": fecha})
    avanzar("2027-01-12")
    aviso = dict(tipo="atraso_despacho", lote_id="AC-P3", dias=3, fecha="2027-01-12")
    evento, = cliente.post("/abastecimiento/novedades", json=aviso).json()
    assert (evento["dias_atraso"], evento["fecha_disponible_estimada"]) == (3, "2027-01-23")
    avanzar("2027-01-22")
    # Liberado el 22, pero el acero se usa desde el 23: la alerta sigue abierta hasta entonces.
    assert cliente.get("/abastecimiento/eventos", params={"despues_de": evento["id"]}).json() == []
    avanzar("2027-01-23")
    cierre, = cliente.get("/abastecimiento/eventos", params={"despues_de": evento["id"]}).json()
    assert cierre["estado_alerta"] == "resuelta" and cierre["dias_atraso"] == 3
    assert avanzar("2027-01-12").status_code == 400
    assert cliente.post("/abastecimiento/novedades", json=dict(aviso, lote_id="X")).status_code == 404


@pytest.mark.parametrize("dias,nivel", [(1,"baja"), (2,"media"), (4,"media"), (5,"alta"), (None,"alta")])
def test_severidad(dias, nivel):
    assert severidad(dias).value == nivel
