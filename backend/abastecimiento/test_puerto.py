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
    from .presupuesto import presupuesto
    costos = presupuesto(svc, {})
    assert len(costos["lotes"]) == 6 and not costos["excluidos"]  # AC, HO y HL por piso
    puente = Integracion(motor, svc)
    acero = svc.lote('AC-P2')
    assert set(acero.partidas) <= set(aprobado.by_id())
    assert len(acero.partidas) == 8
    svc.registrar(AtrasoDespacho(lote_id=acero.id, fecha=svc.hoy, dias=10))
    assert puente.proponer({})['estado'] == 'requiere_confirmacion'
    # Sin corte de bodega no se supone stock cero: se pide la evidencia.
    sin_corte = puente.proponer({acero.id: ['SIM-despacho']})
    assert sin_corte['estado'] == 'requiere_confirmacion'
    assert sin_corte['pendientes'][0]['motivo'].startswith('Inventario desconocido')
    svc.inventario.registrar(svc, Corte(version_base=0, fecha=svc.hoy, fisico_kg=0, certificado_kg=0,
                                        reservas_kg={}, evidencia_bodega="SIM-BOD-0"))
    r = puente.proponer({acero.id: ['SIM-despacho']}, time_budget_s=10)
    assert r['estado'] == 'PROPOSED'
    assert r['eventos'] and all(e.magnitude['activity_id'] in acero.partidas for e in r['eventos'])
    # Contrato con el orquestador: el lote viaja en la magnitud y en el id del evento.
    assert all(e.magnitude['supply_lot_id'] == acero.id for e in r['eventos'])
    assert all(e.id.endswith(f"-{acero.id}-{e.magnitude['activity_id']}") for e in r['eventos'])
    assert motor.ws.approved == aprobado
    assert all(a.schedule.verification_status.value == 'PASSED' for a in r['propuesta'].alternatives if a.approvable)


def test_reservas_por_ciclo_y_aprobacion():
    from constructiq.adapters.caso_base_adapter import build_from_caso_base
    from constructiq.planning.replanning import EngineConfig
    from constructiq.storage.service import ReplanningService
    from constructiq.verification.independent_validator import verify_schedule
    from .caso import cargar
    from .integracion import Integracion, desde_programa, _hora
    from .ciclos import asignar_ciclos, proyecto_con_reservas
    from .modelos import AtrasoDespacho
    from threading import Event, Thread

    datos = cargar()
    datos["demo"]["pisos_tipo"] = 2
    proyecto, _, _ = build_from_caso_base(datos)
    motor = ReplanningService(proyecto, EngineConfig(cp_time_s=2, hypothesis_cp_time_s=1,
                                                      max_hypotheses=1))
    aprobado = motor.generate_baseline(time_s=2)
    svc = desde_programa(motor.ws, datos)
    puente = Integracion(motor, svc, datos)
    ciclos = sorted((c for c in svc.lote("AC-P2").partidas),
                    key=lambda p: aprobado.by_id()[p].start_h)
    reservado = ciclos[1]
    kg = svc.ciclos_acero[reservado]["demanda_kg"]
    svc.registrar(AtrasoDespacho(lote_id="AC-P2", fecha=svc.hoy, dias=14))
    svc.inventario.registrar(svc, Corte(version_base=0, fecha=svc.hoy, fisico_kg=kg,
                               certificado_kg=kg, reservas_kg={}, reservas_ciclo_kg={reservado:kg},
                               evidencia_bodega="B", evidencia_calidad="C"))
    asignacion = asignar_ciclos(svc, proyecto, aprobado, 0)
    f = {x["partida"]: x for x in asignacion["ciclos"]}
    assert f[reservado]["cubierto_kg"] == kg and f[ciclos[0]]["cubierto_kg"] == 0
    assert sum(x["cubierto_kg"] for x in f.values()) == kg
    restringido = proyecto_con_reservas(proyecto, asignacion, 0, _hora)
    assert any(v.code == "INVENTORY" for v in verify_schedule(restringido, aprobado).violations)
    # El panel puede tomar el lock durante el cálculo del motor.
    inicio, continuar = Event(), Event()
    original = ReplanningService.submit_events
    def pausado(self, *args, **kwargs):
        inicio.set()
        assert continuar.wait(5)
        return original(self, *args, **kwargs)
    ReplanningService.submit_events = pausado
    resultado = {}
    hilo = Thread(target=lambda: resultado.update(puente.proponer({"AC-P2":["SIM"]}, 10)))
    try:
        hilo.start()
        assert inicio.wait(5)
        assert svc.lock.acquire(timeout=1)
        svc.lock.release()
    finally:
        continuar.set()
        hilo.join(30)
        ReplanningService.submit_events = original
    assert resultado["estado"] == "PROPOSED"
    propuesta = resultado["propuesta"]
    alt = next(a for a in propuesta.alternatives if a.approvable)
    assert verify_schedule(motor._proposal_projects[propuesta.id][alt.id], alt.schedule).passed
    puente.aprobar(propuesta.id, alt.id, "jefe_obra")
    assert motor.ws.project.version == 2
    with svc.lock:
        puente.conciliar()
    assert puente.version == 2 and len(svc.inventario.historial) == 1 and len(svc.novedades) == 1
    svc.registrar(AtrasoDespacho(lote_id="HO-P2", fecha=svc.hoy, dias=20))
    otra = puente.proponer({"AC-P2":["SIM"],"HO-P2":["SIM2"]}, 10)
    assert otra["estado"] in {"PROPOSED", "sin_cambios"}
