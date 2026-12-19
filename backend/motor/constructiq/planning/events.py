"""Aplicacion de contingencias y congelamiento del avance en el instante de corte."""

from __future__ import annotations

import math

from pydantic import BaseModel, Field

from constructiq.domain.models import (
    ActivityStatus,
    DataStatus,
    DisruptionEvent,
    EventType,
    LotStatus,
    Project,
    Schedule,
    TimeBasis,
    Unavailability,
)

MIN_CONFIDENCE = 0.6

_REQUIRED = {
    EventType.SUPPLY_DELAY: [("lot_id", "new_arrival_h|delay_h")],
    EventType.RESOURCE_UNAVAILABLE: [("resource_id", "start_h", "end_h")],
    EventType.ACTIVITY_DELAY: [("activity_id", "not_before_h")],
    EventType.DURATION_CHANGE: [("activity_ids", "factor|new_duration_h")],
    EventType.CERTIFICATE_MISSING: [("lot_id", "certificate")],
    EventType.CERTIFICATE_RECEIVED: [("lot_id", "certificate")],
    EventType.BUDGET_CHANGE: [("limit_clp|committed_clp",)],
    EventType.WEATHER: [("resource_ids", "start_h", "end_h")],
    EventType.PROGRESS_UPDATE: [("activity_id", "progress")],
}


class EventValidation(BaseModel):
    event_id: str
    status: DataStatus
    issues: list[str] = Field(default_factory=list)


ON_SITE = (LotStatus.RECEIVED, LotStatus.RELEASED, LotStatus.HELD, LotStatus.PENDING_CERTIFICATION,
           LotStatus.REJECTED)


def _started_before(project: Project, schedule: Schedule | None, cut: int):
    """(actividad, modo) iniciadas antes del corte: estado real o, si no hay, programa aprobado."""
    sch = schedule.by_id() if schedule is not None else {}
    for a in project.activities:
        if a.status in (ActivityStatus.COMPLETED, ActivityStatus.IN_PROGRESS):
            yield a, a.actual_mode_id or (sch[a.id].mode_id if a.id in sch else None)
        elif a.id in sch and sch[a.id].start_h < cut:
            yield a, sch[a.id].mode_id


def overdue_lots(project: Project, cut: int) -> list[str]:
    """Lotes en transito cuya llegada prevista ya paso sin recepcion confirmada.
    El modelo los sigue tratando como disponibles en su fecha prevista: hay que confirmarlo."""
    return [l.id for l in project.lots
            if l.status == LotStatus.IN_TRANSIT and l.expected_arrival_h <= cut and l.quantity > 0]


def _consumed_needs_lot(project: Project, schedule: Schedule | None, lot, cut: int) -> bool:
    """True si el consumo iniciado antes del corte no se cubre sin este lote."""
    from constructiq.planning.compiled import lot_available_h

    used = 0.0
    for a, mode_id in _started_before(project, schedule, cut):
        m = next((m for m in a.modes if m.id == mode_id), None)
        if m is not None:
            used += sum(u.quantity for u in m.materials if u.material_id == lot.material_id)
    supply = 0.0
    for other in project.lots:
        if other.id == lot.id or other.material_id != lot.material_id:
            continue
        av = lot_available_h(project, other)
        if av is not None and av <= cut:
            supply += other.quantity
    return used > supply + 1e-9


