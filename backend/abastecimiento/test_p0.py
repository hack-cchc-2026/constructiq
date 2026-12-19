"""P0: inventario desconocido pide evidencia y el hormigón de losas tiene lotes propios."""
from datetime import timedelta

import pytest

pytest.importorskip("constructiq.storage.service")
from .inventario import Corte
from .modelos import AtrasoDespacho
from .presupuesto import presupuesto
from .test_sensibilidad import _puente


def _corte(svc, **valores):
    datos = dict(version_base=len(svc.inventario.historial), fecha=svc.hoy, fisico_kg=0,
                 certificado_kg=0, reservas_kg={}, evidencia_bodega="SIM-BOD")
    svc.inventario.registrar(svc, Corte(**{**datos, **valores}))


def test_inventario_desconocido_pide_evidencia():
    puente = _puente(pisos=2)
    svc = puente.abastecimiento
    svc.registrar(AtrasoDespacho(lote_id="AC-P2", fecha=svc.hoy, dias=14))
    r = puente.proponer({"AC-P2": ["SIM-despacho"]})
    assert r["estado"] == "requiere_confirmacion" and "propuesta" not in r
    motivo = r["pendientes"][0]["motivo"]
    assert motivo.startswith("Inventario desconocido") and "0 kg si no hay stock" in motivo
    assert r["contexto"]["inventario"]["faltantes"]
    # Un corte de ayer tampoco sirve, y ya no responde con error.
    _corte(svc)
    svc.avanzar_hasta(svc.hoy + timedelta(days=1))
    r = puente.proponer({"AC-P2": ["SIM-despacho"]})
    assert r["estado"] == "requiere_confirmacion"
    assert "Corte de inventario y reservas del día" in r["pendientes"][0]["motivo"]
    # Bodega declara 0 kg con su referencia: ahora sí se calcula, sin exigir calidad.
    _corte(svc)
    r = puente.proponer({"AC-P2": ["SIM-despacho"]}, time_budget_s=10)
    assert r["estado"] == "PROPOSED" and r["comparacion"]["inventario"]["usado_en_calculo"]


def test_hormigon_de_losas():
    puente = _puente(pisos=2)
    svc = puente.abastecimiento
    programa = puente.motor.ws.approved.by_id()
    actividades = {a.id: a for a in puente.motor.ws.project.activities}
    for piso in (1, 2):
        lote = svc.lote(f"HL-P{piso}")
        assert lote.material.value == "hormigon" and not lote.requiere_certificado
        assert len(lote.partidas) == 3 and all(p.endswith("hormigon_losa") for p in lote.partidas)
        assert lote.hormigon_losas_m3 == pytest.approx(sum(actividades[p].quantity for p in lote.partidas))
        assert lote.hormigon_losas_m3 == pytest.approx(94.9 + 23.5, abs=0.1)
        primero = min(programa[p].start_h for p in lote.partidas)
        assert lote.fecha_necesaria == (puente.motor.ws.project.start + timedelta(hours=primero)).date()
    costos = presupuesto(svc, {})
    fila = next(f for f in costos["lotes"] if f["lote"] == "HL-P2")
    assert 3.46 < float(fila["precio_base_uf"]) < 3.50 and costos["supuestos"]
    assert float(fila["componentes"]["hormigon_vigas_m3"]) == 23.5
    assert float(fila["base_uf"]) == pytest.approx((lote.hormigon_losas_m3 - 23.5) * 3.46 + 23.5 * 3.50)
    # El hormigón no exige corte de bodega: el atraso de losa se replanifica con su respaldo.
    svc.registrar(AtrasoDespacho(lote_id="HL-P2", fecha=svc.hoy, dias=10))
    tarea = next(t for t in puente.motor.ws.logi().supply_context()["lotes"] if t["lote"] == "HL-P2")
    assert tarea["gestion"]["accion"] == "Coordinar despacho" and tarea["sensibilidad"]["escalones"]
    r = puente.proponer({"HL-P2": ["SIM-planta"]}, time_budget_s=10)
    assert r["estado"] == "PROPOSED"
    assert {e.magnitude["activity_id"] for e in r["eventos"]} <= set(svc.lote("HL-P2").partidas)
    f = r["comparacion"]
    assert "HL-P2" in {l["lote"] for l in f["lotes"]}
    assert all(a["material_fuera_de_plazo"] == [] for a in f["alternativas"])
    rec = next(a for a in f["alternativas"] if a["recomendada"])
    losa = [p for p in rec["programa"]["partidas_abastecimiento"] if p["lote"] == "HL-P2"]
    assert len(losa) == 3 and all(p["material_a_tiempo"] for p in losa)


