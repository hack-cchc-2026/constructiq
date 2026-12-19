"""Verificador matematico INDEPENDIENTE del solver.

No reutiliza el compilador (``planning.compiled``), el calendario (``planning.calendar``)
ni el constructor de restricciones CP-SAT. Reconstruye todo desde ``Project`` + ``Schedule``
con una mascara horaria propia y comprueba restricciones mediante barridos temporales
(sweep-line) en horas calendario.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field

from pydantic import BaseModel, Field

from constructiq.domain.models import (
    ActivityStatus,
    LagBasis,
    LotStatus,
    PrecedenceType,
    Project,
    Schedule,
    TimeBasis,
    VerificationStatus,
)


class Violation(BaseModel):
    code: str
    message: str
    activity_id: str | None = None
    resource_id: str | None = None
    time_h: int | None = None


class VerificationReport(BaseModel):
    passed: bool
    violations: list[Violation] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    missing_evidence: dict[str, list[str]] = Field(default_factory=dict)
    recomputed_makespan_h: int | None = None
    recomputed_cost_clp: int | None = None
    recomputed_disruption: int | None = None
    recomputed_n_changes: int | None = None
    checks: list[str] = Field(default_factory=list)

    def codes(self) -> set[str]:
        return {v.code for v in self.violations}


class _Clock:
    """Mascara horaria construida de forma independiente."""

    def __init__(self, project: Project):
        week = [0] * 168
        for day, wins in project.calendar.weekly_windows.items():
            for w in wins:
                for h in range(w.start_hour, w.end_hour):
                    week[day * 24 + h] = 1
        self.week = week
        self.offset = project.start.weekday() * 24 + project.start.hour
        self._prefix = [0]

    def working(self, t: int) -> bool:
        return self.week[(t + self.offset) % 168] == 1

    def _extend(self, t: int):
        p = self._prefix
        while len(p) <= t:
            k = len(p) - 1
            p.append(p[-1] + (1 if self.working(k) else 0))

    def count(self, a: int, b: int) -> int:
        """Horas laborales en [a, b)."""
        if b <= a:
            return 0
        self._extend(b)
        return self._prefix[b] - self._prefix[a]

    def Wv(self, t: int) -> int:
        return self.count(0, max(t, 0))

    def working_hours(self, a: int, b: int) -> list[int]:
        return [h for h in range(a, b) if self.working(h)]


def _lot_availability(project: Project, lot) -> int | None:
    if lot.status in (LotStatus.REJECTED, LotStatus.HELD):
        return None
    mat = next(m for m in project.materials if m.id == lot.material_id)
    lacking = set(mat.certificates_required) - set(lot.certificates_provided)
    if lacking or lot.status == LotStatus.PENDING_CERTIFICATION:
        if lot.certificate_expected_h is None:
            return None
        return max(lot.expected_arrival_h, lot.certificate_expected_h)
    return lot.expected_arrival_h


def verify_schedule(project: Project, schedule: Schedule, reference: Schedule | None = None,
                    budget_limit: int | None = None, check_cost_report: bool = True) -> VerificationReport:
    V: list[Violation] = []
    warn: list[str] = []
    checks: list[str] = []
    clock = _Clock(project)
    cut = project.status_h
    acts = {a.id: a for a in project.activities}
    res = {r.id: r for r in project.resources}

    # ---------------------------------------------------------------- cobertura
    checks.append("coverage")
    seen = defaultdict(int)
    for s in schedule.activities:
        seen[s.activity_id] += 1
    for aid in acts:
        if seen.get(aid, 0) == 0:
            V.append(Violation(code="MISSING_ACTIVITY", activity_id=aid, message="actividad no programada"))
        elif seen[aid] > 1:
            V.append(Violation(code="DUPLICATE_ACTIVITY", activity_id=aid, message="actividad repetida"))
    for aid in seen:
        if aid not in acts:
            V.append(Violation(code="UNKNOWN_ACTIVITY", activity_id=aid, message="identificador desconocido"))
    sch = {s.activity_id: s for s in schedule.activities if s.activity_id in acts}

    # ---------------------------------------------------------------- modos y duraciones
    checks.append("modes_durations_calendar")
    mode_of = {}
    missing_ev: dict[str, list[str]] = {}
    remaining: dict[str, int] = {}
    for aid, s in sch.items():
        a = acts[aid]
        mode = next((m for m in a.modes if m.id == s.mode_id), None)
        if mode is None:
            V.append(Violation(code="INVALID_MODE", activity_id=aid, message=f"modo {s.mode_id} inexistente"))
            continue
        mode_of[aid] = mode
        frozen = a.status != ActivityStatus.PLANNED
        if not mode.enabled and not (frozen and a.actual_mode_id == mode.id):
            V.append(Violation(code="INELIGIBLE_MODE", activity_id=aid, message=f"modo {mode.id} no habilitado"))
        if mode.missing_evidence and not frozen:
            missing_ev[aid] = list(mode.missing_evidence)
        if s.end_h < s.start_h:
            V.append(Violation(code="NEGATIVE_DURATION", activity_id=aid, message="termino antes del inicio"))
            continue
        if a.status == ActivityStatus.COMPLETED:
            if s.start_h != a.actual_start_h or s.end_h != a.actual_end_h:
                V.append(Violation(code="FROZEN_CHANGED", activity_id=aid, message="actividad terminada modificada"))
            continue
        if a.status == ActivityStatus.IN_PROGRESS:
            if s.start_h != a.actual_start_h:
                V.append(Violation(code="FROZEN_CHANGED", activity_id=aid, message="inicio real modificado"))
            if a.actual_mode_id and s.mode_id != a.actual_mode_id:
                V.append(Violation(code="FROZEN_CHANGED", activity_id=aid, message="modo real modificado"))
        else:
            if s.start_h < cut:
                V.append(Violation(code="STARTS_BEFORE_CUT", activity_id=aid, time_h=s.start_h,
                                   message=f"inicia en {s.start_h} antes del corte {cut}"))
            if a.release_h is not None and s.start_h < a.release_h:
                V.append(Violation(code="RELEASE", activity_id=aid, time_h=s.start_h,
                                   message=f"inicia antes de su liberacion {a.release_h}"))
        d = mode.duration_h
        if a.time_basis == TimeBasis.PHYSICAL:
            if s.end_h - s.start_h != d:
                V.append(Violation(code="DURATION", activity_id=aid,
                                   message=f"proceso fisico dura {s.end_h - s.start_h} != {d}"))
            continue
        if a.status == ActivityStatus.IN_PROGRESS:
            rem = max(0, math.ceil((1 - a.progress) * d - 1e-9))
            remaining[aid] = rem
            anchor = s.resume_h if s.resume_h is not None else max(s.start_h, cut)
            if anchor < cut:
                V.append(Violation(code="STARTS_BEFORE_CUT", activity_id=aid, message="reanudacion antes del corte"))
            if s.resume_h is not None and not a.interruptible and clock.count(cut, anchor) > 0:
                V.append(Violation(code="INDIVISIBLE", activity_id=aid, message="actividad no interrumpible pausada"))
            got = clock.count(anchor, s.end_h)
            if rem > 0 and (got != rem or not clock.working(s.end_h - 1)):
                V.append(Violation(code="DURATION", activity_id=aid, message=f"restante {got} != {rem}"))
            continue
        if not clock.working(s.start_h):
            V.append(Violation(code="CALENDAR", activity_id=aid, time_h=s.start_h,
                               message="inicia en hora no laboral"))
        if not clock.working(s.end_h - 1):
            V.append(Violation(code="CALENDAR", activity_id=aid, time_h=s.end_h,
                               message="termina despues de hora no laboral (termino no ajustado)"))
        got = clock.count(s.start_h, s.end_h)
        if got != d:
            V.append(Violation(code="DURATION", activity_id=aid, message=f"horas productivas {got} != {d}"))
        if not a.divisible and (s.end_h - s.start_h) != got:
            V.append(Violation(code="INDIVISIBLE", activity_id=aid,
                               message="actividad indivisible interrumpida por horario no laboral"))

    # ---------------------------------------------------------------- acoplamientos
    checks.append("mode_coupling")
    for aid, mode in mode_of.items():
        if mode.coupled_to is not None:
            tgt = mode_of.get(mode.coupled_to.activity_id)
            if tgt is None or tgt.id not in mode.coupled_to.mode_ids:
                V.append(Violation(code="COUPLING", activity_id=aid,
                                   message=f"modo {mode.id} incompatible con modo de {mode.coupled_to.activity_id}"))

    # ---------------------------------------------------------------- precedencias
    checks.append("precedences")
    for p in project.precedences:
        if p.pred not in sch or p.succ not in sch:
            continue
        ai, aj = acts[p.pred], acts[p.succ]
        if ai.status != ActivityStatus.PLANNED and aj.status != ActivityStatus.PLANNED:
            continue  # historia
        si, sj = sch[p.pred], sch[p.succ]
        lag = p.lag_for_mode(si.mode_id)
        both_labor = ai.time_basis == TimeBasis.LABOR and aj.time_basis == TimeBasis.LABOR
        calendar = p.lag_basis == LagBasis.CALENDAR or not both_labor
        f = (lambda t: t) if calendar else clock.Wv
        pairs = {PrecedenceType.FS: (sj.start_h, si.end_h), PrecedenceType.SS: (sj.start_h, si.start_h),
                 PrecedenceType.FF: (sj.end_h, si.end_h), PrecedenceType.SF: (sj.end_h, si.start_h)}
        lhs, rhs = pairs[p.type]
        if f(lhs) < f(rhs) + lag:
            V.append(Violation(code="PRECEDENCE", activity_id=p.succ,
                               message=f"{p.pred}->{p.succ} {p.type.value} lag {lag} "
                                       f"({'calendario' if calendar else 'laboral'}) violada"))

    # ---------------------------------------------------------------- recursos (barrido)
    checks.append("resources_sweep")
    events: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for aid, s in sch.items():
        a = acts[aid]
        mode = mode_of.get(aid)
        if mode is None or a.time_basis != TimeBasis.LABOR or a.status == ActivityStatus.COMPLETED:
            continue
        if a.status == ActivityStatus.IN_PROGRESS:
            anchor = s.resume_h if s.resume_h is not None else max(s.start_h, cut)
            hours = clock.working_hours(anchor, s.end_h)
            first_k = mode.duration_h - remaining.get(aid, len(hours))
        else:
            hours = clock.working_hours(s.start_h, s.end_h)
            first_k = 0
        for ru in mode.resources:
            dur = ru.duration_h if ru.duration_h is not None else mode.duration_h - ru.offset_h
            for k in range(ru.offset_h, ru.offset_h + dur):
                idx = k - first_k
                if 0 <= idx < len(hours):
                    events[ru.resource_id].append((hours[idx], ru.quantity))
    for rid, r in res.items():
        extra = schedule.extra_units.get(rid, 0)
        if extra > r.extra_units_max:
            V.append(Violation(code="EXTRA_UNITS", resource_id=rid, message=f"{extra} > max {r.extra_units_max}"))
        # perfil de capacidad por hora (solo horas laborales; las no laborales no aceptan carga)
        ev = []
        for h, q in events.get(rid, []):
            ev.append((h, q))
            ev.append((h + 1, -q))
        # Indisponibilidad por hora: suma de eventos con tope en la capacidad maxima (dos eventos
        # sobre la misma grua no bloquean dos gruas). Implementacion propia, sin usar el compilado.
        bloqueadas: dict[int, int] = {}
        for u in r.unavailability:
            for h in clock.working_hours(max(u.start_h, cut), u.end_h):
                bloqueadas[h] = bloqueadas.get(h, 0) + u.units
        for h, q in bloqueadas.items():
            q = min(q, r.capacity + r.extra_units_max)
            ev.append((h, q))
            ev.append((h + 1, -q))
        if not ev:
            continue
        ev.sort()
        cap = r.capacity + extra
        load, k = 0, 0
        while k < len(ev):
            t = ev[k][0]
            while k < len(ev) and ev[k][0] == t:
                load += ev[k][1]
                k += 1
            if load > cap and t >= cut:
                V.append(Violation(code="RESOURCE_CAPACITY", resource_id=rid, time_h=t,
                                   message=f"carga {load} > capacidad {cap} en t={t}"))
                break
        for h, _ in events.get(rid, []):
            if not clock.working(h):
                V.append(Violation(code="RESOURCE_CALENDAR", resource_id=rid, time_h=h,
                                   message="uso de recurso en hora no laboral"))
                break

    # ---------------------------------------------------------------- materiales (balance de masa)
    checks.append("materials_balance")
    for mat in project.materials:
        if not mat.track_inventory:
            continue
        ev = []
        for lot in project.lots:
            if lot.material_id != mat.id:
                continue
            av = _lot_availability(project, lot)
            if av is not None:
                ev.append((av, 0, lot.quantity))
        for aid, s in sch.items():
            mode = mode_of.get(aid)
            if mode is None:
                continue
            for mu in mode.materials:
                if mu.material_id == mat.id:
                    ev.append((s.start_h, 1, -mu.quantity))
        ev.sort()
        level = 0.0
        tol = 0.5 / mat.quantity_scale
        for t, _, q in ev:
            level += q
            if level < -tol:
                V.append(Violation(code="INVENTORY", time_h=t,
                                   message=f"inventario de {mat.id} negativo ({level:.2f}) en t={t}"))
                break

    # ---------------------------------------------------------------- plazos
    checks.append("deadlines")
    for aid, s in sch.items():
        a = acts[aid]
        if a.deadline_h is not None and s.end_h > a.deadline_h and a.status == ActivityStatus.PLANNED:
            V.append(Violation(code="DEADLINE", activity_id=aid, message=f"termina {s.end_h} > {a.deadline_h}"))
    for ms in project.milestones:
        if ms.deadline_h is not None:
            end = max((sch[x].end_h for x in ms.activity_ids if x in sch), default=0)
            if end > ms.deadline_h:
                warn.append(f"hito {ms.id} termina {end} > {ms.deadline_h}")

    # ---------------------------------------------------------------- costos y presupuesto
    checks.append("economics")
    cost = sum(m.incremental_cost_clp for m in mode_of.values())
    cost += sum(res[r].extra_unit_fixed_cost_clp * u for r, u in schedule.extra_units.items() if r in res)
    if check_cost_report and cost != schedule.cost_clp:
        V.append(Violation(code="COST_MISMATCH", message=f"costo informado {schedule.cost_clp} != recalculado {cost}"))
    limit = budget_limit if budget_limit is not None else project.budget.limit_clp
    if limit is not None and cost + project.budget.committed_clp > limit:
        V.append(Violation(code="BUDGET", message=f"costo {cost} + comprometido {project.budget.committed_clp} > {limit}"))

    # ---------------------------------------------------------------- plazo total y estabilidad
    checks.append("makespan")
    mk = max((s.end_h for s in sch.values()), default=0)
    if mk != schedule.makespan_h:
        V.append(Violation(code="MAKESPAN_MISMATCH", message=f"plazo informado {schedule.makespan_h} != {mk}"))
    D = nchg = None
    if reference is not None:
        checks.append("stability")
        ref = reference.by_id()
        D, nchg = 0, 0
        for aid, s in sch.items():
            a = acts[aid]
            if aid not in ref or a.status != ActivityStatus.PLANNED:
                continue
            if s.start_h != ref[aid].start_h:
                nchg += 1
            if a.time_basis == TimeBasis.LABOR:
                D += a.stability_weight * abs(clock.Wv(s.start_h) - clock.Wv(ref[aid].start_h))
        if schedule.disruption is not None and schedule.disruption != D:
            V.append(Violation(code="DISRUPTION_MISMATCH", message=f"D informado {schedule.disruption} != {D}"))

    return VerificationReport(passed=not V, violations=V, warnings=warn, missing_evidence=missing_ev,
                              recomputed_makespan_h=mk, recomputed_cost_clp=cost, recomputed_disruption=D,
                              recomputed_n_changes=nchg, checks=checks)


def stamp(schedule: Schedule, report: VerificationReport) -> Schedule:
    """Devuelve copia del programa con el estado de verificacion registrado."""
    return schedule.model_copy(update={
        "verification_status": VerificationStatus.PASSED if report.passed else VerificationStatus.FAILED,
        "verification_issues": [f"{v.code}: {v.message}" for v in report.violations[:50]],
    })
