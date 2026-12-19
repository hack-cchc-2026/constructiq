"""Holgura de suministro, orden por impacto en el término y reevaluación automática."""
from datetime import timedelta

import pytest

pytest.importorskip("constructiq.storage.service")
from constructiq.adapters.caso_base_adapter import build_from_caso_base
from constructiq.domain.models import ApprovalStatus
from constructiq.planning.replanning import EngineConfig
from constructiq.storage.service import ReplanningService

from .caso import cargar
from .integracion import Integracion, desde_programa
from .inventario import Corte
from .logistica import informe, simular
from .modelos import AtrasoDespacho, CertificadoEmitido, EnsayoRechazado, Llegada


def _puente(pisos=3, **opciones):
    datos = cargar()
    datos["demo"]["pisos_tipo"] = pisos
    proyecto, _, _ = build_from_caso_base(datos)
    motor = ReplanningService(proyecto, EngineConfig(cp_time_s=2, hypothesis_cp_time_s=1, max_hypotheses=1))
    motor.generate_baseline(time_s=2)
    svc = desde_programa(motor.ws, datos)
    return Integracion(motor, svc, datos, **opciones)


@pytest.fixture(scope="module")
def puente():
    return _puente()


def test_holgura_coincide_con_curva_diaria(puente):
    s = puente.sensibilidad
    for lote_id in ("AC-P2", "HO-P3"):
        r = s.lote(lote_id)
        estado = s._preparar()
        lote = puente.abastecimiento.lote(lote_id)
        diaria = [s._impacto(estado, set(lote.partidas), lote.fecha_necesaria + timedelta(days=d))
                  for d in range(0, 20)]
        # El pasivo es heurístico: la curva diaria puede bajar un poco de un día a otro. La holgura
        # usa el máximo acumulado (cota prudente), que sí es no decreciente.
        curva = [max(diaria[:d + 1]) for d in range(len(diaria))]
        assert all(a <= b for a, b in zip(curva, curva[1:]))
        assert r["holgura_dias"] == max(d for d, x in enumerate(curva) if x == 0)
        assert r["fecha_limite_sin_impacto"] == lote.fecha_necesaria + timedelta(days=r["holgura_dias"])
        primero = r["escalones"][0]
        assert primero["desde"] == r["fecha_limite_sin_impacto"] + timedelta(days=1) and primero["impacto_h"] > 0


def _lotes_por_holgura(puente):
    """Un lote de acero sin holgura y otro con 3 días o más, leídos de la sesión.

    La línea base sale de CP-SAT con tiempo límite y cambia con el CPU cargado, así que la prueba
    no supone qué pisos son críticos (antes eran AC-P3 y AC-P12)."""
    critico = holgado = None
    acero = sorted((l for l in puente.abastecimiento.lotes.values() if l.id.startswith("AC-")),
                   key=lambda l: int(l.id.split("P")[-1]))
    for lote in acero[1:]:
        holgura = puente.sensibilidad.lote(lote.id)["holgura_dias"]
        if critico is None and holgura == 0:
            critico = lote.id
        elif holgado is None and holgura is not None and holgura >= 3:
            holgado = lote.id
        if critico and holgado:
            return critico, holgado
    pytest.fail(f"La línea base no tiene un lote crítico y otro holgado: {critico}, {holgado}")


