"""Ficha de alternativas: programa, presupuesto y plan de acción sobre propuestas del orquestador."""
from datetime import timedelta
from decimal import Decimal
from math import ceil
from types import SimpleNamespace

import pytest

pytest.importorskip("constructiq.storage.service")
from fastapi.encoders import jsonable_encoder
from constructiq.adapters.caso_base_adapter import build_from_caso_base
from constructiq.planning.replanning import EngineConfig
from constructiq.storage.service import ReplanningService

from .acciones import Asignacion
from . import reglas
from .caso import cargar
from .comparacion import _hora
from .integracion import Integracion, desde_programa
from .inventario import Corte
from .logistica import informe
from .modelos import AtrasoDespacho, CertificadoEmitido, EnsayoRechazado
from .presupuesto import Cotizacion
from .registro import Registro


def _puente():
    datos = cargar()
    datos["demo"]["pisos_tipo"] = 2
    proyecto, _, _ = build_from_caso_base(datos)
    motor = ReplanningService(proyecto, EngineConfig(cp_time_s=2, hypothesis_cp_time_s=1, max_hypotheses=2))
    aprobado = motor.generate_baseline(time_s=2)
    svc = desde_programa(motor.ws, datos)
    return Integracion(motor, svc, datos, registro=Registro()), aprobado


@pytest.fixture(scope="module")
def caso():
    return _caso()


def _caso():
    """AC-P2 atrasado (14 días o más), bodega cubre un solo ciclo (stock parcial) y la gestión está asignada.

    La línea base de CP-SAT cambia entre corridas. El atraso se alarga lo necesario para que al menos
    dos ciclos de AC-P2 partan antes de su nueva disponibilidad: el primero depende del despacho y el
    segundo queda reservado en bodega (sin asignación de bodega, ese ciclo se veta)."""
    puente, aprobado = _puente()
    svc = puente.abastecimiento
    lote = svc.lote("AC-P2")
    proveedor = svc.proveedores[lote.proveedor_id]
    tramos = aprobado.by_id()
    ciclos = sorted(lote.partidas, key=lambda p: tramos[p].start_h)
    disponible_h = _hora(puente.motor.ws.project, reglas.fecha_disponible(lote, proveedor, svc.hoy))
    dias = max(14, ceil((tramos[ciclos[1]].start_h - disponible_h) / 24) + 1)
    svc.registrar(AtrasoDespacho(lote_id="AC-P2", fecha=svc.hoy, dias=dias))
    limite = _hora(puente.motor.ws.project, reglas.fecha_disponible(lote, proveedor, svc.hoy))
    candidatos = [p for p in ciclos if tramos[p].start_h < limite]
    if len(candidatos) < 2:
        pytest.fail(f"Con {dias} días de atraso quedan menos de 2 ciclos de AC-P2 antes de su "
                    f"disponibilidad: {candidatos}")
    reservado = candidatos[1]
    kg = svc.ciclos_acero[reservado]["demanda_kg"]
    svc.inventario.registrar(svc, Corte(version_base=0, fecha=svc.hoy, fisico_kg=kg, certificado_kg=kg,
                                        reservas_kg={}, reservas_ciclo_kg={reservado: kg},
                                        evidencia_bodega="B", evidencia_calidad="C"))
    tarea = next(t for t in informe(svc)["tareas"] if t["lote"] == "AC-P2")
    with puente.registro.abrir(escritura=True) as plan:
        plan.asignar(svc, Asignacion(lote="AC-P2", evento=tarea["evento"], accion=tarea["accion"],
                                     responsable="Encargado", limite=svc.hoy + timedelta(days=2)))
    r = puente.proponer({"AC-P2": ["SIM-despacho"]}, time_budget_s=15)
    assert r["estado"] == "PROPOSED"
    return puente, r, reservado, kg


@pytest.mark.parametrize("fallo", ["inventario_incompleto", "asignacion_invalida"])
def test_veto_directo_sin_cobertura_comprobable(caso, monkeypatch, fallo):
    from . import integracion

    puente, _, reservado, _ = caso
    svc = puente.abastecimiento
    if fallo == "inventario_incompleto":
        monkeypatch.setattr(svc.inventario, "informe", lambda svc: {"faltantes": ["corte"]})

    def sin_asignacion(*args):
        assert fallo == "asignacion_invalida"
        raise ValueError("Reservas incompatibles")

    monkeypatch.setattr(integracion, "asignar_ciclos", sin_asignacion)
    with svc.lock:
        filas = puente._fuera_de_plazo(SimpleNamespace(id="directa"),
                                      SimpleNamespace(schedule=puente.motor.ws.approved))
    assert reservado in {fila["partida"] for fila in filas if fila["lote"] == "AC-P2"}