def validate_event(project: Project, ev: DisruptionEvent, schedule: Schedule | None = None) -> EventValidation:
    """``schedule``: programa aprobado vigente (para saber que material ya se consumio al corte)."""
    issues = []
    for group in _REQUIRED.get(ev.type, []):
        for key in group:
            alts = key.split("|")
            if not any(k in ev.magnitude for k in alts):
                issues.append(f"falta magnitud '{key}'")
    if issues:
        return EventValidation(event_id=ev.id, status=DataStatus.MISSING_DATA, issues=issues)
    mg = ev.magnitude
    lots = {l.id for l in project.lots}
    if "lot_id" in mg and mg["lot_id"] not in lots:
        issues.append(f"lote inexistente {mg['lot_id']}")
    elif ev.type == EventType.SUPPLY_DELAY:
        lot = next(l for l in project.lots if l.id == mg["lot_id"])
        cut = max(project.status_h, ev.effective_h)
        new_arrival = int(mg["new_arrival_h"]) if "new_arrival_h" in mg \
            else lot.expected_arrival_h + int(mg.get("delay_h", 0))
        if lot.status in ON_SITE:
            issues.append(f"lote {lot.id} ya esta en obra ({lot.status.value}): un atraso de despacho no aplica; "
                          "revisar si corresponde retencion de calidad")
        elif lot.expected_arrival_h <= cut:
            # entrega vencida: la fecha prevista paso, pero eso no prueba la recepcion
            if _consumed_needs_lot(project, schedule, lot, cut):
                issues.append(f"lote {lot.id}: el programa ya consumio su material antes del corte {cut}; "
                              "confirmar si se recibio antes de declarar un atraso")
            elif new_arrival <= cut:
                issues.append(f"lote {lot.id}: entrega vencida; la nueva llegada ({new_arrival}) debe ser "
                              f"posterior al corte {cut} (usar new_arrival_h)")
    rids = {r.id for r in project.resources}
    for rid in ([mg["resource_id"]] if "resource_id" in mg else []) + list(mg.get("resource_ids", [])):
        if rid not in rids:
            issues.append(f"recurso inexistente {rid}")
    aids = {a.id for a in project.activities}
    for aid in ([mg["activity_id"]] if "activity_id" in mg else []) + list(mg.get("activity_ids", [])):
        if aid not in aids:
            issues.append(f"actividad inexistente {aid}")
    if "start_h" in mg and "end_h" in mg and mg["end_h"] <= mg["start_h"]:
        issues.append("intervalo vacio o invertido")
    if mg.get("delay_h", 0) < 0 or mg.get("factor", 1) <= 0:
        issues.append("magnitud fisicamente invalida")
    if issues:
        return EventValidation(event_id=ev.id, status=DataStatus.INVALID_INPUT, issues=issues)
    if ev.base_version is not None and ev.base_version != project.version:
        return EventValidation(event_id=ev.id, status=DataStatus.NEEDS_CONFIRMATION,
                               issues=[f"evento referido a la version {ev.base_version}; la vigente es "
                                       f"{project.version}: conciliar con el programa vigente antes de usarlo"])
    if ev.confidence < MIN_CONFIDENCE or not ev.evidence:
        return EventValidation(event_id=ev.id, status=DataStatus.NEEDS_CONFIRMATION,
                               issues=["confianza insuficiente o sin evidencia adjunta"])
    return EventValidation(event_id=ev.id, status=DataStatus.READY)


# Ventanas de indisponibilidad: varias sobre el mismo recurso se suman, no se contradicen.
_CUMULATIVE = (EventType.RESOURCE_UNAVAILABLE, EventType.WEATHER)


def _logical_key(ev: DisruptionEvent) -> tuple:
    """Identidad logica de un hecho. ACTIVITY_DELAY: (tipo, actividad, lote de suministro).

    Dos lotes que restringen la misma actividad son restricciones independientes (rige el maximo),
    no hechos contradictorios. Sin ``supply_lot_id`` se conserva la identidad anterior.
    """
    mg = ev.magnitude
    if ev.type == EventType.ACTIVITY_DELAY:
        return (ev.type, mg.get("activity_id"), mg.get("supply_lot_id"))
    obj = mg.get("lot_id") or mg.get("activity_id")
    return (ev.type, obj) if ev.type != EventType.PROGRESS_UPDATE else (ev.type, obj, ev.effective_h)


