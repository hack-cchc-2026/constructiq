"""P0: el chat, abastecimiento y el motor deciden el veto logístico con la misma regla.

Caso reportado por Alexis: falla de grúa con los 29.001 kg de AC-P2 reservados en bodega. El chat
vetaba partidas de acero que salen del stock y el motor aprobaba la misma alternativa.

Invariantes que se comprueban (mismo estado s, misma alternativa a):
  V_chat(a, s) = V_motor(a, s) = V_abastecimiento(a, s)
  sin veto => cada partida parte cuando su material está disponible: el stock de bodega cubre por
  completo los ciclos de acero que parten antes del despacho, sin usar dos veces la misma reserva
  ni el saldo libre, y el resto de los lotes parte después de su disponibilidad.

Datos ficticios: caso base de 2 pisos y referencias SIM-*. Programa base con CP-SAT en tiempo
determinista (igual que test_api.RAPIDO), así las fechas no dependen de la carga del CPU.
"""
from __future__ import annotations

import threading
from datetime import timedelta
from functools import lru_cache
from types import SimpleNamespace

import pytest

pytest.importorskip("constructiq.adapters.caso_base_adapter")
from hypothesis import HealthCheck, given, settings, strategies as st

from backend.abastecimiento import reglas
from backend.abastecimiento.comparacion import _hora
from backend.abastecimiento.inventario import Corte, demanda
from backend.abastecimiento.modelos import AtrasoDespacho, EstadoLote, TipoMaterial
from constructiq.domain.exceptions import StaleProposalError
from constructiq.domain.integrity import schedule_hash
from constructiq.domain.models import ActivityStatus, ApprovalStatus, DisruptionEvent, EventType
from constructiq.verification.independent_validator import verify_schedule

from .api import nueva_sesion
from .canal import Conflicto, SesionTerreno, SolicitudAprobacion, opciones

RAPIDO = dict(pisos=2, motor_cfg=dict(cp_time_s=30, hypothesis_cp_time_s=1, max_hypotheses=1,
                                      cp_deterministic_time=1.0),
              baseline_s=30, time_budget_s=10)
AC = "AC-P2"
ATRASO_DIAS = 30  # deja varios ciclos de AC-P2 antes de su nueva disponibilidad


# ------------------------------------------------------------------ escenarios
def _sesion(dias: int = ATRASO_DIAS) -> SesionTerreno:
    s = nueva_sesion(**RAPIDO)  # trae un corte de 0 kg (versión 0)
    s.svc.registrar(AtrasoDespacho(lote_id=AC, fecha=s.svc.hoy, dias=dias))
    return s


def _corte(svc, fisico_kg: int, reservas_kg=None, reservas_ciclo_kg=None, calidad="SIM-CAL-1",
           bodega="SIM-BOD-1") -> None:
    svc.inventario.registrar(svc, Corte(
        version_base=len(svc.inventario.historial), fecha=svc.hoy, fisico_kg=fisico_kg,
        certificado_kg=fisico_kg, reservas_kg=reservas_kg or {}, reservas_ciclo_kg=reservas_ciclo_kg or {},
        evidencia_bodega=bodega, evidencia_calidad=calidad if fisico_kg else None))


def _evento(s, tipo: str):
    v = s.motor.ws.project.version
    if tipo == "grua":
        return DisruptionEvent(id=f"SIM-GRUA-{v}", type=EventType.RESOURCE_UNAVAILABLE, effective_h=0,
                               magnitude={"resource_id": "grua", "start_h": 26, "end_h": 50},
                               evidence=["SIM-grua"], confidence=0.9, base_version=v)
    return DisruptionEvent(id=f"SIM-LLUVIA-{v}", type=EventType.WEATHER, effective_h=0,
                           magnitude={"resource_ids": ["hor", "grua"], "start_h": 26, "end_h": 50},
                           evidence=["SIM-clima"], confidence=0.9, base_version=v)


def _directa(s, tipo: str = "grua"):
    p = s.motor.submit_events([_evento(s, tipo)], cut_h=0, time_budget_s=10)
    assert p.status == ApprovalStatus.PROPOSED, p.summary
    return p


