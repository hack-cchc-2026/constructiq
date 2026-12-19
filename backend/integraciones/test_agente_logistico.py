"""Herramientas de solo lectura del agente logístico sobre el puerto de abastecimiento (PR #21)."""
import pytest

pytest.importorskip("constructiq.storage.service")
from constructiq.agents.tools import build_registry  # noqa: E402

from backend.abastecimiento.modelos import AtrasoDespacho  # noqa: E402
from backend.abastecimiento.test_sensibilidad import _puente  # noqa: E402


@pytest.fixture()
def puente():
    p = _puente(pisos=3)
    p.abastecimiento.registrar(AtrasoDespacho(lote_id="AC-P3", fecha=p.abastecimiento.hoy, dias=14))
    return p


def test_minimum_dispatch_delega_en_el_puerto_y_no_inventa_deficit(puente):
    ws = puente.motor.ws
    reg = build_registry(ws)
    r = reg.call("get_minimum_dispatch", {"supply_lot_id": "AC-P3"})
    directo = ws.logistics.minimum_dispatch("AC-P3")
    assert r == directo
    assert r["inventario_conocido"] is False and r["deficit_tras_bodega_kg"] is None  # desconocido, no 0
    assert "Solo consulta" in r["decision"]


def test_una_consulta_por_lote_y_revision(puente):
    ws = puente.motor.ws
    reg = build_registry(ws)
    llamadas = []
    original = ws.logistics.minimum_dispatch
    ws.logistics.minimum_dispatch = lambda lot: llamadas.append(lot) or original(lot)
    reg.call("get_minimum_dispatch", {"supply_lot_id": "AC-P3"})
    reg.call("get_minimum_dispatch", {"supply_lot_id": "AC-P3"})
    assert llamadas == ["AC-P3"]
    # una novedad cambia la revisión de abastecimiento: se vuelve a consultar
    puente.abastecimiento.registrar(AtrasoDespacho(lote_id="AC-P3", fecha=puente.abastecimiento.hoy, dias=21))
    reg.call("get_minimum_dispatch", {"supply_lot_id": "AC-P3"})
    assert llamadas == ["AC-P3", "AC-P3"]


def test_lote_inexistente_lo_rechaza_el_modulo(puente):
    reg = build_registry(puente.motor.ws)
    with pytest.raises(Exception):
        reg.call("get_minimum_dispatch", {"supply_lot_id": "NO-EXISTE"})
    assert reg.calls[-1].ok is False


def test_supply_context_y_puerto_sin_contrato():
    from constructiq.agents.tools import Workspace
    from constructiq.examples.synthetic_building import BuildingParams, build_project
    ws = Workspace(project=build_project(BuildingParams(floors=1, wall_sectors=2, slab_sectors=1)))
    reg = build_registry(ws)
    r = reg.call("get_supply_context")  # adaptador simulado: no implementa el contrato opcional
    assert r == {"disponible": False, "motivo": "el puerto logistico no implementa supply_context"}


def test_supply_context_del_puerto(puente):
    reg = build_registry(puente.motor.ws)
    r = reg.call("get_supply_context")
    assert isinstance(r, dict) and r