def test_ficha_por_kpi(caso):
    puente, r, reservado, kg = caso
    f = r["comparacion"]
    assert f == puente.comparar(r["propuesta"].id)
    jsonable_encoder(f)
    # Programa: la opción del orquestador se conserva y es ejecutable.
    rec = next(a for a in f["alternativas"] if a["recomendada"])
    assert rec["id"] == r["propuesta"].recommended_id == f["decision"]["recomendada_orquestador"]
    assert rec["ejecucion"] == "ejecutable"
    # Ninguna alternativa usa material antes de que llegue, en ningún lote (no solo los en riesgo).
    assert all(a["material_fuera_de_plazo"] == [] for a in f["alternativas"])
    assert {v["lote"] for v in r["restricciones_suministro"].values()} >= {"HO-P1", "HO-P2"}
    for a in f["alternativas"]:
        if a["ejecucion"] == "ejecutable":
            assert all(p["material_a_tiempo"] is not False for p in a["programa"]["partidas_abastecimiento"])
        if any(e.startswith("cotizacion") for e in r["propuesta"].alternatives[
                [x.id for x in r["propuesta"].alternatives].index(a["id"])].missing_evidence):
            assert a["ejecucion"] == "condicionada"
            assert a["presupuesto"]["estado"] == "indeterminada" and a["presupuesto"]["prima_clp"] is None
            assert a["gestiones"] and all(g["responsable"] != "Por definir" for g in a["gestiones"])
    # Stock parcial: solo el ciclo reservado queda cubierto por bodega.
    acero = [p for p in rec["programa"]["partidas_abastecimiento"] if p["lote"] == "AC-P2"]
    assert len(acero) == 8
    assert {p["partida"]: p["cubierto_bodega_kg"] for p in acero}[reservado] == kg
    assert sum(p["cubierto_bodega_kg"] or 0 for p in acero) == kg
    assert f["inventario"]["usado_en_calculo"]
    # Presupuesto: sin cotización la variación queda indeterminada, sin mezclar CLP con UF.
    pres = f["presupuesto_materiales"]
    assert pres["variacion_cotizada_uf"] is None and not pres["variacion_completa"]
    assert pres["lotes_sin_cotizacion"] == ["AC-P2"]
    # Plan de acción y entrega vencida traducida al lote del encargado.
    ac2 = next(a for a in f["acciones"] if a["lote"] == "AC-P2")
    assert ac2["plan_accion"]["estado"] == "pendiente" and ac2["evidencias"] == ["SIM-despacho"]
    assert any(a["lote"] == "AC-P1" and a["accion"] == "Confirmar recepción" for a in f["acciones"])
    # Con datos desconocidos la recomendación no es definitiva.
    assert not f["decision"]["definitiva"]
    assert any("AC-P1" in m for m in f["decision"]["motivos_provisional"])
    assert "provisional" in f["mensaje"] and "AC-P2" in f["mensaje"]
    for d in f["diferencias_vs_recomendada"]:
        alt = next(a for a in f["alternativas"] if a["id"] == d["id"])
        assert (d["prima_clp"] is None) == (alt["presupuesto"]["prima_clp"] is None)


def test_cotizacion_recalcula_solo_presupuesto(caso):
    puente, r, _, _ = caso
    oferta = Cotizacion(precio_unitario_uf="0.0400", adicional_uf="10", referencia="SIM-COT-1")
    f = puente.comparar(r["propuesta"].id, {"AC-P2": oferta})
    lote = puente.abastecimiento.lote("AC-P2")
    base = Decimal(str(puente.abastecimiento.precios_unitarios_uf["acero_kg"]))
    esperado = Decimal(lote.cantidad_kg) * (Decimal("0.04") - base) + 10
    assert Decimal(f["presupuesto_materiales"]["variacion_cotizada_uf"]) == esperado.quantize(Decimal("0.0001"))
    assert f["presupuesto_materiales"]["variacion_completa"]
    assert [a["id"] for a in f["alternativas"]] == [a["id"] for a in r["comparacion"]["alternativas"]]
    with pytest.raises(ValueError):
        puente.comparar(r["propuesta"].id, {"HO-P9": oferta})