def _ciclos(s, lote=AC) -> list[str]:
    """Ciclos de acero del lote en el orden del programa aprobado (el de la asignación de bodega)."""
    tramos = s.motor.ws.approved.by_id()
    return sorted((p for p, c in s.svc.ciclos_acero.items() if c["lote_id"] == lote),
                  key=lambda p: (tramos[p].start_h, p))


def _limite(s, lote=AC) -> int | None:
    lt = s.svc.lote(lote)
    disponible = reglas.fecha_disponible(lt, s.svc.proveedores[lt.proveedor_id], s.svc.hoy)
    return None if disponible is None else _hora(s.motor.ws.project, disponible)


def _tempranos(s, alt, lote=AC) -> list[str]:
    tramos, limite = alt.schedule.by_id(), _limite(s, lote)
    return [p for p in _ciclos(s, lote) if limite is None or tramos[p].start_h < limite]


# ------------------------------------------------------------------ vistas del veto
def _claves(filas) -> list[tuple[str, str]]:
    return sorted((f["partida"], f["lote"]) for f in filas)


def _veto_motor(s, propuesta, alt) -> list[tuple[str, str]]:
    """Lo que decide el guardián que el motor ejecuta dentro de ReplanningService.approve."""
    with s.svc.lock:
        filas = s.integracion._fuera_de_plazo(propuesta, alt)
        try:
            s.integracion._validar_suministro(propuesta, alt)
            rechaza = False
        except StaleProposalError:
            rechaza = True
    assert rechaza == bool(filas)
    return _claves(filas)


def _veto_chat(s, propuesta) -> dict[str, list[tuple[str, str]]]:
    return {aid: _claves(f) for aid, f in s._vetos(propuesta).items()}


def _misma_decision(s, propuesta) -> dict[str, list[tuple[str, str]]]:
    chat = _veto_chat(s, propuesta)
    for a in propuesta.alternatives:
        assert chat.get(a.id, []) == _veto_motor(s, propuesta, a), a.id
    return chat


def _balance(s, alt) -> None:
    """Sin veto, cada partida parte con su material disponible y nada se cuenta dos veces.

    Acero: lo que parte antes del despacho sale de bodega. Cada lote usa primero sus reservas y
    después el saldo libre común; la suma de lo tomado del saldo libre no supera ese saldo. Sin
    corte vigente no se supone stock. Hormigón: la partida parte después de su disponibilidad.
    """
    svc, proyecto = s.svc, s.motor.ws.project
    informe = svc.inventario.informe(svc)
    corte = informe["corte"]
    tramos = alt.schedule.by_id()
    libre_usado = 0
    for lote in svc.lotes.values():
        if reglas.estado(lote, svc.hoy) == EstadoLote.liberado:
            continue
        limite = _limite(s, lote.id)
        antes = [p for p in lote.partidas if p in tramos and not tramos[p].fixed
                 and (limite is None or tramos[p].start_h < limite)]
        if lote.material != TipoMaterial.acero:
            assert not antes, (lote.id, antes)
            continue
        consumo = sum(svc.ciclos_acero[p]["demanda_kg"] for p in antes)
        if informe["faltantes"]:
            assert consumo == 0, (lote.id, antes, informe["faltantes"])
            continue
        propias = corte.reservas_kg.get(lote.id, 0) + sum(
            kg for p, kg in corte.reservas_ciclo_kg.items() if svc.ciclos_acero[p]["lote_id"] == lote.id)
        libre_usado += max(0, consumo - propias)
    assert informe["faltantes"] or libre_usado <= informe["libre_kg"]


def _justificado(s, propuesta, chat) -> None:
    """Cada veto cita una partida que parte antes de la disponibilidad de su lote (o sin fecha)."""
    for aid, filas in s._vetos(propuesta).items():
        for f in filas:
            assert f["disponible"] is None or f["inicio_h"] < _limite(s, f["lote"]), (aid, f)
            assert f["motivo"] and f["partida"] in f["motivo"] and f["lote"] in f["motivo"]


def _sin_veto(chat, aid) -> bool:
    return not chat.get(aid)


