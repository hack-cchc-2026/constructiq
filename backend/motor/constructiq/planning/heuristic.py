"""Heuristica de generacion serial de programas (Serial Schedule Generation Scheme).

Procedimiento por iteracion:
 1. actividades elegibles = predecesoras (y objetivo de acoplamiento) ya programadas;
 2. seleccion por regla de prioridad reproducible (desempate con semilla fija);
 3. inicio factible mas temprano considerando precedencias (con desfases dependientes
    del modo), calendario (divisible/indivisible), recursos (usos parciales),
    materiales (inventario con conservacion de masa) y fecha de corte;
 4. reserva de recursos y actualizacion del estado.

Labor en indice laboral (``w``); procesos fisicos en tiempo calendario.
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field

import numpy as np

from constructiq.domain.models import (
    PrecedenceType,
    Schedule,
    ScheduledActivity,
    SolverStatus,
)
from constructiq.planning.compiled import (
    CAct,
    CMode,
    CUsage,
    CompiledProblem,
    min_we_for_calendar_end,
    min_ws_for_calendar_start,
)

RULES = ("EST", "SPT", "MIN_SLACK", "MOST_SUCCESSORS", "LONGEST_PATH", "LOGISTIC", "RANDOM")


@dataclass
class Placement:
    mode_k: int
    cs: int
    ce: int
    ws: int | None = None
    we: int | None = None
    resume_w: int | None = None  # reanudacion del trabajo restante (actividades iniciadas)


@dataclass
class HeuristicResult:
    placements: dict[int, Placement]
    extra_units: dict[int, int]
    makespan: int
    cost: int
    rule: str
    seed: int
    feasible: bool
    issues: list[str] = field(default_factory=list)
    elapsed_s: float = 0.0


class _Profile:
    """Capacidad libre por hora laboral para un recurso (crece dinamicamente)."""

    def __init__(self, cap: int, unavail: list[tuple[int, int, int]], horizon: int):
        self.cap = cap
        self.unavail = unavail
        self.free = np.zeros(0, dtype=np.int64)
        self._grow(horizon)

    def _grow(self, n: int):
        old = len(self.free)
        if n <= old:
            return
        n = max(n, 2 * old)
        add = np.full(n - old, self.cap, dtype=np.int64)
        for a, b, u in self.unavail:
            lo, hi = max(a, old), min(b, n)
            if hi > lo:
                add[lo - old:hi - old] -= u
        self.free = np.concatenate([self.free, add])

    def ensure(self, n: int):
        if n > len(self.free):
            self._grow(n)

    def reserve(self, a: int, b: int, q: int):
        self.ensure(b)
        self.free[a:b] -= q


class _Reservoir:
    def __init__(self, lots: list[tuple[int, int]]):
        self.events: list[tuple[int, int]] = sorted(lots)

    def earliest(self, w_from: int, q: int) -> int | None:
        """Menor w>=w_from tal que consumir q en w mantiene nivel >= 0 en todo instante."""
        ev = sorted(self.events)
        times = sorted({t for t, _ in ev} | {w_from})
        level_at = {}
        lvl = 0
        idx = 0
        for t in times:
            while idx < len(ev) and ev[idx][0] <= t:
                lvl += ev[idx][1]
                idx += 1
            level_at[t] = lvl
        # suffix min
        suffix = {}
        cur = None
        for t in reversed(times):
            cur = level_at[t] if cur is None else min(cur, level_at[t])
            suffix[t] = cur
        for t in times:
            if t >= w_from and suffix[t] >= q:
                return t
        return None

    def consume(self, w: int, q: int):
        self.events.append((w, -q))


def _priority_values(cp: CompiledProblem, rule: str, rng: random.Random) -> list[float]:
    """Valor estatico (menor = mas prioritario)."""
    n = len(cp.acts)
    from constructiq.planning.critical_path import cpm_approx
    es, ls, tail = cpm_approx(cp)
    if rule == "SPT":
        return [min(m.duration for m in a.modes) for a in cp.acts]
    if rule == "MIN_SLACK":
        return [ls[i] - es[i] for i in range(n)]
    if rule == "MOST_SUCCESSORS":
        succ_count = _transitive_succ_counts(cp)
        return [-c for c in succ_count]
    if rule == "LONGEST_PATH":
        return [-t for t in tail]
    if rule == "LOGISTIC":
        # criticidad logistica: inicio temprano incluyendo llegada de materiales,
        # desempatando a favor de actividades que dependen de materiales
        return [es[a.idx] - 0.5 * (1 if any(m.mats for m in a.modes) else 0) for a in cp.acts]
    if rule == "RANDOM":
        return [rng.random() for _ in range(n)]
    return [0.0] * n  # EST: dinamico


def _transitive_succ_counts(cp: CompiledProblem) -> list[int]:
    order = cp.topological_order()
    n = len(cp.acts)
    # aproximacion barata: suma de sucesores directos acumulada (cota superior); exacto con bitsets
    bits = [0] * n
    for i in reversed(order):
        b = 0
        for ei in cp.acts[i].succs:
            j = cp.edges[ei].j
            b |= (1 << j) | bits[j]
        bits[i] = b
    return [b.bit_count() for b in bits]


class SerialScheduler:
    def __init__(self, cp: CompiledProblem, mode_policy: str = "cheapest",
                 extra_units: dict[int, int] | None = None, ignore_resources: bool = False,
                 ignore_materials: bool = False):
        self.cp = cp
        self.cal = cp.cal
        self.mode_policy = mode_policy
        self.extra = extra_units or {}
        self.ignore_resources = ignore_resources
        self.ignore_materials = ignore_materials

    # ---------------------------------------------------------------- bounds
    def _lb(self, a: CAct, m: CMode, pl: dict[int, Placement]) -> tuple[int, list[str]]:
        """Cota inferior de inicio (ws si labor, cs si fisica) por precedencias/fechas."""
        cal = self.cal
        cp = self.cp
        if a.labor:
            lb = max(cal.W(a.release_c) if a.release_c > 0 else 0, cp.cut_w)
        else:
            lb = max(a.release_c, cp.cut_c)
        for ei in a.preds:
            e = cp.edges[ei]
            p = pl[e.i]
            lag = e.lag_for(p.mode_k)
            d = m.duration
            if e.calendar:
                if e.type == PrecedenceType.FS:
                    x_start, x_end = p.ce + lag, None
                elif e.type == PrecedenceType.SS:
                    x_start, x_end = p.cs + lag, None
                elif e.type == PrecedenceType.FF:
                    x_start, x_end = None, p.ce + lag
                else:
                    x_start, x_end = None, p.cs + lag
                if a.labor:
                    if x_start is not None:
                        lb = max(lb, min_ws_for_calendar_start(cal, x_start))
                    else:
                        lb = max(lb, min_we_for_calendar_end(cal, x_end) - d)
                else:
                    lb = max(lb, x_start if x_start is not None else x_end - d)
            else:  # ambas laborales, indice laboral
                if e.type == PrecedenceType.FS:
                    lb = max(lb, p.we + lag)
                elif e.type == PrecedenceType.SS:
                    lb = max(lb, p.ws + lag)
                elif e.type == PrecedenceType.FF:
                    lb = max(lb, p.we + lag - d)
                else:
                    lb = max(lb, p.ws + lag - d)
        return lb, []

    # ---------------------------------------------------------------- placement
    def _earliest_labor(self, a: CAct, m: CMode, lb: int, profiles, reservoirs) -> int:
        cal = self.cal
        allowed = None
        if not a.divisible and not cal.is_continuous and m.duration > 1:
            allowed = np.zeros(cal.P, dtype=bool)
            allowed[cal.allowed_start_residues(m.duration)] = True
        # material: inicio minimo
        if not self.ignore_materials:
            for mk, q in m.mats:
                w = reservoirs[mk].earliest(lb, q)
                if w is None:
                    raise _Blocked(f"{a.id}: material {self.cp.mats[mk].id} insuficiente")
                lb = max(lb, w)
        window = max(512, 4 * m.duration)
        start = lb
        for _ in range(200):
            n = window
            ok = np.ones(n, dtype=bool)
            if not self.ignore_resources:
                for u in m.usages:
                    prof = profiles[u.r]
                    lo = start + u.offset
                    prof.ensure(lo + n + u.dur + 1)
                    bad = (prof.free[lo:lo + n + u.dur] < u.qty).astype(np.int64)
                    c = np.concatenate([[0], np.cumsum(bad)])
                    # ventana [x, x+dur) sin conflicto
                    win_bad = c[u.dur:u.dur + n] - c[0:n]
                    ok &= win_bad == 0
            if allowed is not None:
                res = (np.arange(start, start + n) + cal.w0) % cal.P
                ok &= allowed[res]
            hits = np.flatnonzero(ok)
            if len(hits):
                return start + int(hits[0])
            start += n
            window *= 2
        raise _Blocked(f"{a.id}: no se encontro ventana de recursos")

    def _commit(self, a: CAct, m: CMode, ws: int, profiles, reservoirs):
        if not self.ignore_resources:
            for u in m.usages:
                profiles[u.r].reserve(ws + u.offset, ws + u.offset + u.dur, u.qty)
        if not self.ignore_materials:
            for mk, q in m.mats:
                reservoirs[mk].consume(ws, q)

    def _place_fixed(self, a: CAct, profiles, reservoirs) -> Placement:
        f = a.fixed
        m = a.modes[f.mode_k]
        if a.labor and not f.completed and f.resumable:
            # trabajo restante como bloque que puede reanudarse despues del corte
            usages = []
            for u in m.usages:
                lo, hi = max(u.offset, f.done_h), u.offset + u.dur
                if hi > lo:
                    usages.append(CUsage(u.r, u.qty, lo - f.done_h, hi - lo))
            rest = CMode(m.k, m.id, f.rem, usages, [], 0, None, [])
            r = self._earliest_labor(a, rest, f.res_from_w, profiles, reservoirs) if not self.ignore_resources \
                else f.res_from_w
            if not self.ignore_resources:
                for u in usages:
                    profiles[u.r].reserve(r + u.offset, r + u.offset + u.dur, u.qty)
            if not self.ignore_materials:
                for mk, q in m.mats:
                    reservoirs[mk].consume(f.ws, q)
            return Placement(f.mode_k, f.cs, self.cal.T_end(r + f.rem), f.ws, r + f.rem, r)
        if a.labor and not f.completed and not self.ignore_resources:
            # recursos desde el corte hasta el termino, solo usos que caen en lo restante
            for u in m.usages:
                ua, ub = u.offset, u.offset + u.dur
                lo, hi = max(ua, f.done_h), ub
                if hi > lo:
                    s = f.res_from_w + (lo - f.done_h)
                    profiles[u.r].reserve(s, s + (hi - lo), u.qty)
        if a.labor and not self.ignore_materials:
            for mk, q in m.mats:
                reservoirs[mk].consume(f.ws, q)
        return Placement(f.mode_k, f.cs, f.ce, f.ws, f.we, f.res_from_w if not f.completed else None)

    def _mode_candidates(self, a: CAct, pl: dict[int, Placement]) -> list[CMode]:
        if a.modes[0].coupled is not None:
            j, _ = a.modes[0].coupled
            kj = pl[j].mode_k
            return [m for m in a.modes if kj in m.coupled[1]]
        if len(a.modes) == 1 or self.mode_policy == "first":
            return [a.modes[0]]
        if self.mode_policy == "cheapest":
            cmin = min(m.cost for m in a.modes)
            return [m for m in a.modes if m.cost == cmin]
        return list(a.modes)  # "fastest": se evaluan todos

    def _downstream(self, a: CAct, m: CMode) -> int:
        """Efecto aguas abajo del modo (desfases dependientes del modo y duraciones acopladas)."""
        extra = 0
        for ei in a.succs:
            e = self.cp.edges[ei]
            if e.mode_lags:
                extra = max(extra, e.lag_for(m.k))
        for b in self.cp.acts:
            if b.modes and b.modes[0].coupled is not None and b.modes[0].coupled[0] == a.idx:
                for bm in b.modes:
                    if m.k in bm.coupled[1]:
                        extra = max(extra, bm.duration)
        return extra

    def run(self, order_fn, rule: str = "", seed: int = 0, monotone_order: list[int] | None = None,
            min_start_c: dict[int, int] | None = None,
            order_groups: list[list[int]] | None = None) -> HeuristicResult:
        """``min_start_c``: inicio minimo (hora calendario) por actividad; el pasivo lo usa para no
        adelantar nada respecto del programa vigente.

        ``order_groups``: listas de actividades en el orden de inicio que se debe conservar (el pasivo
        pasa una por recurso o material compartido). Una actividad no inicia antes que las que la
        preceden en su grupo y ya estan programadas: nadie adelanta a otra en un recurso compartido."""
        t0 = time.perf_counter()
        cp = self.cp
        horizon = max(1024, cp.cut_w + 2 * sum(max(m.duration for m in a.modes) for a in cp.acts if a.labor))
        profiles = [_Profile(r.cap + self.extra.get(r.idx, 0), r.unavail, min(horizon, 1 << 16)) for r in cp.res]
        reservoirs = [_Reservoir(m.lots) for m in cp.mats]
        pl: dict[int, Placement] = {}
        issues: list[str] = []
        # fijas primero
        for a in cp.acts:
            if a.fixed is not None:
                pl[a.idx] = self._place_fixed(a, profiles, reservoirs)
        n = len(cp.acts)
        remaining_preds = [0] * n
        for e in cp.edges:
            remaining_preds[e.j] += 1
        coupling_target = {a.idx: a.modes[0].coupled[0] for a in cp.acts if a.modes[0].coupled}
        scheduled = set(pl)
        for i in scheduled:
            for ei in cp.acts[i].succs:
                remaining_preds[cp.edges[ei].j] -= 1
        last_cs = cp.cut_c
        feasible = True

        def eligible(i):
            if i in scheduled or remaining_preds[i] > 0:
                return False
            t = coupling_target.get(i)
            return t is None or t in scheduled

        previas: dict[int, list[int]] = {}
        for g in order_groups or []:
            for k, i in enumerate(g):
                if k:
                    previas.setdefault(i, []).extend(g[:k])

        pending = [i for i in range(n) if i not in scheduled]
        while pending:
            if monotone_order is not None:
                cand = [i for i in monotone_order if i not in scheduled and eligible(i)][:1]
            else:
                cand = [i for i in pending if eligible(i)]
            if not cand:
                issues.append("no hay actividades elegibles (acoplamiento/ciclo)")
                feasible = False
                break
            i = order_fn(cand, pl, self)
            a = cp.acts[i]
            best = None
            try:
                for m in self._mode_candidates(a, pl):
                    lb, _ = self._lb(a, m, pl)
                    if monotone_order is not None:
                        lb = max(lb, min_ws_for_calendar_start(self.cal, last_cs) if a.labor else last_cs)
                    if min_start_c is not None and i in min_start_c:
                        ms = min_start_c[i]
                        lb = max(lb, min_ws_for_calendar_start(self.cal, ms) if a.labor else ms)
                    if i in previas:
                        ms = max((pl[j].cs for j in previas[i] if j in pl), default=None)
                        if ms is not None:
                            lb = max(lb, min_ws_for_calendar_start(self.cal, ms) if a.labor else ms)
                    if a.labor:
                        ws = self._earliest_labor(a, m, lb, profiles, reservoirs)
                        we = ws + m.duration
                        cand_pl = Placement(m.k, self.cal.T_start(ws), self.cal.T_end(we), ws, we)
                    else:
                        cand_pl = Placement(m.k, lb, lb + m.duration)
                    score = (cand_pl.ce + self._downstream(a, m), m.cost) if self.mode_policy == "fastest" \
                        else (cand_pl.ce, m.cost)
                    if best is None or score < best[0]:
                        best = (score, m, cand_pl)
            except _Blocked as exc:
                issues.append(str(exc))
                feasible = False
                break
            _, m, p = best
            if a.labor:
                self._commit(a, m, p.ws, profiles, reservoirs)
            pl[i] = p
            last_cs = max(last_cs, p.cs) if monotone_order is not None else last_cs
            scheduled.add(i)
            pending.remove(i)
            for ei in a.succs:
                remaining_preds[cp.edges[ei].j] -= 1

        makespan = max((p.ce for p in pl.values()), default=0)
        cost = sum(cp.acts[i].modes[p.mode_k].cost for i, p in pl.items())
        cost += sum(cp.res[r].extra_cost * u for r, u in self.extra.items())
        for i, p in pl.items():
            dl = cp.acts[i].deadline_c
            if dl is not None and p.ce > dl:
                issues.append(f"{cp.acts[i].id}: termina {p.ce} > plazo {dl}")
        return HeuristicResult(pl, dict(self.extra), makespan, cost, rule, seed, feasible and len(pl) == n,
                               issues, time.perf_counter() - t0)


class _Blocked(Exception):
    pass


def _make_order_fn(cp: CompiledProblem, rule: str, seed: int):
    rng = random.Random(seed)
    static = _priority_values(cp, rule, rng)
    tieb = [rng.random() for _ in cp.acts]

    if rule == "EST":
        def fn(cand, pl, sch: SerialScheduler):
            best = None
            for i in cand:
                a = cp.acts[i]
                m0 = sch._mode_candidates(a, pl)[0]
                lb, _ = sch._lb(a, m0, pl)
                c = sch.cal.T_start(lb) if a.labor else lb
                key = (c, tieb[i])
                if best is None or key < best[0]:
                    best = (key, i)
            return best[1]
        return fn

    def fn(cand, pl, sch):
        return min(cand, key=lambda i: (static[i], tieb[i], i))
    return fn


def run_heuristic(cp: CompiledProblem, rule: str = "LONGEST_PATH", seed: int = 0,
                  mode_policy: str = "cheapest", extra_units: dict[int, int] | None = None) -> HeuristicResult:
    sch = SerialScheduler(cp, mode_policy=mode_policy, extra_units=extra_units)
    return sch.run(_make_order_fn(cp, rule, seed), rule, seed)


def run_portfolio(cp: CompiledProblem, n_orders: int = 16, base_seed: int = 0,
                  mode_policies: tuple[str, ...] = ("cheapest",),
                  extra_units: dict[int, int] | None = None,
                  time_budget_s: float | None = None) -> list[HeuristicResult]:
    """Hasta ``n_orders`` ordenes: reglas deterministas + desempates aleatorios con semilla fija."""
    t0 = time.perf_counter()
    plan = []
    for pol in mode_policies:
        for r in RULES:
            plan.append((r, base_seed, pol))
    k = 1
    while len(plan) < n_orders * len(mode_policies):
        for pol in mode_policies:
            plan.append(("RANDOM" if k % 2 else "LONGEST_PATH", base_seed + k, pol))
        k += 1
    out = []
    for rule, seed, pol in plan[: n_orders * len(mode_policies)]:
        if time_budget_s is not None and time.perf_counter() - t0 > time_budget_s and out:
            break
        out.append(run_heuristic(cp, rule, seed, pol, extra_units))
    return out


def best_of(results: list[HeuristicResult]) -> HeuristicResult | None:
    feas = [r for r in results if r.feasible]
    if not feas:
        return None
    return min(feas, key=lambda r: (r.makespan, r.cost, r.rule, r.seed))


PASSIVE_ORDERS = ("serial", "por_recurso")


def passive_schedule(cp: CompiledProblem, reference: Schedule, order: str = "serial") -> HeuristicResult:
    """Programa pasivo: desplazamiento a la derecha del programa vigente.

    Ninguna actividad inicia antes que en el vigente y se conserva su modo. Se programan con
    prioridad por el inicio vigente; una actividad atrasada empuja solo a sus sucesoras y a quienes
    comparten recurso o material con ella, no a toda la obra. (Antes se exigian inicios no
    decrecientes en todo el proyecto: un dia de atraso de un lote desplazaba cientos de horas.)

    ``order``:
    - ``"serial"`` (por defecto): esquema serial con prioridad por el inicio vigente. Una actividad
      puede adelantar en un recurso compartido a otra atrasada, asi que NO es monotono: un atraso
      mayor puede dar un termino menor (HO-P6 12 pisos: 5 dias +168 h, 7 dias 0 h; ver
      docs/motor/monotonia_pasivo.md).
    - ``"por_recurso"``: ademas conserva el orden vigente de inicio en cada recurso y material
      compartido (``_orden_por_recurso``). Es monotono en las restricciones de inicio, pero acopla
      actividades por recursos de uso parcial como la grua.
    """
    if order not in PASSIVE_ORDERS:
        raise ValueError(f"orden pasivo desconocido: {order}")
    ref = reference.by_id()
    topo_pos = {i: k for k, i in enumerate(cp.topological_order())}
    politica = order
    order = sorted(range(len(cp.acts)),
                   key=lambda i: (ref[cp.acts[i].id].start_h if cp.acts[i].id in ref else 10**12, topo_pos[i]))
    ref_modes = {}
    for a in cp.acts:
        if a.id in ref:
            mk = next((m.k for m in a.modes if m.id == ref[a.id].mode_id), None)
            if mk is not None:
                ref_modes[a.idx] = mk

    class _RefModeScheduler(SerialScheduler):
        def _mode_candidates(self, a, pl):
            base = super()._mode_candidates(a, pl)
            if a.idx in ref_modes:
                keep = [m for m in base if m.k == ref_modes[a.idx]]
                return keep or base
            return base

    extra = {}
    for rid, u in reference.extra_units.items():
        for r in cp.res:
            if r.id == rid:
                extra[r.idx] = u
    sch = _RefModeScheduler(cp, mode_policy="all", extra_units=extra)

    pos = {i: k for k, i in enumerate(order)}
    min_start = {a.idx: ref[a.id].start_h for a in cp.acts if a.id in ref}

    def fn(cand, pl, s):
        return min(cand, key=pos.__getitem__)
    grupos = _orden_por_recurso(cp, ref_modes, order) if politica == "por_recurso" else None
    return sch.run(fn, "PASSIVE", 0, min_start_c=min_start, order_groups=grupos)


def _orden_por_recurso(cp: CompiledProblem, ref_modes: dict[int, int], order: list[int]) -> list[list[int]]:
    """Orden vigente de inicio en cada recurso y material compartido, para el pasivo.

    Mantener el orden vigente significa que una actividad atrasada no es adelantada por otra que en
    el programa vigente iniciaba despues y usa su mismo recurso o material: eso ya es reprogramar.
    Con este orden el termino pasivo no puede bajar cuando una restriccion de inicio sube.
    """
    por_r: dict[int, list[int]] = {}
    por_m: dict[int, list[int]] = {}
    for i in order:
        a = cp.acts[i]
        k = ref_modes.get(i)
        if k is None:
            continue
        m = next((x for x in a.modes if x.k == k), None)
        if m is None:
            continue
        for u in m.usages:
            if u.qty > 0:
                por_r.setdefault(u.r, []).append(i)
        for mi, q in m.mats:
            if q > 0:
                por_m.setdefault(mi, []).append(i)
    return [g for g in (*por_r.values(), *por_m.values()) if len(g) > 1]


def to_schedule(cp: CompiledProblem, res: HeuristicResult, method: str) -> Schedule:
    acts = []
    for i, p in sorted(res.placements.items()):
        a = cp.acts[i]
        acts.append(ScheduledActivity(activity_id=a.id, mode_id=a.modes[p.mode_k].id,
                                      start_h=p.cs, end_h=p.ce, fixed=a.fixed is not None,
                                      resume_h=cp.cal.T_start(p.resume_w) if p.resume_w is not None else None))
    return Schedule(project_id=cp.project.id, project_version=cp.project.version, method=method,
                    activities=acts, extra_units={cp.res[r].id: u for r, u in res.extra_units.items() if u},
                    makespan_h=res.makespan, cost_clp=res.cost,
                    solver_status=SolverStatus.HEURISTIC if res.feasible else SolverStatus.UNKNOWN,
                    solve_time_s=res.elapsed_s, seed=res.seed,
                    metrics={"rule": res.rule, "issues": res.issues[:20]})
