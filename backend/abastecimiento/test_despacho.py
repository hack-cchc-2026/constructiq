"""Despacho mínimo urgente: menor anticipo de acero, en ciclos completos, que no mueve el término."""
from datetime import timedelta

import pytest

pytest.importorskip("constructiq.storage.service")
from . import reglas
from .comparacion import contexto, mensaje
from .inventario import Corte
from .logistica import informe
from .modelos import AtrasoDespacho
from .test_sensibilidad import _puente


@pytest.fixture(scope="module")
def caso():
    puente = _puente(pisos=3)
    svc = puente.abastecimiento
    sin_atraso = puente.sensibilidad.despacho_minimo("AC-P3")
    svc.registrar(AtrasoDespacho(lote_id="AC-P3", fecha=svc.hoy, dias=14))
    return puente, sin_atraso


def test_sin_atraso_no_requiere_anticipo(caso):
    _, d = caso
    assert d["requiere_anticipo"] is False and d["kg_anticipados"] == 0 and not d["impacto_sin_intervencion_h"]


def test_anticipo_minimo_deja_el_termino_y_pasa_el_verificador(caso):
    puente, _ = caso
    s = puente.sensibilidad
    d = s.despacho_minimo("AC-P3")
    assert d["impacto_sin_intervencion_h"] > 0 and d["requiere_anticipo"]
    assert d["impacto_resultante_h"] == 0 and d["verificado"] is True
    k, n = d["ciclos_anticipados"], d["ciclos_totales"]
    assert 1 <= k < n
    # Mínimo: con un ciclo menos el término sí se mueve.
    estado = s._preparar()
    tramos = estado["programa"].by_id()
    orden = sorted((p for p in puente.abastecimiento.lote("AC-P3").partidas if p in puente.abastecimiento.ciclos_acero),
                   key=lambda p: (tramos[p].start_h, p))
    assert [f["partida"] for f in d["filas"]] == orden[:k]
    assert s._impacto(estado, set(orden[k - 1:]), d["disponible"]) > 0
    ciclos = puente.abastecimiento.ciclos_acero
    assert d["kg_anticipados"] == sum(ciclos[p]["demanda_kg"] for p in orden[:k])
    assert d["porcentaje"] == round(100 * d["kg_anticipados"] / d["kg_totales"], 1)


def test_fecha_limite_del_parcial_considera_certificacion_y_dia_de_uso(caso):
    puente, _ = caso
    svc = puente.abastecimiento
    lote = svc.lote("AC-P3")
    prov = svc.proveedores[lote.proveedor_id]
    for f in puente.sensibilidad.despacho_minimo("AC-P3")["filas"]:
        assert f["entrega_limite"] == f["uso"] - timedelta(
            days=prov.dias_certificado + lote.demora_certificado + reglas.DIAS_HASTA_USO_CERTIFICADO)
        assert f["solo_certificado"] == (f["entrega_limite"] < svc.hoy)


def test_bodega_desconocida_no_supone_cero_y_con_corte_descuenta():
    puente = _puente(pisos=3)
    svc = puente.abastecimiento
    svc.registrar(AtrasoDespacho(lote_id="AC-P3", fecha=svc.hoy, dias=14))
    d = puente.sensibilidad.despacho_minimo("AC-P3")
    assert d["deficit_kg"] is None and d["pendientes"]
    primera = d["filas"][0]["partida"]
    kg = svc.ciclos_acero[primera]["demanda_kg"]
    svc.inventario.registrar(svc, Corte(version_base=len(svc.inventario.historial), fecha=svc.hoy,
                                        fisico_kg=kg, certificado_kg=kg, reservas_kg={},
                                        reservas_ciclo_kg={primera: kg}, evidencia_bodega="B",
                                        evidencia_calidad="C"))
    d = puente.sensibilidad.despacho_minimo("AC-P3")
    assert d["pendientes"] == [] and d["filas"][0]["cubierto_bodega_kg"] == kg
    assert d["deficit_kg"] == d["kg_anticipados"] - kg


def test_hormigon_no_aplica(caso):
    puente, _ = caso
    assert puente.sensibilidad.despacho_minimo("HO-P3") is None


def test_ficha_y_borrador():
    puente = _puente(pisos=3)
    svc = puente.abastecimiento
    svc.registrar(AtrasoDespacho(lote_id="AC-P3", fecha=svc.hoy, dias=14))
    svc.inventario.registrar(svc, Corte(version_base=0, fecha=svc.hoy, fisico_kg=0,
                                        certificado_kg=0, reservas_kg={}, evidencia_bodega="B"))
    tarea = next(t for t in informe(svc)["tareas"] if t["lote"] == "AC-P3")
    d = tarea["despacho_minimo"]
    assert d["requiere_anticipo"] and "despacho parcial" in tarea["borrador"]
    ctx = contexto(svc, puente.motor.ws.project, puente.motor.ws.approved)
    lote = next(l for l in ctx["lotes"] if l["lote"] == "AC-P3")
    assert lote["despacho_minimo"]["kg_anticipados"] == d["kg_anticipados"]
    texto = mensaje(dict(definitiva=False, motivos_provisional=[]), [], ctx, [])
    assert f"Despacho mínimo AC-P3: {tarea['borrador']}" in texto
    assert f"despacho parcial de {d['kg_anticipados']} kg" in texto