# ------------------------------------------------------------------ 1. caso reportado
@pytest.mark.parametrize("tipo", ["grua", "clima"])  # 11 y 10: propuestas directas por grúa y por clima
def test_reserva_completa_de_29001_kg_no_se_veta_en_chat_ni_en_motor(tipo):
    s = _sesion()
    assert demanda(s.svc.lote(AC)) == 29001
    _corte(s.svc, 29001, reservas_kg={AC: 29001})
    p = _directa(s, tipo)
    alt = next(a for a in p.alternatives if a.approvable)
    assert len(_tempranos(s, alt)) >= 2, "el escenario debe dejar ciclos de acero antes del despacho"
    chat = _misma_decision(s, p)
    assert AC not in {lote for filas in chat.values() for _, lote in filas}
    _justificado(s, p, chat)
    for a in p.alternatives:
        if _sin_veto(chat, a.id):
            _balance(s, a)
    del_motor = {a.id: v for a in p.alternatives if (v := _veto_motor(s, p, a))}
    ofrecidas = {o.alternativa_id for o in opciones(p, s._vetos(p))}
    assert ofrecidas == {o.alternativa_id for o in opciones(p, del_motor)}
    elegida = next(a for a in p.alternatives if a.approvable and _sin_veto(chat, a.id))
    r = s.aprobar(SolicitudAprobacion(propuesta_id=p.id, alternativa_id=elegida.id, remitente="jefe_obra"))
    assert r.version == s.motor.ws.project.version == 2
    _programa_integro(s, p.id)


def _programa_integro(s, propuesta_id) -> None:
    """Tras aprobar: programa verificado, congelamiento respetado y huella trazada."""
    ws = s.motor.ws
    propuesta = s.motor.proposals[propuesta_id]
    # Verificador independiente: precedencias, capacidad de cuadrillas y grúa (con sus
    # indisponibilidades por falla o clima), calendario, inventario y partidas congeladas.
    reporte = verify_schedule(ws.project, ws.approved, reference=propuesta.original_schedule)
    assert reporte.passed, reporte.codes()
    assert {"precedences", "resources_sweep", "materials_balance", "modes_durations_calendar"} <= set(reporte.checks)
    ultimo = next(h for h in reversed(s.motor.history) if h["action"] == "approve")
    assert ultimo["proposal"] == propuesta_id and ultimo["schedule_hash"] == schedule_hash(ws.approved)
    assert s.motor.proposals[propuesta_id].status == ApprovalStatus.APPROVED


# ------------------------------------------------------------------ 2-9. inventario y despacho
@pytest.fixture(scope="module")
def directa():
    """Una propuesta de grúa sin ficha; cada prueba registra su propio corte y solo evalúa el veto."""
    s = _sesion()
    _corte(s.svc, 0)
    p = _directa(s)
    alt = next(a for a in p.alternatives if a.approvable)
    tempranos = _tempranos(s, alt)
    assert len(tempranos) >= 2
    return s, p, alt, tempranos


def _exacta(s, tempranos) -> int:
    """Reserva de piso que cubre justo los ciclos que parten antes del despacho (orden del aprobado)."""
    orden = _ciclos(s)
    ultimo = max(orden.index(p) for p in tempranos)
    return sum(s.svc.ciclos_acero[p]["demanda_kg"] for p in orden[:ultimo + 1])


@pytest.mark.parametrize("caso", ["exacta", "falta_1_kg", "cero", "parcial_un_ciclo"])
def test_reservas_de_bodega(directa, caso):
    s, p, alt, tempranos = directa
    exacta = _exacta(s, tempranos)
    kg = {"exacta": exacta, "falta_1_kg": exacta - 1, "cero": 0,
          "parcial_un_ciclo": s.svc.ciclos_acero[_ciclos(s)[0]]["demanda_kg"]}[caso]
    _corte(s.svc, kg, reservas_kg={AC: kg} if kg else {})
    chat = _misma_decision(s, p)
    vetados = {partida for partida, lote in chat.get(alt.id, []) if lote == AC}
    if caso == "exacta":
        assert not vetados
        _balance(s, alt)
    elif caso == "falta_1_kg":
        # Una unidad menos deja al último ciclo cubierto con 1 kg pendiente de despacho.
        orden = _ciclos(s)
        assert vetados == {max(tempranos, key=orden.index)}
    elif caso == "cero":
        assert vetados == set(tempranos)
    else:
        assert vetados == set(tempranos) - {_ciclos(s)[0]}
    _justificado(s, p, chat)


