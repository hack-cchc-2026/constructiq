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
    assert fila["precio_base_uf"] == "3.46" and costos["supuestos"]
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
