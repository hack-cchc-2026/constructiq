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


def test_el_orquestador_consulta_el_despacho_minimo_cuando_el_evento_trae_supply_lot_id(puente):
    """E23: un atraso de acero real (Integracion.proponer → ACTIVITY_DELAY con supply_lot_id) hace que
    el agente logístico invoque solo, una vez por lote, las herramientas de abastecimiento. Solo
    lectura: el resultado queda en la traza y la aprobación sigue siendo del jefe de obra."""
    from backend.abastecimiento.inventario import Corte
    svc = puente.abastecimiento
    svc.inventario.registrar(svc, Corte(version_base=0, fecha=svc.hoy, fisico_kg=0, certificado_kg=0,
                                        reservas_kg={}, evidencia_bodega="B"))
    r = puente.proponer({"AC-P3": ["SIM-despacho"]}, time_budget_s=10)
    p = r["propuesta"]
    llamadas = [t for t in p.trace if t.get("tool") in ("get_supply_context", "get_minimum_dispatch")]
    assert [t["tool"] for t in llamadas].count("get_supply_context") == 1
    despachos = [t for t in llamadas if t["tool"] == "get_minimum_dispatch"]
    assert despachos and all(t["ok"] for t in llamadas)
    assert len({t["args"]["supply_lot_id"] for t in despachos}) == len(despachos)  # una vez por lote
    assert "AC-P3" in {t["args"]["supply_lot_id"] for t in despachos}
    dec = [t for t in p.trace if t.get("type") == "decision" and t.get("action") == "despacho_minimo"]
    assert dec and dec[0]["detail"]["decision"].startswith("solo consulta")
    assert p.status.value in ("PROPOSED", "NO_ACTION_NEEDED")  # el orquestador no aprueba nada