@pytest.mark.parametrize("caso", ["incompleto", "desactualizado", "asignacion_invalida"])
def test_inventario_no_verificable_veta_con_criterio_prudente(directa, caso):
    """Sin corte verificable no se supone stock: se veta todo el acero que depende del despacho."""
    s, p, alt, tempranos = directa
    if caso == "desactualizado":  # sesión propia: avanzar el reloj alteraría las demás pruebas
        s = _sesion()
        _corte(s.svc, 29001, reservas_kg={AC: 29001})
        p = _directa(s)
        alt = next(a for a in p.alternatives if a.approvable)
        s.svc.avanzar_hasta(s.svc.hoy + timedelta(days=1))  # el corte queda de ayer
        assert s.svc.inventario.informe(s.svc)["faltantes"]
        tempranos = _tempranos(s, alt)
    svc = s.svc
    if caso == "incompleto":
        _corte(svc, 29001, reservas_kg={AC: 29001}, calidad=None)
    elif caso == "asignacion_invalida":
        # Reserva para un ciclo que ya empezó en terreno: la asignación no es válida.
        ciclo = _ciclos(s, "AC-P1")[0]
        actividad = next(a for a in s.motor.ws.project.activities if a.id == ciclo)
        _corte(svc, 29001 + 3159, reservas_kg={AC: 29001},
               reservas_ciclo_kg={ciclo: svc.ciclos_acero[ciclo]["demanda_kg"]})
        actividad.status = ActivityStatus.IN_PROGRESS
    try:
        resultado = s.integracion.veto_logistico(p)
        assert resultado["criterio"].startswith("prudente")
        chat = _misma_decision(s, p)
        vetados = {partida for partida, lote in chat.get(alt.id, []) if lote == AC}
        assert vetados == set(tempranos)
        _justificado(s, p, chat)
    finally:
        if caso == "asignacion_invalida":
            actividad.status = ActivityStatus.PLANNED


@pytest.mark.parametrize("cobertura", ["parcial", "completa"])
def test_despacho_retrasado_con_cobertura_de_bodega(directa, cobertura):
    """8 y 9: la parte cubierta por bodega no espera el despacho retrasado; la otra sí."""
    s, p, alt, tempranos = directa
    exacta = _exacta(s, tempranos)
    kg = exacta if cobertura == "completa" else exacta // 2
    _corte(s.svc, kg + 1000, reservas_kg={AC: kg})  # 1.000 kg libres: también se pueden usar
    chat = _misma_decision(s, p)
    vetados = {partida for partida, lote in chat.get(alt.id, []) if lote == AC}
    if cobertura == "completa":
        assert not vetados
        _balance(s, alt)
    else:
        assert vetados and vetados < set(tempranos)
    _justificado(s, p, chat)


# ------------------------------------------------------------------ propiedad: chat = motor
@lru_cache(maxsize=1)
def _base_propiedad():
    s = _sesion()
    _corte(s.svc, 0)
    p = _directa(s)
    alt = next(a for a in p.alternatives if a.approvable)
    return s, p, alt


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(reserva=st.integers(0, 29001), libre=st.integers(0, 8000), corrimientos=st.lists(
    st.integers(-400, 400), min_size=8, max_size=8), calidad=st.booleans())