def test_orden_por_impacto_y_no_por_severidad():
    """Caso de 12 pisos: un día del lote crítico mueve la obra; tres días del holgado no."""
    puente = _puente(pisos=12)
    svc = puente.abastecimiento
    critico, holgado = _lotes_por_holgura(puente)
    svc.registrar(AtrasoDespacho(lote_id=critico, fecha=svc.hoy, dias=1))   # 1 día de atraso: baja
    svc.registrar(AtrasoDespacho(lote_id=holgado, fecha=svc.hoy, dias=3))   # 3 días de atraso: media
    tareas = [t for t in informe(svc)["tareas"] if t["prioridad"] != "preventiva"]
    filas = {t["lote"]: t for t in tareas}
    assert (filas[critico]["prioridad"], filas[critico]["atraso"]) == ("baja", 1)
    assert (filas[holgado]["prioridad"], filas[holgado]["atraso"]) == ("media", 3)
    assert filas[critico]["impacto_termino_h"] > 0 == filas[holgado]["impacto_termino_h"]
    assert filas[holgado]["sensibilidad"]["holgura_dias"] >= 3
    assert [t["lote"] for t in tareas] == [critico, holgado]
    assert "a más tardar" in filas[critico]["borrador"]
    # La ficha y el contexto siguen el mismo orden.
    ctx = puente.motor.ws.logi().supply_context()
    assert [l["lote"] for l in ctx["lotes"]] == [critico, holgado]
    assert ctx["lotes"][1]["sensibilidad"]["fecha_limite_sin_impacto"] > ctx["lotes"][1]["disponible_certificado"]


def test_lote_sin_fecha_muestra_escalones_y_va_primero():
    puente = _puente()
    svc = puente.abastecimiento
    svc.registrar(AtrasoDespacho(lote_id="AC-P1", fecha=svc.hoy, dias=10))
    svc.registrar(EnsayoRechazado(lote_id="AC-P2", fecha=svc.hoy))
    tareas = [t for t in informe(svc)["tareas"] if t["prioridad"] != "preventiva"]
    assert tareas[0]["lote"] == "AC-P2"
    s = tareas[0]["sensibilidad"]
    assert s["impacto_actual_h"] is None and s["escalones"] and s["fecha_limite_sin_impacto"]


def test_modo_independiente_conserva_orden():
    svc = simular("alertas")
    tareas = informe(svc)["tareas"]
    assert not hasattr(svc, "sensibilidad") and all("sensibilidad" not in t for t in tareas)
    orden = {"alta": 0, "media": 1, "baja": 2, "preventiva": 3}
    assert tareas == sorted(tareas, key=lambda t: (orden[t["prioridad"]], t["necesaria"], t["lote"]))


def test_reevaluacion_al_llegar_el_dato_pendiente():
    puente = _puente(pisos=2, reevaluar=True, sincrono=True)
    svc = puente.abastecimiento
    svc.registrar(AtrasoDespacho(lote_id="AC-P2", fecha=svc.hoy, dias=14))
    programa = puente.motor.ws.approved.by_id()
    reservado = sorted(svc.lote("AC-P2").partidas, key=lambda x: programa[x].start_h)[1]
    kg = svc.ciclos_acero[reservado]["demanda_kg"]
    svc.inventario.registrar(svc, Corte(version_base=0, fecha=svc.hoy, fisico_kg=kg, certificado_kg=kg,
                                        reservas_kg={}, reservas_ciclo_kg={reservado: kg},
                                        evidencia_bodega="B", evidencia_calidad="C"))
    r = puente.proponer({"AC-P2": ["SIM-despacho"]}, time_budget_s=10)
    assert r["estado"] == "PROPOSED"
    # La reevaluación usa el mismo presupuesto de tiempo que la propuesta vigilada.
    assert puente.vigilada["time_budget_s"] == 10
    # Con el corte de bodega, AC-P1 tenía entrega comprometida vencida sin llegada: la recomendación era provisional.
    assert puente.vigilada["esperados"]["AC-P1"] == "llegada"
    assert not r["comparacion"]["decision"]["definitiva"]
    # Llega AC-P1, pero queda retenido hasta su certificado: sigue en riesgo y falta respaldo.
    svc.registrar(Llegada(lote_id="AC-P1", fecha=svc.hoy))
    info = puente.reevaluacion
    assert info["estado"] == "requiere_confirmacion" and "llegada de AC-P1" in info["dato_recibido"]
    assert any(x["lote_id"] == "AC-P1" for x in info["resultado"]["pendientes"])
    assert "AC-P1" in puente.vigilada["esperados"]
    # Se emite el certificado: el lote queda liberado y la propuesta se recalcula sola.
    svc.registrar(CertificadoEmitido(lote_id="AC-P1", fecha=svc.hoy))
    info = puente.reevaluacion
    assert info["estado"] == "PROPOSED" and "certificado emitido de AC-P1" in info["dato_recibido"]
    nueva = info["resultado"]["propuesta_nueva"]
    assert r["propuesta"].status == ApprovalStatus.SUPERSEDED
    f = puente.comparar(nueva)
    assert f["reevaluacion"]["propuesta_anterior"] == r["propuesta"].id
    assert f["mensaje"].startswith("Recalculado porque llegó: certificado emitido de AC-P1")
    assert not any("AC-P1" in m for m in f["decision"]["motivos_provisional"])
    assert "cambio_recomendacion" in info["resultado"]
    # Una novedad de un lote no vigilado no dispara otro cálculo.
    anterior = puente.reevaluacion
    svc.registrar(AtrasoDespacho(lote_id="HO-P1", fecha=svc.hoy, dias=1))
    assert puente.reevaluacion is anterior