def test_veto_material_antes_de_su_llegada(caso):
    """Un programa que vacía hormigón antes del despacho queda vetado en la ficha y al aprobar."""
    from .comparacion import ficha
    puente, r, _, _ = caso
    prop = r["propuesta"]
    alt = next(a for a in prop.alternatives if a.id == prop.recommended_id)
    svc = puente.abastecimiento
    guardada = puente.fichas[prop.id]
    ho = svc.lote("HO-P1")
    original = alt.schedule
    tramos = [t.model_copy() for t in original.activities]
    tramo = min((t for t in tramos if t.activity_id in ho.partidas), key=lambda t: t.start_h)
    tramo.start_h -= 24  # el vaciado queda un día antes del despacho de HO-P1
    alt.schedule = original.model_copy(update={"activities": tramos})
    # Se simula un programa calculado así (no una alteración posterior): se vuelve a fijar su huella,
    # para que la aprobación llegue al veto de abastecimiento y no al control de integridad.
    huella = prop.content_hash
    from constructiq.domain.integrity import proposal_hash
    prop.content_hash = proposal_hash(prop)
    try:
        with svc.lock:
            f = ficha(prop, _ctx(puente, guardada), guardada["proyecto"], svc, guardada["asignacion"])
        a = next(x for x in f["alternativas"] if x["id"] == alt.id)
        assert a["ejecucion"] == "vetada" and a["material_fuera_de_plazo"][0]["lote"] == "HO-P1"
        assert not f["decision"]["definitiva"] and "ADVERTENCIA" in f["mensaje"]
        with pytest.raises(ValueError, match="Veto de abastecimiento"):
            puente.aprobar(prop.id, alt.id, "jefe_obra")
        from constructiq.domain.exceptions import StaleProposalError
        version = puente.motor.ws.project.version
        with pytest.raises(StaleProposalError, match="Veto de abastecimiento"):
            puente.motor.approve(prop.id, alt.id, "jefe_obra")
        assert puente.motor.ws.project.version == version
        assert puente.motor.ws.project.version == 1
    finally:
        alt.schedule = original
        prop.content_hash = huella


def _ctx(puente, guardada):
    from .comparacion import contexto
    return contexto(puente.abastecimiento, guardada["proyecto"], guardada["programa"],
                    guardada["evidencias"], None, guardada["asignacion"], puente._acciones())


def test_contexto_del_puerto(caso):
    puente, _, _, _ = caso
    ctx = puente.motor.ws.logi().supply_context()
    assert [l["lote"] for l in ctx["lotes"]] == ["AC-P2"]
    assert ctx["lotes"][0]["disponible_certificado"] > ctx["lotes"][0]["fecha_necesaria"]
    jsonable_encoder(ctx)


def test_sin_fecha_y_sin_evidencia():
    puente, _ = _puente()
    svc = puente.abastecimiento
    svc.registrar(EnsayoRechazado(lote_id="AC-P2", fecha=svc.hoy))
    svc.registrar(AtrasoDespacho(lote_id="HO-P2", fecha=svc.hoy, dias=30))
    r = puente.proponer({"AC-P2": ["SIM-ensayo"]})
    assert r["estado"] == "requiere_confirmacion" and "propuesta" not in r
    lotes = {l["lote"]: l for l in r["contexto"]["lotes"]}
    assert lotes["AC-P2"]["disponible_certificado"] is None and lotes["AC-P2"]["atraso_dias"] is None
    assert lotes["AC-P2"]["severidad"] == "alta" and lotes["AC-P2"]["gestion"]["accion"] == "Solicitar reposición"
    assert lotes["HO-P2"]["evidencias"] == [] and lotes["HO-P2"]["gestion"]["accion"] == "Coordinar despacho"
    motivos = {p["lote_id"]: p["motivo"] for p in r["pendientes"]}
    assert motivos["HO-P2"] == "Falta respaldo del imprevisto"
    assert motivos["AC-P2"].startswith("Disponibilidad desconocida")
    assert r["contexto"]["inventario"]["usado_en_calculo"] is False


