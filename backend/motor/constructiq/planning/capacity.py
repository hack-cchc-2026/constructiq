"""Analisis de capacidad previo a la optimizacion (seccion 10).

W_r = sum_i q_ir d_ir  (horas-recurso de trabajo)  debe cumplir  W_r <= sum_t K_r(t).

Permite detectar objetivos fisicamente imposibles (p.ej. un desfase entre pisos menor que
la carga por piso de la cuadrilla critica) antes de ejecutar el solver.
"""

from __future__ import annotations

import math
from collections import defaultdict

from pydantic import BaseModel

from constructiq.domain.models import ActivityStatus, Project, TimeBasis
from constructiq.planning.calendar import WorkCalendar


class ResourceLoad(BaseModel):
    resource_id: str
    capacity: int
    load_h: int  # W_r (modo mas barato / primer modo)
    load_per_floor_h: float | None
    min_floor_offset_working_h: float | None  # cota del desfase entre pisos = carga por piso / capacidad
    available_h: int | None = None
    utilization: float | None = None
    required_capacity_for_target: int | None = None


class CapacityReport(BaseModel):
    resources: list[ResourceLoad]
    bottleneck: str | None
    min_floor_offset_working_days: float | None
    target_floor_offset_working_days: float | None = None
    target_feasible: bool | None = None
    horizon_h: int | None = None
    notes: list[str] = []


def capacity_analysis(project: Project, horizon_h: int | None = None, target_floor_offset_days: float | None = None,
                      hours_per_day: int | None = None) -> CapacityReport:
    cal = WorkCalendar(project.calendar, project.start)
    hpd = hours_per_day or project.metadata.get("hours_per_day") or max(cal.window_lengths)
    loads: dict[str, int] = defaultdict(int)
    per_floor: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    for a in project.activities:
        if a.time_basis != TimeBasis.LABOR or a.status == ActivityStatus.COMPLETED:
            continue
        m = next((m for m in a.modes if m.enabled), a.modes[0])
        for ru in m.resources:
            dur = ru.duration_h if ru.duration_h is not None else m.duration_h - ru.offset_h
            loads[ru.resource_id] += ru.quantity * dur
            if a.floor is not None:
                per_floor[ru.resource_id][a.floor] += ru.quantity * dur
    out = []
    avail = None
    if horizon_h is not None:
        avail = cal.W(horizon_h) - cal.W(project.status_h)
    for r in project.resources:
        W = loads.get(r.id, 0)
        if W == 0:
            continue
        pf = per_floor.get(r.id)
        lpf = max(pf.values()) if pf else None
        cap = max(r.capacity, 1)
        min_off = (lpf / cap) if lpf is not None else None
        req = None
        if target_floor_offset_days and lpf is not None:
            req = math.ceil(lpf / (target_floor_offset_days * hpd))
        out.append(ResourceLoad(resource_id=r.id, capacity=r.capacity, load_h=W, load_per_floor_h=lpf,
                                min_floor_offset_working_h=min_off,
                                available_h=avail * r.capacity if avail is not None else None,
                                utilization=(W / (avail * r.capacity)) if avail else None,
                                required_capacity_for_target=req))
    out.sort(key=lambda x: -(x.min_floor_offset_working_h or 0))
    bott = out[0].resource_id if out and out[0].min_floor_offset_working_h else None
    min_off_days = (out[0].min_floor_offset_working_h / hpd) if bott else None
    rep = CapacityReport(resources=out, bottleneck=bott, min_floor_offset_working_days=min_off_days,
                         target_floor_offset_working_days=target_floor_offset_days, horizon_h=horizon_h)
    if target_floor_offset_days is not None and min_off_days is not None:
        rep.target_feasible = min_off_days <= target_floor_offset_days + 1e-9
        if not rep.target_feasible:
            short = [x for x in out if (x.min_floor_offset_working_h or 0) / hpd > target_floor_offset_days]
            rep.notes.append(
                "objetivo fisicamente imposible con la capacidad declarada: "
                + ", ".join(f"{x.resource_id} requiere {x.required_capacity_for_target} (tiene {x.capacity})"
                            for x in short))
    if avail is not None:
        over = [x.resource_id for x in out if x.utilization and x.utilization > 1]
        if over:
            rep.notes.append(f"carga superior a la capacidad en el horizonte: {over}")
    return rep
