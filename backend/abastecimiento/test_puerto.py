import pytest

pytest.importorskip("constructiq.agents.logistics_port")
from constructiq.agents.tools import Workspace, build_registry
from constructiq.examples.synthetic_building import BuildingParams, build_project
from .puerto import conectar
from .inventario import Corte
from .logistica import simular


def test_puerto_vivo():
    proyecto = build_project(BuildingParams(floors=2, floors_per_steel_lot=1))
    svc = simular("alertas")
    proyecto = proyecto.model_copy(update={"start": proyecto.start.replace(
        year=svc.hoy.year, month=svc.hoy.month, day=svc.hoy.day)})
    ws = Workspace(project=proyecto)
    original = ws.logi().material_stock("acero", 0)
    conectar(ws, svc)
    registro = build_registry(ws)

    def stock(h=0):
        return registro.call("get_material_stock", {"material_id": "acero", "at_h": h},
                             agent="logistico", agent_permissions={"read"})

    assert stock().estado_bodega == "solicitar_evidencia"
    for i, kg in enumerate([35000, 58000]):
        svc.inventario.registrar(svc, Corte(version_base=i, fecha=svc.hoy,
            fisico_kg=kg, certificado_kg=kg, reservas_kg={"AC-P7": 12000},
            evidencia_bodega="B", evidencia_calidad="C"))
        salida = stock()
        assert salida.released_qty == original.released_qty
        assert salida.cobertura_bodega["evaluaciones"][0]["deficit_kg"] == [6000, 0][i]
        assert salida.model_dump(mode="json")["cobertura_bodega"]["version"] == i+1
    assert stock(24).estado_bodega == "fecha_no_coincide"
    lote = proyecto.lots[0]
    assert ws.logi().quality_certificates(lote.id).lot_id == lote.id
    assert ws.logi().supplier_status(lote.supplier_id).supplier_id == lote.supplier_id
    assert ws.logi().purchase_orders("acero") == [l for l in original.lots if l.purchase_order_id]


def test_replanificacion_consulta_bodega():
    from constructiq.domain.models import DisruptionEvent, EventType
    from constructiq.planning.replanning import EngineConfig
    from constructiq.storage.service import ReplanningService

    svc = simular("alertas")
    p = build_project(BuildingParams(floors=2, floors_per_steel_lot=1))
    inicio = p.start.replace(year=2027, month=2, day=13)
    servicio = ReplanningService(p.model_copy(update={"start": inicio}),
        EngineConfig(cp_time_s=2, hypothesis_cp_time_s=1, n_orders=4,
                     epsilon_steps_h=(48,), max_hypotheses=1))
    servicio.generate_baseline(time_s=2)
    conectar(servicio.ws, svc)
    evento = DisruptionEvent(id="EV-TEST", type=EventType.SUPPLY_DELAY, effective_h=0,
        magnitude={"lot_id": p.lots[-1].id, "delay_h": 120}, evidence=["SIM"], confidence=0.9)
    propuesta = servicio.submit_events([evento], cut_h=0)
    consulta = next(t for t in propuesta.trace if t.get("tool") == "get_material_stock")
    assert consulta["ok"] and consulta["summary"]["estado_bodega"] == "solicitar_evidencia"


def test_caso_base_conectado():
    from constructiq.adapters.caso_base_adapter import build_from_caso_base
    from constructiq.planning.replanning import EngineConfig
    from constructiq.storage.service import ReplanningService
    from .caso import cargar
    from .integracion import Integracion, desde_programa
    from .modelos import AtrasoDespacho

    datos = cargar()
    datos['demo']['pisos_tipo'] = 2
    proyecto, _, _ = build_from_caso_base(datos)
    motor = ReplanningService(proyecto, EngineConfig(cp_time_s=2, hypothesis_cp_time_s=1,
                                                      max_hypotheses=1))
    aprobado = motor.generate_baseline(time_s=2)
    svc = desde_programa(motor.ws, datos)
    puente = Integracion(motor, svc)
    acero = svc.lote('AC-P2')
    assert set(acero.partidas) <= set(aprobado.by_id())
    assert len(acero.partidas) == 8
    svc.registrar(AtrasoDespacho(lote_id=acero.id, fecha=svc.hoy, dias=10))
    assert puente.proponer({})['estado'] == 'requiere_confirmacion'
    r = puente.proponer({acero.id: ['SIM-despacho']}, time_budget_s=10)
    assert r['estado'] == 'PROPOSED'
    assert r['eventos'] and all(e.magnitude['activity_id'] in acero.partidas for e in r['eventos'])
    assert motor.ws.approved == aprobado
    assert all(a.schedule.verification_status.value == 'PASSED' for a in r['propuesta'].alternatives if a.approvable)