def test_restricciones_del_jefe_de_obra_llegan_al_motor_y_a_la_reevaluacion():
    """«Ajustar» del chat: el tope va al orquestador, explica en la ficha qué alternativas no lo cumplen
    y se conserva cuando una novedad recalcula la propuesta."""
    from constructiq.agents.feedback import FeedbackConstraints
    puente = _puente(pisos=2, reevaluar=True, sincrono=True)
    svc = puente.abastecimiento
    svc.registrar(AtrasoDespacho(lote_id="AC-P2", fecha=svc.hoy, dias=14))
    svc.inventario.registrar(svc, Corte(version_base=0, fecha=svc.hoy, fisico_kg=0, certificado_kg=0,
                                        reservas_kg={}, evidencia_bodega="B"))
    libre = puente.proponer({"AC-P2": ["SIM-despacho"]}, time_budget_s=10)
    assert "restricciones_jefe" not in libre
    terminos = sorted({a.makespan_h for a in libre["propuesta"].alternatives})
    # Tope en el menor término; si todas empatan, uno menos para que alguna quede fuera.
    tope = terminos[0] if len(terminos) > 1 else terminos[0] - 1
    terminos = [tope]
    fc = FeedbackConstraints(max_makespan_h=tope, source_text="no podemos terminar más tarde")
    r = puente.proponer({"AC-P2": ["SIM-despacho"]}, time_budget_s=10, constraints=fc)
    assert r["restricciones_jefe"] == fc.describe() and r["no_interpretado"] == []

    def fuera(resultado, exigir=True):
        ids = {a.id for a in resultado["propuesta"].alternatives if a.makespan_h > terminos[0]}
        assert (ids or not exigir) and all(not a.approvable for a in resultado["propuesta"].alternatives if a.id in ids)
        return ids

    ids = fuera(r)
    for a in r["comparacion"]["alternativas"]:
        if a["id"] in ids:
            assert a["ejecucion"] == "condicionada"
            assert any(m.startswith("Fuera de las restricciones del jefe de obra") for m in a["motivos"])
    assert puente.vigilada["constraints"] == fc
    # La llegada deja un pendiente (certificado): la solicitud queda vigilada con el mismo tope.
    assert puente.vigilada["esperados"]["AC-P1"] == "llegada"
    svc.registrar(Llegada(lote_id="AC-P1", fecha=svc.hoy))
    assert puente.reevaluacion["estado"] == "requiere_confirmacion"
    assert puente.vigilada["constraints"] == fc
    # El certificado recalcula solo, con el tope del jefe de obra.
    svc.registrar(CertificadoEmitido(lote_id="AC-P1", fecha=svc.hoy))
    info = puente.reevaluacion
    assert info["estado"] == "PROPOSED"
    # El motor puede encontrar otros términos (CP-SAT): se exige solo que respete el tope.
    fuera(dict(propuesta=puente.motor.proposals[info["resultado"]["propuesta_nueva"]]), exigir=False)
    assert puente.vigilada["constraints"] == fc