def test_corte_reanuda_solicitud_sin_propuesta():
    puente = _puente(pisos=2, reevaluar=True, sincrono=True)
    svc = puente.abastecimiento
    svc.registrar(AtrasoDespacho(lote_id="AC-P2", fecha=svc.hoy, dias=14))
    assert puente.proponer({})["estado"] == "requiere_confirmacion"
    assert puente.vigilada is None
    evidencias = {"AC-P2": ["SIM-despacho"]}
    r = puente.proponer(evidencias, time_budget_s=10)
    evidencias.clear()
    assert r["estado"] == "requiere_confirmacion"
    assert puente.vigilada["esperados"]["AC-P2"] == "inventario"
    _corte(svc, evidencia_bodega=None)
    assert puente.reevaluacion is None
    _corte(svc)
    assert puente.reevaluacion["estado"] == "PROPOSED"
    assert puente.reevaluacion["resultado"]["propuesta_nueva"]
    assert puente.reevaluacion["resultado"]["cambio_recomendacion"] is False
    assert puente.motor.ws.project.version == 1
    anterior = puente.reevaluacion
    _corte(svc)
    assert puente.reevaluacion is anterior


@pytest.mark.parametrize("pausa", ["antes", "durante"])
def test_reevaluacion_antigua_no_reemplaza_solicitud_reciente(monkeypatch, pausa):
    """Fuerza los dos órdenes de ejecución sin depender de la velocidad del optimizador."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from constructiq.storage.service import ReplanningService

    puente = _puente(pisos=2, reevaluar=True)
    svc = puente.abastecimiento
    svc.registrar(AtrasoDespacho(lote_id="AC-P2", fecha=svc.hoy, dias=14))
    assert puente.proponer({"AC-P2": ["SIM-1"]}, time_budget_s=10)["estado"] == "requiere_confirmacion"
    detenida, continuar, termino, esperando = (Event() for _ in range(4))
    reevaluar = puente._reevaluar
    calcular = ReplanningService.submit_events
    candado = puente.calculo

    def detener():
        detenida.set()
        assert continuar.wait(90)

    def reevaluacion(*args):
        try:
            if pausa == "antes":
                detener()
            reevaluar(*args)
        finally:
            termino.set()

    def calculo(motor, *args, **kwargs):
        if pausa == "durante" and not detenida.is_set():
            detener()
        return calcular(motor, *args, **kwargs)

    class CandadoObservado:
        def __enter__(self):
            if detenida.is_set():
                esperando.set()
            return candado.__enter__()

        def __exit__(self, *args):
            return candado.__exit__(*args)

    monkeypatch.setattr(puente, "_reevaluar", reevaluacion)
    monkeypatch.setattr(puente, "calculo", CandadoObservado())
    monkeypatch.setattr(ReplanningService, "submit_events", calculo)
    _corte(svc)
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            assert detenida.wait(90)
            nueva = pool.submit(puente.proponer, {"AC-P2": ["SIM-2"]}, time_budget_s=10)
            if pausa == "antes":
                nueva.result(timeout=90)
            else:
                assert esperando.wait(90)
        finally:
            continuar.set()
        propuesta = nueva.result(timeout=90)["propuesta"]
        assert termino.wait(90)
    assert propuesta.status.value == "PROPOSED"
    assert set(puente.motor.proposals) == set(puente.fichas) == {propuesta.id}
    assert puente.vigilada["evidencias"] == {"AC-P2": ["SIM-2"]}
    assert puente.reevaluacion["estado"] == "SUPERSEDED"
    assert puente.reevaluacion["resultado"] is None
    assert puente.motor.ws.project.version == 1


def test_acero_liberado_hoy_se_usa_desde_manana():
    """P1-1: AC-P1 llega y se certifica el día en que se necesita. Queda liberado, pero se usa
    desde mañana: sigue en riesgo, el motor recibe la restricción y el veto lo revisa."""
    from .comparacion import _hora, material_fuera_de_plazo
    from .integracion import restricciones_suministro
    from .modelos import CertificadoEmitido, EstadoLote, Llegada
    from . import reglas
    puente = _puente(pisos=2)
    svc, ws = puente.abastecimiento, puente.motor.ws
    lote = svc.lote("AC-P1")
    proveedor = svc.proveedores[lote.proveedor_id]
    assert lote.fecha_necesaria == svc.hoy
    svc.registrar(Llegada(lote_id="AC-P1", fecha=svc.hoy))
    svc.registrar(CertificadoEmitido(lote_id="AC-P1", fecha=svc.hoy))
    assert reglas.estado(lote, svc.hoy) == EstadoLote.liberado
    assert not reglas.utilizable(lote, proveedor, svc.hoy) and reglas.en_riesgo(lote, proveedor, svc.hoy)
    manana = _hora(ws.project, svc.hoy + timedelta(days=1))
    with svc.lock:
        limites = restricciones_suministro(svc, ws.project, ws.approved, 0)
        fuera = material_fuera_de_plazo(svc, ws.project, ws.approved)
    assert any(v["lote"] == "AC-P1" and v["not_before_h"] == manana for v in limites.values())
    assert any(f["lote"] == "AC-P1" for f in fuera)
    # Al día siguiente ya se puede usar y deja de condicionar.
    svc.avanzar_hasta(svc.hoy + timedelta(days=1))
    assert reglas.utilizable(lote, proveedor, svc.hoy) and not reglas.en_riesgo(lote, proveedor, svc.hoy)


def test_certificado_vencido_sin_emitir_no_habilita_hoy():
    """Revisión PR #15 con la regla del #20: acero recibido hace cinco días con el certificado
    vencido y sin emitir. La fecha de uso es desconocida (veto) hasta registrar el certificado;
    emitido hoy, se usa mañana y la partida de hoy sigue vetada."""
    from .comparacion import material_fuera_de_plazo
    from .logistica import informe
    from .modelos import CertificadoEmitido, EstadoLote
    from . import reglas
    puente = _puente(pisos=2)
    svc, ws = puente.abastecimiento, puente.motor.ws
    lote = svc.lote("AC-P1")
    proveedor = svc.proveedores[lote.proveedor_id]
    lote.fecha_llegada, lote.fecha_certificado = svc.hoy - timedelta(days=5), None
    assert reglas.fecha_certificado_estimada(lote, proveedor) < svc.hoy
    assert reglas.estado(lote, svc.hoy) == EstadoLote.retenido
    manana = svc.hoy + timedelta(days=1)
    assert reglas.fecha_disponible(lote, proveedor, svc.hoy) is None
    assert reglas.fecha_disponible_confirmada(lote) is None
    with svc.lock:
        assert any(f["lote"] == "AC-P1" for f in material_fuera_de_plazo(svc, ws.project, ws.approved))
    svc.registrar(CertificadoEmitido(lote_id="AC-P1", fecha=svc.hoy))
    assert reglas.fecha_disponible(lote, proveedor, svc.hoy) == manana
    assert reglas.fecha_disponible_confirmada(lote) == manana
    with svc.lock:
        assert any(f["lote"] == "AC-P1" for f in material_fuera_de_plazo(svc, ws.project, ws.approved))
    # Liberado pero aún no utilizable: sigue en la lista de gestiones del día.
    tarea = next(t for t in informe(svc)["tareas"] if t["lote"] == "AC-P1")
    assert ws.logistics.minimum_dispatch(lote.id)["estado_gestion"] == "programar_uso"
    assert tarea["accion"] == "Programar uso" and str(manana) in tarea["dato_pendiente"]
    svc.avanzar_hasta(manana)
    assert all(t["lote"] != "AC-P1" for t in informe(svc)["tareas"])