def reconcile_activity_delays(events: list[DisruptionEvent]) -> tuple[list[DisruptionEvent], list[dict]]:
    """Ordena los ACTIVITY_DELAY antes de aplicarlos. Devuelve (eventos que rigen, decisiones).

    - duplicado exacto (misma identidad, mismo ``not_before_h``): rige el primero;
    - actualizacion posterior (misma identidad, ``effective_h`` mayor): rige la mas reciente, aunque
      adelante la fecha (el maximo de ``apply_event`` no puede bajar una restriccion ya aplicada);
    - hechos incompatibles (misma identidad y ``effective_h``, distinto valor): quedan ambos, y
      ``detect_contradictions`` los envia a revision;
    - lotes distintos sobre una actividad (materiales obligatorios): quedan todos y rige el maximo;
    - proveedores alternativos (mismo ``alternative_group``, mutuamente excluyentes): basta el
      primero que llegue, asi que rige el MENOR ``not_before_h`` del grupo, no el maximo.
    Los demas tipos de evento pasan sin cambios.
    """
    otros, por_clave = [], {}
    decisiones: list[dict] = []
    for ev in events:
        if ev.type != EventType.ACTIVITY_DELAY:
            otros.append(ev)
            continue
        por_clave.setdefault(_logical_key(ev), []).append(ev)
    vigentes: list[DisruptionEvent] = []
    for clave, evs in por_clave.items():
        unicos: list[DisruptionEvent] = []
        for ev in evs:
            igual = next((u for u in unicos if u.magnitude.get("not_before_h") == ev.magnitude.get("not_before_h")
                          and u.effective_h == ev.effective_h), None)
            if igual is not None:
                decisiones.append(dict(tipo="duplicado_exacto", evento=ev.id, igual_a=igual.id))
            else:
                unicos.append(ev)
        ultimo = max(u.effective_h for u in unicos)
        recientes = [u for u in unicos if u.effective_h == ultimo]
        for u in unicos:
            if u.effective_h < ultimo:
                decisiones.append(dict(tipo="actualizacion_posterior", reemplazado=u.id,
                                       por=[r.id for r in recientes]))
        vigentes += recientes
    grupos: dict[tuple, list[DisruptionEvent]] = {}
    finales: list[DisruptionEvent] = []
    for ev in vigentes:
        g = ev.magnitude.get("alternative_group")
        (grupos.setdefault((ev.magnitude.get("activity_id"), g), []) if g is not None else finales).append(ev)
    for (aid, g), evs in grupos.items():
        if len({_logical_key(e) for e in evs}) < len(evs):
            # dos hechos del mismo lote en el grupo (incompatibles): no son proveedores alternativos;
            # quedan todos para que detect_contradictions los envie a revision
            decisiones.append(dict(tipo="grupo_alternativo_con_hechos_incompatibles", actividad=aid, grupo=g,
                                   eventos=[e.id for e in evs]))
            finales += evs
            continue
        rige = min(evs, key=lambda e: int(e.magnitude["not_before_h"]))
        if len(evs) > 1:
            decisiones.append(dict(tipo="proveedores_alternativos", actividad=aid, grupo=g, rige=rige.id,
                                   descartados=[e.id for e in evs if e is not rige]))
        finales.append(rige)
    por_actividad = {}
    for ev in finales:
        por_actividad.setdefault(ev.magnitude.get("activity_id"), []).append(ev)
    for aid, evs in por_actividad.items():
        lotes = {e.magnitude.get("supply_lot_id") for e in evs}
        if len(lotes) > 1:
            decisiones.append(dict(tipo="materiales_obligatorios", actividad=aid,
                                   lotes=sorted(str(x) for x in lotes),
                                   release_h=max(int(e.magnitude["not_before_h"]) for e in evs)))
    orden = {id(e): k for k, e in enumerate(events)}
    return sorted(otros + finales, key=lambda e: orden[id(e)]), decisiones