def test_propiedad_chat_y_motor_deciden_igual(reserva, libre, corrimientos, calidad):
    """Para reservas, saldo libre y programas arbitrarios: misma decisión y, sin veto, balance válido."""
    s, p, alt = _base_propiedad()
    tramos = {t.activity_id: t for t in alt.schedule.activities}
    programa = alt.schedule.model_copy(deep=True)
    for t, dh in zip(sorted((t for t in programa.activities if t.activity_id in s.svc.ciclos_acero
                             and s.svc.ciclos_acero[t.activity_id]["lote_id"] == AC),
                            key=lambda t: t.activity_id), corrimientos):
        nuevo = max(0, tramos[t.activity_id].start_h + dh)
        t.end_h, t.start_h = t.end_h + (nuevo - t.start_h), nuevo
    falsa = SimpleNamespace(id=p.id, alternatives=[SimpleNamespace(id="X", schedule=programa, approvable=True)])
    fisico = reserva + libre
    _corte(s.svc, fisico, reservas_kg={AC: reserva} if reserva else {},
           calidad="SIM-CAL-P" if calidad or not fisico else None)
    chat = _misma_decision(s, falsa)
    _justificado(s, falsa, chat)
    if not chat.get("X"):
        _balance(s, falsa.alternatives[0])


# ------------------------------------------------------------------ 12. propuesta de abastecimiento
def test_propuesta_de_abastecimiento_chat_ficha_y_motor_coinciden():
    """17: la ficha de abastecimiento, el chat y el guardián del motor dan el mismo veto."""
    s = _sesion()
    s.svc.inventario.historial.clear()
    _corte(s.svc, 6000, reservas_kg={AC: 6000})
    r = s.integracion.proponer({AC: ["SIM-despacho-AC"]}, time_budget_s=10)
    assert r["estado"] == "PROPOSED", r.get("pendientes")
    p = r["propuesta"]
    chat = _misma_decision(s, p)
    ficha = {a["id"]: _claves(a["material_fuera_de_plazo"]) for a in r["comparacion"]["alternativas"]}
    for a in p.alternatives:
        assert ficha[a.id] == chat.get(a.id, []), a.id
    _justificado(s, p, chat)
    rec = next(a for a in p.alternatives if a.id == p.recommended_id)
    assert _sin_veto(chat, rec.id)
    _balance(s, rec)
    out = s.aprobar(SolicitudAprobacion(propuesta_id=p.id, alternativa_id=rec.id, remitente="jefe_obra"))
    assert out.version == 2
    _programa_integro(s, p.id)


# ------------------------------------------------------------------ 13-16, 18. ciclo de aprobación
def _con_veto():
    """Propuesta de grúa cuyas alternativas usan acero de AC-P2 antes del despacho (0 kg en bodega)."""
    s = _sesion()
    _corte(s.svc, 0)
    p = _directa(s)
    chat = _misma_decision(s, p)
    vetada = next(a for a in p.alternatives if a.approvable and chat.get(a.id))
    return s, p, vetada


def _foto(s):
    ws = s.motor.ws
    return (ws.project.version, schedule_hash(ws.approved), len(s.motor.history),
            len(s.svc.novedades), len(s.svc.inventario.historial), s.integracion.version)


def test_alternativa_vetada_no_modifica_el_programa():
    """18: el rechazo por veto no cambia programa, versión, historial ni estado de la propuesta."""
    s, p, vetada = _con_veto()
    antes = _foto(s)
    with pytest.raises(Conflicto, match="Veto de abastecimiento") as error:
        s.aprobar(SolicitudAprobacion(propuesta_id=p.id, alternativa_id=vetada.id, remitente="jefe_obra"))
    primera = s._vetos(p)[vetada.id][0]
    assert primera["partida"] in str(error.value) and primera["lote"] in str(error.value)
    assert _foto(s) == antes
    assert s.motor.proposals[p.id].status == ApprovalStatus.PROPOSED
    # El motor, llamado directo, rechaza por la misma razón.
    with pytest.raises(StaleProposalError, match="Veto de abastecimiento"):
        s.motor.approve(p.id, vetada.id, "jefe_obra")
    assert _foto(s) == antes


