"""Hipotesis de intervencion como transformaciones explicitas y auditables del modelo.

Cada hipotesis produce una copia del proyecto (nunca muta la entrada), declara su costo
(prima fija o costo dentro del solver), la evidencia requerida y si es exploratoria.
"""

from __future__ import annotations

from collections.abc import Callable

from pydantic import BaseModel, Field

from constructiq.domain.models import (
    ActivityStatus,
    CalendarSpec,
    Project,
    Schedule,
    TimeBasis,
    WorkWindow,
)


class Hypothesis(BaseModel):
    id: str
    kind: str
    label: str
    params: dict = Field(default_factory=dict)
    rationale: str = ""
    fixed_premium_clp: int = 0  # costo fuera del solver (p.ej. despacho urgente)
    evidence_required: list[str] = Field(default_factory=list)
    evidence_provided: list[str] = Field(default_factory=list)

    @property
    def missing_evidence(self) -> list[str]:
        return [e for e in self.evidence_required if e not in self.evidence_provided]

    @property
    def exploratory(self) -> bool:
        return bool(self.missing_evidence)

    def signature(self) -> tuple:
        return (self.kind, tuple(sorted((k, str(v)) for k, v in self.params.items())))


def _future_modes(p: Project, mode_ids: set[str]):
    for a in p.activities:
        if a.status != ActivityStatus.PLANNED:
            continue
        for m in a.modes:
            if m.id in mode_ids:
                yield a, m


def apply_hypothesis(project: Project, h: Hypothesis) -> Project:
    p = project.model_copy(deep=True)
    if h.kind == "add_crew":
        r = next(r for r in p.resources if r.id == h.params["resource_id"])
        r.extra_units_max = max(r.extra_units_max, int(h.params.get("units", 1)))
        if "fixed_cost_clp" in h.params:
            r.extra_unit_fixed_cost_clp = int(h.params["fixed_cost_clp"])
    elif h.kind == "supplier_change":
        for _a, m in _future_modes(p, set(h.params.get("mode_ids", ["CONV_B"]))):
            m.enabled = True
            m.evidence_provided = list(set(m.evidence_provided) | set(h.evidence_provided))
    elif h.kind == "material_option":
        for _a, m in _future_modes(p, set(h.params.get("mode_ids", ["HRI_B"]))):
            m.enabled = True
            m.evidence_provided = list(set(m.evidence_provided) | set(h.evidence_provided))
    elif h.kind == "expedite_lot":
        lot = next(l for l in p.lots if l.id == h.params["lot_id"])
        lot.expected_arrival_h = max(p.status_h, lot.expected_arrival_h - int(h.params["advance_h"]))
    elif h.kind == "extended_shift":
        cal = h.params.get("calendar")
        p.calendar = CalendarSpec.model_validate(cal) if cal else extended_calendar(p.calendar)
    elif h.kind == "enable_modes":
        for _a, m in _future_modes(p, set(h.params["mode_ids"])):
            m.enabled = True
    else:
        raise ValueError(f"hipotesis desconocida: {h.kind}")
    p.metadata = {**p.metadata, "hypotheses": [*p.metadata.get("hypotheses", []), h.id]}
    return p


def extended_calendar(base: CalendarSpec, weekday_extra_h: int = 2, saturday: tuple[int, int] | None = (8, 13)) -> CalendarSpec:
    win = {}
    for d, ws in base.weekly_windows.items():
        if not ws:
            continue
        last = max(ws, key=lambda w: w.end_hour)
        new = [w for w in ws if w is not last] + [WorkWindow(start_hour=last.start_hour,
                                                             end_hour=min(24, last.end_hour + weekday_extra_h))]
        win[d] = new
    if saturday and 5 not in win:
        win[5] = [WorkWindow(start_hour=saturday[0], end_hour=saturday[1])]
    return CalendarSpec(id=f"{base.id}_extendido", name=f"{base.name} + turno extendido", weekly_windows=win)


def extended_shift_premium(project_ext: Project, base_calendar: CalendarSpec, schedule: Schedule,
                           surcharge: float = 0.5) -> int:
    """Costo de horas laborales programadas fuera del calendario base (recargo sobre costo horario)."""
    from constructiq.planning.calendar import WorkCalendar

    base = WorkCalendar(base_calendar, project_ext.start)
    ext = WorkCalendar(project_ext.calendar, project_ext.start)
    res = {r.id: r for r in project_ext.resources}
    acts = {a.id: a for a in project_ext.activities}
    total = 0.0
    for s in schedule.activities:
        a = acts[s.activity_id]
        if a.time_basis != TimeBasis.LABOR or s.fixed:
            continue
        m = a.mode(s.mode_id)
        rate = sum(res[ru.resource_id].cost_per_hour_clp * ru.quantity for ru in m.resources
                   if ru.duration_h is None)
        extra_h = sum(1 for t in range(s.start_h, s.end_h) if ext.is_working(t) and not base.is_working(t))
        total += extra_h * rate * surcharge
    return int(round(total))


HypothesisFactory = Callable[..., Hypothesis]