def test_propuestas_sucesivas_tras_aprobar(caso):
    puente, r, _, _ = caso
    prop = r["propuesta"]
    alt = next(a for a in prop.alternatives if a.approvable)
    puente.aprobar(prop.id, alt.id, "jefe_obra")
    vieja = puente.comparar(prop.id)
    assert vieja["estado_propuesta"] == "APPROVED" and not vieja["decision"]["definitiva"]
    with pytest.raises(ValueError):
        puente.comparar(prop.id, {})
    svc = puente.abastecimiento
    svc.registrar(AtrasoDespacho(lote_id="HO-P2", fecha=svc.hoy, dias=20))
    otra = puente.proponer({"AC-P2": ["SIM"], "HO-P2": ["SIM-planta"]}, time_budget_s=10)
    # El hormigón de HO-P2 llega después del inicio aprobado: la segunda replanificación es obligatoria.
    assert otra["estado"] == "PROPOSED"
    f = otra["comparacion"]
    assert f["programa_version"] == 2
    assert "HO-P2" in {l["lote"] for l in f["lotes"]}
    assert all(a["material_fuera_de_plazo"] == [] for a in f["alternativas"])
    ho = [p for p in next(a for a in f["alternativas"] if a["recomendada"])["programa"]["partidas_abastecimiento"]
          if p["lote"] == "HO-P2"]
    assert ho and all(p["material_a_tiempo"] for p in ho)
    nueva = next(a for a in otra["propuesta"].alternatives if a.id == otra["propuesta"].recommended_id)
    puente.aprobar(otra["propuesta"].id, nueva.id, "jefe_obra")
    assert puente.motor.ws.project.version == 3


def test_veto_directo_respeta_ciclos_cubiertos_por_bodega():
    """Una propuesta enviada directo al motor (grúa, clima) no tiene ficha: el veto calcula la
    asignación de bodega con el corte vigente y no veta el ciclo que sale del stock."""
    from .comparacion import material_fuera_de_plazo
    puente, _, reservado, _ = _caso()  # escenario propio: otras pruebas aprueban sobre `caso`
    svc, ws = puente.abastecimiento, puente.motor.ws
    directa = SimpleNamespace(id="directa-sin-ficha")
    vigente = SimpleNamespace(schedule=ws.approved)
    with svc.lock:
        sin_asignacion = material_fuera_de_plazo(svc, ws.project, ws.approved)
        filas = puente._fuera_de_plazo(directa, vigente)
    ac = {f["partida"] for f in filas if f["lote"] == "AC-P2"}
    assert reservado in {f["partida"] for f in sin_asignacion}
    assert ac and reservado not in ac

    # Con certificado anticipado, aún debe vetarse el acero que depende del despacho.
    with svc.lock:
        svc.registrar(CertificadoEmitido(lote_id="AC-P2", fecha=svc.hoy))
        filas = puente._fuera_de_plazo(directa, vigente)
        pendientes = {f["partida"] for f in filas if f["lote"] == "AC-P2"}
        assert pendientes and reservado not in pendientes
        from constructiq.domain.exceptions import StaleProposalError
        with pytest.raises(StaleProposalError, match="Veto de abastecimiento"):
            puente._validar_suministro(directa, vigente)


def test_falta_evidencia_y_fuera_del_tope_del_jefe_informa_ambos_motivos():
    """Una hipótesis sin cotización que además excede el tope del jefe de obra: la ficha debe decir
    las dos cosas (antes solo decía «Falta …» y la prueba de sensibilidad fallaba según el tope)."""
    from types import SimpleNamespace
    from .comparacion import _ejecucion
    fuera = "Fuera de las restricciones del jefe de obra: termino 1688 h > 1640 h"
    alt = SimpleNamespace(schedule=SimpleNamespace(verification_status=SimpleNamespace(value="PASSED")),
                          missing_evidence=["cotizacion_subcontrato"], approvable=False, risks=[fuera])
    assert _ejecucion(alt) == ("condicionada", ["Falta cotizacion_subcontrato", fuera])
    alt.risks = []
    assert _ejecucion(alt) == ("condicionada", ["Falta cotizacion_subcontrato"])
