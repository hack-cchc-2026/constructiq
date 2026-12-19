"""Compilacion del modelo canonico a una representacion indexada para los motores.

La comparten la heuristica (SSGS) y CP-SAT. El verificador independiente NO la usa:
trabaja directamente sobre ``Project`` + ``Schedule`` en horas calendario.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from constructiq.domain.exceptions import InvalidInputError
from constructiq.domain.models import (
    ActivityStatus,
    LagBasis,
    LotStatus,
    PrecedenceType,
    Project,
    TimeBasis,
)
from constructiq.planning.calendar import WorkCalendar


@dataclass
class CUsage:
    r: int
    qty: int
    offset: int
    dur: int  # horas productivas


@dataclass
class CMode:
    k: int  # indice dentro de la actividad compilada
    id: str
    duration: int
    usages: list[CUsage]
    mats: list[tuple[int, int]]  # (material idx, cantidad escalada)
    cost: int
    coupled: tuple[int, list[int]] | None  # (actividad idx, modos idx)
    missing_evidence: list[str]


@dataclass
class CFixed:
    mode_k: int
    cs: int
    ce: int
    ws: int | None
    we: int | None
    completed: bool
    res_from_w: int | None  # para iniciadas: recursos ocupados desde W(corte)
    done_h: int = 0  # horas productivas ya ejecutadas
    rem: int = 0  # horas productivas restantes
    resumable: bool = False  # iniciada e interrumpible: la reanudacion es variable (>= corte)


@dataclass
class CAct:
    idx: int
    id: str
    labor: bool
    divisible: bool
    modes: list[CMode]
    release_c: int
    deadline_c: int | None
    weight: int
    fixed: CFixed | None = None
    preds: list[int] = field(default_factory=list)  # indices de aristas entrantes
    succs: list[int] = field(default_factory=list)


@dataclass
class CEdge:
    i: int
    j: int
    type: PrecedenceType
    lag: int
    mode_lags: dict[int, int]  # modo k de i -> desfase
    calendar: bool  # True: restriccion en tiempo calendario; False: en indice laboral

    def lag_for(self, k: int | None) -> int:
        if k is not None and k in self.mode_lags:
            return self.mode_lags[k]
        return self.lag

    @property
    def min_lag(self) -> int:
        return min([self.lag, *self.mode_lags.values()]) if self.mode_lags else self.lag

    @property
    def max_lag(self) -> int:
        return max([self.lag, *self.mode_lags.values()]) if self.mode_lags else self.lag


@dataclass
class CRes:
    idx: int
    id: str
    cap: int
    unavail: list[tuple[int, int, int]]  # (w_ini, w_fin, unidades) en indice laboral
    extra_max: int
    extra_cost: int


@dataclass
class CMat:
    idx: int
    id: str
    scale: int
    lots: list[tuple[int, int]]  # (w disponible, cantidad escalada)
    lot_ids: list[str]


@dataclass
class CompiledProblem:
    project: Project
    cal: WorkCalendar
    acts: list[CAct]
    edges: list[CEdge]
    res: list[CRes]
    mats: list[CMat]
    cut_c: int
    cut_w: int
    budget_limit: int | None
    committed: int
    warnings: list[str]
    index: dict[str, int]

    def topological_order(self) -> list[int]:
        indeg = [0] * len(self.acts)
        for e in self.edges:
            indeg[e.j] += 1
        ready = [a.idx for a in self.acts if indeg[a.idx] == 0]
        order = []
        import heapq
        heapq.heapify(ready)
        while ready:
            i = heapq.heappop(ready)
            order.append(i)
            for ei in self.acts[i].succs:
                j = self.edges[ei].j
                indeg[j] -= 1
                if indeg[j] == 0:
                    heapq.heappush(ready, j)
        if len(order) != len(self.acts):
            raise InvalidInputError("la red de precedencias contiene ciclos")
        return order


def _lot_available_h(project: Project, lot) -> int | None:
    if lot.status in (LotStatus.REJECTED, LotStatus.HELD):
        return None
    mat = project.material(lot.material_id)
    missing = [c for c in mat.certificates_required if c not in lot.certificates_provided]
    if missing or lot.status == LotStatus.PENDING_CERTIFICATION:
        if lot.certificate_expected_h is None:
            return None  # BLOCKED: sin certificado ni fecha comprometida
        return max(lot.expected_arrival_h, lot.certificate_expected_h)
    return lot.expected_arrival_h


def lot_available_h(project: Project, lot) -> int | None:
    """Instante en que el lote queda disponible para uso (None = no disponible)."""
    return _lot_available_h(project, lot)


def compile_project(project: Project) -> CompiledProblem:
    cal = WorkCalendar(project.calendar, project.start)
    warnings: list[str] = []
    index = {a.id: i for i, a in enumerate(project.activities)}
    r_index = {r.id: i for i, r in enumerate(project.resources)}
    m_index = {m.id: i for i, m in enumerate(project.materials)}
    cut_c = project.status_h
    cut_w = cal.W(cut_c)

    acts: list[CAct] = []
    for i, a in enumerate(project.activities):
        labor = a.time_basis == TimeBasis.LABOR
        modes: list[CMode] = []
        fixed_mode_id = a.actual_mode_id if a.status != ActivityStatus.PLANNED else None
        for m in a.modes:
            if not m.enabled and m.id != fixed_mode_id:
                continue
            d = m.duration_h
            usages = []
            for ru in m.resources:
                dur = ru.duration_h if ru.duration_h is not None else d - ru.offset_h
                if ru.offset_h + dur > d:
                    raise InvalidInputError(f"{a.id}/{m.id}: uso de {ru.resource_id} excede la duracion")
                if dur > 0:
                    usages.append(CUsage(r_index[ru.resource_id], ru.quantity, ru.offset_h, dur))
            mats = []
            for mu in m.materials:
                if not labor:
                    raise InvalidInputError(f"actividad fisica {a.id} no puede consumir materiales")
                mat = project.material(mu.material_id)
                if mat.track_inventory:
                    mats.append((m_index[mu.material_id], int(round(mu.quantity * mat.quantity_scale))))
            modes.append(CMode(len(modes), m.id, d, usages, mats, m.incremental_cost_clp, None,
                               m.missing_evidence))
        if not modes:
            raise InvalidInputError(f"actividad {a.id} no tiene modos habilitados")
        if labor and any(m.duration == 0 for m in modes):
            raise InvalidInputError(f"actividad laboral {a.id} con duracion 0: modelar como hito fisico")
        if labor and not a.divisible and not cal.is_continuous:
            maxw = max(cal.window_lengths)
            for m in modes:
                if m.duration > maxw:
                    raise InvalidInputError(
                        f"{a.id}/{m.id}: actividad indivisible de {m.duration} h no cabe en ventana de {maxw} h")
        release = a.release_h or 0
        acts.append(CAct(i, a.id, labor, a.divisible, modes, release, a.deadline_h, a.stability_weight))

    # acoplamientos de modos
    for i, a in enumerate(project.activities):
        ca = acts[i]
        for cm in ca.modes:
            m = a.mode(cm.id)
            if m.coupled_to is None:
                continue
            j = index[m.coupled_to.activity_id]
            targets = [k.k for k in acts[j].modes if k.id in m.coupled_to.mode_ids]
            cm.coupled = (j, targets)
        coupled = [cm for cm in ca.modes if cm.coupled is not None]
        if coupled:
            if len(coupled) != len(ca.modes):
                raise InvalidInputError(f"{a.id}: todos los modos deben estar acoplados o ninguno")
            tgt = {cm.coupled[0] for cm in coupled}
            if len(tgt) != 1:
                raise InvalidInputError(f"{a.id}: modos acoplados a actividades distintas")
            j = tgt.pop()
            covered = [k for cm in coupled for k in cm.coupled[1]]
            if sorted(covered) != sorted(set(covered)) or set(covered) != {k.k for k in acts[j].modes}:
                raise InvalidInputError(
                    f"{a.id}: el acoplamiento debe particionar los modos habilitados de {acts[j].id}")
            # modos acoplados sin objetivo habilitado se descartan
            ca.modes = [cm for cm in ca.modes if cm.coupled[1]]
            for k, cm in enumerate(ca.modes):
                cm.k = k

    # estado de avance (replanificacion)
    for i, a in enumerate(project.activities):
        ca = acts[i]
        if a.status == ActivityStatus.PLANNED:
            continue
        mk = 0
        if a.actual_mode_id is not None:
            mk = next((m.k for m in ca.modes if m.id == a.actual_mode_id), None)
            if mk is None:
                raise InvalidInputError(f"{a.id}: modo real {a.actual_mode_id} desconocido")
        cm = ca.modes[mk]
        s = a.actual_start_h
        if a.status == ActivityStatus.COMPLETED:
            e = a.actual_end_h
            ca.fixed = CFixed(mk, s, e, cal.W(s) if ca.labor else None,
                              cal.W(e) if ca.labor else None, True, None,
                              cm.duration)
        else:  # IN_PROGRESS
            if s > cut_c:
                raise InvalidInputError(f"{a.id}: inicio real posterior al corte")
            if ca.labor:
                rem = max(0, math.ceil((1 - a.progress) * cm.duration - 1e-9))
                ws = cal.W(s)
                we = cut_w + rem if rem > 0 else max(cut_w, ws + 1)
                ce = cal.T_end(we)
                ca.fixed = CFixed(mk, s, ce, ws, we, False, cut_w, cm.duration - rem, rem,
                                  resumable=a.interruptible and rem > 0)
            else:
                ca.fixed = CFixed(mk, s, s + cm.duration, None, None, False, None)

    edges: list[CEdge] = []
    for p in project.precedences:
        i, j = index[p.pred], index[p.succ]
        ai, aj = acts[i], acts[j]
        calendar_space = (p.lag_basis == LagBasis.CALENDAR) or not (ai.labor and aj.labor)
        if not (ai.labor and aj.labor) and p.lag_basis == LagBasis.WORKING and (p.lag_h or p.mode_lags_h):
            warnings.append(f"{p.pred}->{p.succ}: desfase laboral con extremo fisico; se interpreta en horas calendario")
        mode_lags = {}
        for mid, lag in p.mode_lags_h.items():
            for cm in ai.modes:
                if cm.id == mid:
                    mode_lags[cm.k] = lag
        e = CEdge(i, j, p.type, p.lag_h, mode_lags, calendar_space)
        ai.succs.append(len(edges))
        aj.preds.append(len(edges))
        edges.append(e)

    res: list[CRes] = []
    for k, r in enumerate(project.resources):
        tramos = []
        for u in r.unavailability:
            a_, b_ = max(cal.W(u.start_h), 0), cal.W(u.end_h)
            if b_ > a_:
                tramos.append((a_, b_, u.units))
        un = merge_unavailability(tramos, r.capacity + r.extra_units_max)
        res.append(CRes(k, r.id, r.capacity, un, r.extra_units_max, r.extra_unit_fixed_cost_clp))

    mats: list[CMat] = []
    for k, m in enumerate(project.materials):
        lots, ids = [], []
        for lot in project.lots:
            if lot.material_id != m.id:
                continue
            av = _lot_available_h(project, lot)
            if av is None:
                warnings.append(f"lote {lot.id} no disponible (estado/certificacion)")
                continue
            lots.append((cal.W(av), int(round(lot.quantity * m.quantity_scale))))
            ids.append(lot.id)
        mats.append(CMat(k, m.id, m.quantity_scale, lots, ids))

    cp = CompiledProblem(project, cal, acts, edges, res, mats, cut_c, cut_w,
                         project.budget.limit_clp, project.budget.committed_clp, warnings, index)
    cp.topological_order()  # valida aciclicidad
    return cp


# ----------------------------------------------------------------------- helpers temporales
def merge_unavailability(tramos: list[tuple[int, int, int]], limit: int) -> list[tuple[int, int, int]]:
    """Une indisponibilidades de un recurso en tramos sin solape, con unidades <= limit.

    Dos eventos sobre la misma grua (mantencion y viento) no bloquean dos gruas: en cada hora
    las unidades indisponibles son la suma, tope la capacidad. Sin el tope, el cumulativo de
    CP-SAT queda infactible aunque ninguna actividad use el recurso en esas horas.
    """
    marcas: dict[int, int] = {}
    for a, b, u in tramos:
        if b > a and u > 0:
            marcas[a] = marcas.get(a, 0) + u
            marcas[b] = marcas.get(b, 0) - u
    out: list[tuple[int, int, int]] = []
    nivel, previo = 0, None
    for t in sorted(marcas):
        if previo is not None and nivel > 0 and t > previo:
            u = min(nivel, limit)
            if out and out[-1][1] == previo and out[-1][2] == u:
                out[-1] = (out[-1][0], t, u)
            else:
                out.append((previo, t, u))
        nivel += marcas[t]
        previo = t
    return out


def min_ws_for_calendar_start(cal: WorkCalendar, x: int) -> int:
    """Menor ws con T_start(ws) >= x."""
    return cal.W(max(x, 0)) if x > 0 else 0


def min_we_for_calendar_end(cal: WorkCalendar, x: int) -> int:
    """Menor we>=1 con T_end(we) >= x."""
    if x <= 1:
        return 1
    return cal.W(x - 1) + 1