def detect_contradictions(events: list[DisruptionEvent]) -> list[str]:
    """Mensajes contradictorios: el mismo hecho sobre el mismo objeto con valores incompatibles.

    - atraso de un mismo lote con distinta llegada; misma actividad y mismo lote de suministro con
      distinto inicio minimo en el mismo instante (otro instante es una actualizacion);
    - avance distinto de una actividad informado para el mismo instante;
    - certificado faltante y recibido para el mismo lote y certificado en el mismo instante.
    Varias ventanas de indisponibilidad de un recurso no son contradictorias.
    """
    out = []
    seen: dict[tuple, DisruptionEvent] = {}
    for ev in events:
        if ev.type in _CUMULATIVE:
            continue
        mg = ev.magnitude
        obj = mg.get("lot_id") or mg.get("activity_id")
        if obj is None:
            continue
        if ev.type in (EventType.CERTIFICATE_MISSING, EventType.CERTIFICATE_RECEIVED):
            key = ("CERT", obj, mg.get("certificate"), ev.effective_h)
            prev = seen.get(key)
            if prev is not None and prev.type != ev.type:
                out.append(f"eventos {prev.id} y {ev.id} contradictorios sobre {obj}")
            seen[key] = ev
            continue
        key = _logical_key(ev)
        if key in seen:
            a, b = seen[key].magnitude, mg
            comparable = {k for k in a if k in b and k not in ("lot_id", "resource_id", "activity_id",
                                                                 "supply_lot_id", "alternative_group")}
            mismo_instante = ev.type != EventType.ACTIVITY_DELAY or seen[key].effective_h == ev.effective_h
            if mismo_instante and any(a[k] != b[k] for k in comparable):
                out.append(f"eventos {seen[key].id} y {ev.id} contradictorios sobre {obj}")
        seen[key] = ev
    return out


def apply_event(project: Project, ev: DisruptionEvent) -> Project:
    """Devuelve una NUEVA version del proyecto con el evento incorporado (no muta la entrada)."""
    p = project.model_copy(deep=True)
    mg = ev.magnitude
    t = ev.type
    if t == EventType.SUPPLY_DELAY:
        lot = next(l for l in p.lots if l.id == mg["lot_id"])
        lot.expected_arrival_h = int(mg["new_arrival_h"]) if "new_arrival_h" in mg \
            else lot.expected_arrival_h + int(mg["delay_h"])
        lot.notes = (lot.notes + f" | atraso {ev.id}").strip(" |")
    elif t in (EventType.RESOURCE_UNAVAILABLE, EventType.WEATHER):
        rids = [mg["resource_id"]] if "resource_id" in mg else mg["resource_ids"]
        for rid in rids:
            r = next(r for r in p.resources if r.id == rid)
            units = int(mg.get("units", r.capacity))
            if units > 0:
                r.unavailability.append(Unavailability(start_h=int(mg["start_h"]), end_h=int(mg["end_h"]),
                                                       units=units, reason=ev.description or t.value, event_id=ev.id))
    elif t == EventType.ACTIVITY_DELAY:
        a = next(a for a in p.activities if a.id == mg["activity_id"])
        a.release_h = max(a.release_h or 0, int(mg["not_before_h"]))
    elif t == EventType.DURATION_CHANGE:
        for aid in mg["activity_ids"]:
            a = next(a for a in p.activities if a.id == aid)
            if a.status != ActivityStatus.PLANNED:
                continue
            for m in a.modes:
                if "new_duration_h" in mg:
                    m.duration_h = int(mg["new_duration_h"])
                else:
                    m.duration_h = max(1, int(math.ceil(m.duration_h * float(mg["factor"]))))
                for ru in m.resources:
                    if ru.duration_h is not None and ru.offset_h + ru.duration_h > m.duration_h:
                        ru.duration_h = max(1, m.duration_h - ru.offset_h)
                        if ru.offset_h >= m.duration_h:
                            ru.offset_h, ru.duration_h = 0, min(ru.duration_h, m.duration_h)
    elif t == EventType.CERTIFICATE_MISSING:
        lot = next(l for l in p.lots if l.id == mg["lot_id"])
        lot.certificates_provided = [c for c in lot.certificates_provided if c != mg["certificate"]]
        lot.status = LotStatus.PENDING_CERTIFICATION
        lot.certificate_expected_h = mg.get("expected_h")
    elif t == EventType.CERTIFICATE_RECEIVED:
        lot = next(l for l in p.lots if l.id == mg["lot_id"])
        if mg["certificate"] not in lot.certificates_provided:
            lot.certificates_provided.append(mg["certificate"])
        lot.status = LotStatus.RECEIVED
    elif t == EventType.BUDGET_CHANGE:
        if "limit_clp" in mg:
            p.budget.limit_clp = mg["limit_clp"]
        if "committed_clp" in mg:
            p.budget.committed_clp = mg["committed_clp"]
    elif t == EventType.PROGRESS_UPDATE:
        a = next(a for a in p.activities if a.id == mg["activity_id"])
        a.progress = float(mg["progress"])
        if "actual_start_h" in mg:
            a.actual_start_h = int(mg["actual_start_h"])
        if a.progress >= 1.0:
            a.status = ActivityStatus.COMPLETED
            a.actual_end_h = int(mg.get("actual_end_h", ev.effective_h))
        elif a.actual_start_h is not None:
            a.status = ActivityStatus.IN_PROGRESS
    p.metadata = {**p.metadata, "applied_events": [*p.metadata.get("applied_events", []), ev.id]}
    return p