def test_cambio_de_inventario_entre_presentacion_y_aprobacion():
    """13: la propuesta se presentó con 29.001 kg reservados; si bodega cambia antes de aprobar,
    no se aprueba con la foto anterior (hay que recalcular)."""
    s = _sesion()
    _corte(s.svc, 29001, reservas_kg={AC: 29001})
    p = _directa(s)
    chat = _misma_decision(s, p)
    elegida = next(a for a in p.alternatives if a.approvable and _sin_veto(chat, a.id))
    _corte(s.svc, 0)  # bodega informa que el stock ya no está
    assert s._vetos(p).get(elegida.id)  # con el estado nuevo la alternativa queda vetada
    antes = _foto(s)
    with pytest.raises(Conflicto):
        s.aprobar(SolicitudAprobacion(propuesta_id=p.id, alternativa_id=elegida.id, remitente="jefe_obra"))
    assert _foto(s) == antes


def test_cambio_de_inventario_en_propuesta_de_abastecimiento():
    s = _sesion()
    s.svc.inventario.historial.clear()
    _corte(s.svc, 6000, reservas_kg={AC: 6000})
    r = s.integracion.proponer({AC: ["SIM-despacho-AC"]}, time_budget_s=10)
    p = r["propuesta"]
    _corte(s.svc, 0)
    antes = _foto(s)
    with pytest.raises(Conflicto, match="venció"):
        s.aprobar(SolicitudAprobacion(propuesta_id=p.id, alternativa_id=p.recommended_id, remitente="jefe_obra"))
    assert _foto(s) == antes


def test_aprobaciones_concurrentes_y_reintento():
    """14 y 15: dos aprobaciones simultáneas aplican una sola; el reintento es idempotente."""
    s = _sesion()
    _corte(s.svc, 29001, reservas_kg={AC: 29001})
    p = _directa(s)
    chat = _misma_decision(s, p)
    libres = [a for a in p.alternatives if a.approvable and _sin_veto(chat, a.id)]
    assert len(libres) >= 2
    barrera, resultados = threading.Barrier(2), {}

    def aprobar(alt):
        barrera.wait()
        try:
            resultados[alt.id] = s.aprobar(SolicitudAprobacion(propuesta_id=p.id, alternativa_id=alt.id,
                                                               remitente="jefe_obra"))
        except Conflicto as error:
            resultados[alt.id] = error

    hilos = [threading.Thread(target=aprobar, args=(a,)) for a in libres[:2]]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join(timeout=60)
    assert not any(h.is_alive() for h in hilos), "posible bloqueo mutuo"
    ok = [r for r in resultados.values() if not isinstance(r, Exception)]
    assert len(ok) == 1 and len(resultados) == 2
    assert s.motor.ws.project.version == 2
    assert sum(h["action"] == "approve" for h in s.motor.history) == 1
    # Reintento de la aprobación que ganó: misma respuesta, sin aplicar dos veces.
    otra = s.aprobar(SolicitudAprobacion(propuesta_id=p.id, alternativa_id=ok[0].alternativa_id,
                                         remitente="jefe_obra"))
    assert otra.repetido and otra.version == 2 and s.motor.ws.project.version == 2
    _programa_integro(s, p.id)


def test_propuesta_obsoleta_no_se_aprueba():
    """16: una propuesta reemplazada por otra más nueva no se puede aprobar."""
    s = _sesion()
    _corte(s.svc, 29001, reservas_kg={AC: 29001})
    vieja = _directa(s)
    nueva = s.motor.submit_events([_evento(s, "clima")], cut_h=0, time_budget_s=10)
    assert s.motor.proposals[vieja.id].status == ApprovalStatus.SUPERSEDED
    antes = _foto(s)
    alt = next(a for a in vieja.alternatives if a.approvable)
    with pytest.raises(Conflicto, match="SUPERSEDED"):
        s.aprobar(SolicitudAprobacion(propuesta_id=vieja.id, alternativa_id=alt.id, remitente="jefe_obra"))
    assert _foto(s) == antes and nueva.status == ApprovalStatus.PROPOSED


# ------------------------------------------------------------------ texto del chat
def test_el_chat_muestra_razones_verificables():
    s, p, vetada = _con_veto()
    with s.svc.lock:
        r = s.integracion.veto_logistico(p)
    filas = r["alternativas"][vetada.id]
    f = filas[0]
    assert f["inicio"] and f["lote"] in f["motivo"] and str(f["inicio"]) in f["motivo"]
    assert r["criterio"] in ("corte_vigente", "ficha") or r["criterio"].startswith("prudente")