def test_puerto_separa_calculo_de_datos_pendientes():
    from .modelos import TipoMaterial
    puente = _puente(pisos=3)
    svc = puente.abastecimiento
    puerto = puente.motor.ws.logistics
    svc.registrar(AtrasoDespacho(lote_id="AC-P3", fecha=svc.hoy, dias=14))
    r = puerto.minimum_dispatch("AC-P3")
    d = puente.sensibilidad.despacho_minimo("AC-P3")
    assert r["estado"] == "requiere_anticipo" and r["en_riesgo"]
    assert r["kg_anticipados"] == d["kg_anticipados"] and r["porcentaje_anticipado"] == d["porcentaje"]
    assert r["verificado"] is True and r["impacto_resultante_h"] == 0 and r["supuestos"]
    assert [f["entrega_limite"] for f in r["fechas_limite"]] == [f["entrega_limite"] for f in d["filas"]]
    # Sin corte ni evidencia: el déficit no se inventa y cada dato faltante se nombra.
    assert r["inventario_conocido"] is False and r["deficit_tras_bodega_kg"] is None
    assert {p["dato"] for p in r["pendientes"]} == {"inventario", "evidencia"}
    # Con el corte y la evidencia de la propuesta vigilada quedan solo los datos calculados.
    svc.inventario.registrar(svc, Corte(version_base=len(svc.inventario.historial), fecha=svc.hoy, fisico_kg=0,
                                        certificado_kg=0, reservas_kg={}, evidencia_bodega="SIM-BOD"))
    svc.evidencias_vigentes = lambda: {"AC-P3": ["SIM-despacho"]}
    r = puerto.minimum_dispatch("AC-P3")
    assert r["inventario_conocido"] and r["deficit_tras_bodega_kg"] == r["kg_anticipados"]
    assert r["pendientes"] == [] and r["evidencias"] == ["SIM-despacho"]
    assert puerto.minimum_dispatch("HO-P3")["estado"] == "no_aplica"
    assert svc.lote("HO-P3").material == TipoMaterial.hormigon


def test_gestion_segun_reservas_y_primera_fecha_pendiente():
    puente = _puente(pisos=3)
    svc = puente.abastecimiento
    puerto = puente.motor.ws.logistics
    svc.registrar(AtrasoDespacho(lote_id="AC-P3", fecha=svc.hoy, dias=30))

    def revisar(estado):
        assert puerto.minimum_dispatch("AC-P3")["estado_gestion"] == estado
        tarea = next(t for t in informe(svc)["tareas"] if t["lote"] == "AC-P3")
        assert tarea["borrador"] in mensaje(dict(definitiva=False, motivos_provisional=[]),
                                           [], puerto.supply_context(), [])
        return tarea

    t = revisar("requiere_inventario")
    assert t["responsable"] == "Bodega de obra" and "despacho parcial" not in t["borrador"]
    filas = t["despacho_minimo"]["filas"]
    assert len(filas) > 1
    for n in (1, len(filas)):
        reservas = {f["partida"]: f["demanda_kg"] for f in filas[:n]}
        kg = sum(reservas.values())
        svc.inventario.registrar(svc, Corte(version_base=len(svc.inventario.historial), fecha=svc.hoy,
                                            fisico_kg=kg, certificado_kg=kg, reservas_kg={},
                                            reservas_ciclo_kg=reservas, evidencia_bodega="B", evidencia_calidad="C"))
        if n == 1:
            parcial = revisar("requiere_anticipo")
            assert f"despacho parcial de {sum(f['demanda_kg'] for f in filas[1:])} kg" in parcial["borrador"]
            assert str(filas[1]["entrega_limite"]) in parcial["borrador"]
        else:
            cubierta = revisar("cubierto_bodega")
            assert cubierta["accion"] == "Mantener programa" and "despacho parcial" not in cubierta["borrador"]


def test_impacto_desconocido_no_equivale_a_cero(monkeypatch):
    puente = _puente(pisos=3)
    monkeypatch.setattr(puente.sensibilidad, "_impacto", lambda *args: None)
    r = puente.motor.ws.logistics.minimum_dispatch("AC-P3")
    assert r["estado_gestion"] == "sin_verificar"
    assert r["kg_anticipados"] is None and r["deficit_tras_bodega_kg"] is None