def freeze_progress(project: Project, schedule: Schedule, cut_h: int) -> Project:
    """Congela el avance al instante de corte suponiendo ejecucion segun el programa aprobado.

    - termino <= corte  -> COMPLETED con fechas reales = programadas;
    - inicio < corte < termino -> IN_PROGRESS con avance proporcional a horas productivas ejecutadas;
    - resto PLANNED (reorganizable).
    Actividades ya marcadas con estado real (PROGRESS_UPDATE) se respetan.
    """
    from constructiq.planning.calendar import WorkCalendar

    p = project.model_copy(deep=True)
    p.status_h = max(p.status_h, cut_h)
    cal = WorkCalendar(p.calendar, p.start)
    sch = schedule.by_id()
    for a in p.activities:
        if a.status == ActivityStatus.COMPLETED or a.id not in sch:
            continue
        s = sch[a.id]
        if a.status == ActivityStatus.IN_PROGRESS:
            # avanzar actividades iniciadas en un corte anterior segun el programa aprobado
            if s.end_h <= cut_h:
                a.status = ActivityStatus.COMPLETED
                a.actual_end_h = s.end_h
                a.progress = 1.0
            elif a.time_basis == TimeBasis.LABOR:
                d = a.mode(a.actual_mode_id or s.mode_id).duration_h
                rem = cal.W(s.end_h) - cal.W(cut_h)
                a.progress = min(0.999, max(a.progress, 1 - rem / d)) if d else 0.999
            continue
        if s.end_h <= cut_h:
            a.status = ActivityStatus.COMPLETED
            a.actual_start_h, a.actual_end_h, a.actual_mode_id = s.start_h, s.end_h, s.mode_id
            a.progress = 1.0
        elif s.start_h < cut_h:
            a.status = ActivityStatus.IN_PROGRESS
            a.actual_start_h, a.actual_mode_id = s.start_h, s.mode_id
            d = a.mode(s.mode_id).duration_h
            if a.time_basis == TimeBasis.LABOR:
                done = cal.W(cut_h) - cal.W(s.start_h)
                a.progress = min(0.999, done / d) if d else 0.999
            else:
                a.progress = min(0.999, (cut_h - s.start_h) / d) if d else 0.999
    return p
