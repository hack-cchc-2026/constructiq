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


def validate_event(project: Project, ev: DisruptionEvent) -> EventValidation:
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
        if lot.status in (LotStatus.RECEIVED, LotStatus.RELEASED) or lot.expected_arrival_h <= cut:
            issues.append(f"lote {lot.id} ya recibido (llegada {lot.expected_arrival_h} <= {cut}): "
                          "un atraso de despacho no aplica; revisar si corresponde retencion de calidad")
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
    if ev.confidence < MIN_CONFIDENCE or not ev.evidence:
        return EventValidation(event_id=ev.id, status=DataStatus.NEEDS_CONFIRMATION,
                               issues=["confianza insuficiente o sin evidencia adjunta"])
    return EventValidation(event_id=ev.id, status=DataStatus.READY)


def detect_contradictions(events: list[DisruptionEvent]) -> list[str]:
    """Mensajes contradictorios: mismo objeto con magnitudes incompatibles."""
    out = []
    seen: dict[tuple, DisruptionEvent] = {}
    for ev in events:
        key = (ev.type, ev.magnitude.get("lot_id") or ev.magnitude.get("resource_id") or ev.magnitude.get("activity_id"))
        if key[1] is None:
            continue
        if key in seen:
            a, b = seen[key].magnitude, ev.magnitude
            comparable = {k for k in a if k in b and k not in ("lot_id", "resource_id", "activity_id")}
            if any(a[k] != b[k] for k in comparable):
                out.append(f"eventos {seen[key].id} y {ev.id} contradictorios sobre {key[1]}")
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
