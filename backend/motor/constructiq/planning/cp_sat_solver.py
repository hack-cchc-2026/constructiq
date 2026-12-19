"""Formulacion MRCPSP con calendarios en Google OR-Tools CP-SAT.

Variables
- Labor:  ws_i, we_i (indice laboral), x_im (modo). Intervalos opcionales por modo y por
  uso de recurso (usos parciales, p.ej. izaje con grua), recursos acumulativos.
- Calendario: cs_i, ce_i. Para labor se enlazan exactamente con el calendario semanal:
      ws_i + w0 = P*q_i + r_i,   cs_i = 168*q_i + Ts[r_i] - phase   (AddElement de largo P)
  (idem para ce_i con we_i - 1). Fisicas: ce_i = cs_i + sum_m x_im d_im.
- Indivisibles: r_i restringido a residuos admisibles (cabe en una ventana).
- Materiales: AddReservoirConstraintWithActive (I_t >= 0) con lotes liberados y consumos.
- Recursos adicionales: y_r entero, capacidad = K_r + y_r, costo fijo cobrado una vez.

Objetivos lexicograficos (configurables): plazo, costo, perturbacion (D = sum w|ws-ws_ref|).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from ortools.sat.python import cp_model

from constructiq.domain.models import (
    PrecedenceType,
    Schedule,
    ScheduledActivity,
    SolverStatus,
)
from constructiq.planning.calendar import WEEK_H
from constructiq.planning.compiled import CompiledProblem
from constructiq.planning.critical_path import makespan_lower_bound
from constructiq.planning.heuristic import HeuristicResult

INT_SAFE = 2**53  # cota conservadora para coeficientes/objetivos (evitar desbordes)


@dataclass
class SolveConfig:
    time_limit_s: float = 30.0
    objectives: tuple[str, ...] = ("makespan", "cost", "disruption")
    workers: int = 8
    seed: int = 0
    budget_limit: int | None = None  # sobrescribe el del proyecto (restriccion epsilon)
    max_makespan: int | None = None  # restriccion epsilon de plazo
    max_disruption: int | None = None
    reference: Schedule | None = None  # programa vigente (para D)
    hint: HeuristicResult | None = None
    use_hint_as_upper_bound: bool = True
    # Pista parcial (p.ej. la linea base aprobada en las actividades no afectadas). Puede ser
    # infactible en el escenario: solo orienta la busqueda, nunca acota el plazo ni el horizonte.
    partial_hint: HeuristicResult | None = None
    allow_extra_units: bool = True
    phase_time_split: tuple[float, ...] | None = None
    log: bool = False
    extra_constraints: object = None  # callable(_Model): restricciones adicionales (LNS)
    stop_after_first_solution: bool = False
    probing_level: int | None = None  # None: automatico segun tamano
    large_model_acts: int = 200
    # reproducibilidad: limite en tiempo determinista de CP-SAT (independiente de la carga de la
    # maquina) y busqueda intercalada; None = limite por reloj (mas rapido, no reproducible)
    deterministic_time: float | None = None
    # Plazo absoluto (time.perf_counter()) compartido con quien llama. El solve termina, pista
    # incluida, antes de min(t0 + time_limit_s, deadline); ninguna fase se alarga por el minimo.
    deadline: float | None = None
    # Tope para completar la pista parcial (_complete_hint). None: 10 % del presupuesto, max 1 s.
    # 0 desactiva el completado (la pista parcial se entrega tal cual a CP-SAT).
    hint_time_s: float | None = None
    # Perfil: tiempos por etapa y presolve (leido del log de CP-SAT; agrega costo de registro)
    profile: bool = False


@dataclass
class SolveResult:
    status: SolverStatus
    schedule: Schedule | None
    makespan: int | None
    cost: int | None
    disruption: int | None
    lower_bound: int | None
    gap: float | None
    phases: list[dict] = field(default_factory=list)
    elapsed_s: float = 0.0
    timings: dict = field(default_factory=dict)  # construccion, pista, presolve y fases, en s


# Por debajo de esto una fase no alcanza a hacer nada util: se omite en vez de exceder el plazo.
MIN_PHASE_S = 0.05
_SEARCH_START = re.compile(r"Starting search at ([0-9.]+)s")


class _Model:
    def __init__(self, cp: CompiledProblem, cfg: SolveConfig):
        self.cp = cp
        self.cfg = cfg
        self.m = cp_model.CpModel()
        self._build()

    # --------------------------------------------------------------------- build
    def _horizon(self) -> tuple[int, int]:
        cp = self.cp
        cal = cp.cal
        if self.cfg.hint is not None and self.cfg.hint.feasible:
            ub_c = self.cfg.hint.makespan
        else:
            tot = 0
            for a in cp.acts:
                d = max(m.duration for m in a.modes)
                tot += d if a.labor else 0
            phys = sum(max(m.duration for m in a.modes) for a in cp.acts if not a.labor)
            lagsum = sum(max(e.max_lag, 0) for e in cp.edges)
            unav = sum(b - a for r in cp.res for a, b, _ in r.unavail)
            rel = max([a.release_c for a in cp.acts] + [cp.cut_c]
                      + [cal.T_start(t) for m in cp.mats for t, _ in m.lots])
            ub_c = cal.T_end(cal.W(rel) + tot + unav + 1) + phys + lagsum + WEEK_H * 2
        if self.cfg.max_makespan is not None:
            ub_c = min(ub_c, self.cfg.max_makespan) if self.cfg.hint is not None else self.cfg.max_makespan
        ub_c = max(ub_c, max((a.fixed.ce for a in cp.acts if a.fixed), default=0))
        H_c = ub_c + WEEK_H  # holgura para variables auxiliares
        H_w = cal.W(H_c) + 1
        return H_c, H_w

    def _cal_from_w(self, wexpr, name: str, end: bool):
        """Devuelve var calendario = T_start(w) (end=False) o T_end(w) (end=True)."""
        cal = self.cp.cal
        m = self.m
        q = m.new_int_var(0, self.H_w // cal.P + 2, f"q_{name}")
        r = m.new_int_var(0, cal.P - 1, f"r_{name}")
        off = cal.w0 - (1 if end else 0)
        m.add(wexpr + off == cal.P * q + r)
        tab = cal.te_tab if end else cal.ts_tab
        h = m.new_int_var(0, WEEK_H, f"h_{name}")
        m.add_element(r, tab, h)
        c = m.new_int_var(0, self.H_c, f"c_{name}")
        m.add(c == WEEK_H * q + h - cal.phase)
        return c, r

    def _residue(self, wexpr, name: str):
        """r = (w + w0) mod P mediante descomposicion lineal (sin elemento)."""
        cal = self.cp.cal
        q = self.m.new_int_var(0, self.H_w // cal.P + 2, f"qr_{name}")
        r = self.m.new_int_var(0, cal.P - 1, f"rr_{name}")
        self.m.add(wexpr + cal.w0 == cal.P * q + r)
        return r

    def _calendar_needs(self) -> tuple[set[int], set[int]]:
        """Actividades laborales que requieren variables calendario de inicio / termino.

        Solo se crean donde una restriccion las usa (aristas en tiempo calendario, plazo
        total o fechas limite). Reduce el modelo sin cambiar su conjunto factible.
        """
        cp = self.cp
        need_s, need_e = set(), set()
        for e in cp.edges:
            if not e.calendar:
                continue
            if e.type == PrecedenceType.FS:
                need_e.add(e.i); need_s.add(e.j)
            elif e.type == PrecedenceType.SS:
                need_s.add(e.i); need_s.add(e.j)
            elif e.type == PrecedenceType.FF:
                need_e.add(e.i); need_e.add(e.j)
            else:
                need_s.add(e.i); need_e.add(e.j)
        for a in cp.acts:
            dominated_end = any(cp.edges[ei].type in (PrecedenceType.FS, PrecedenceType.FF)
                                and cp.edges[ei].min_lag >= 0 for ei in a.succs)
            if not dominated_end or a.deadline_c is not None:
                need_e.add(a.idx)
        return need_s, need_e

    def _build(self):
        cp, m, cal, cfg = self.cp, self.m, self.cp.cal, self.cfg
        self.H_c, self.H_w = self._horizon()
        n = len(cp.acts)
        self.ws, self.we, self.cs, self.ce, self.x = [None] * n, [None] * n, [None] * n, [None] * n, [None] * n
        self.resume: dict[int, object] = {}
        res_intervals = {r.idx: ([], []) for r in cp.res}
        reservoir = {mt.idx: ([], [], []) for mt in cp.mats}
        cost_terms = []
        need_s, need_e = self._calendar_needs()
        self.usage_iv: dict[int, list[tuple[int, int, object]]] = {}  # i -> [(modo, recurso, intervalo)]

        for a in cp.acts:
            i = a.idx
            f = a.fixed
            # literales de modo
            if f is not None:
                xs = [m.new_constant(1 if k == f.mode_k else 0) for k in range(len(a.modes))]
            elif len(a.modes) == 1:
                xs = [m.new_constant(1)]
            else:
                xs = [m.new_bool_var(f"x_{i}_{k}") for k in range(len(a.modes))]
                m.add_exactly_one(xs)
            self.x[i] = xs
            for k, md in enumerate(a.modes):
                if md.cost:
                    cost_terms.append(md.cost * xs[k])

            if a.labor:
                if f is not None:
                    ws = m.new_constant(f.ws)
                    cs = m.new_constant(f.cs)
                    if f.resumable:
                        rsm = m.new_int_var(f.res_from_w, self.H_w, f"resume_{i}")
                        self.resume[i] = rsm
                        we = m.new_int_var(f.res_from_w + f.rem, self.H_w + f.rem, f"we_{i}")
                        m.add(we == rsm + f.rem)
                        ce, _ = self._cal_from_w(we, f"e{i}", end=True)
                    else:
                        rsm = f.res_from_w
                        if not f.completed:
                            self.resume[i] = m.new_constant(f.res_from_w)
                        we = m.new_constant(f.we)
                        ce = m.new_constant(f.ce)
                    if not f.completed:
                        md = a.modes[f.mode_k]
                        for u in md.usages:
                            lo, hi = max(u.offset, f.done_h), u.offset + u.dur
                            if hi > lo:
                                s0 = rsm + (lo - f.done_h)
                                iv = m.new_fixed_size_interval_var(s0, hi - lo, f"fx_{i}_{u.r}_{u.offset}")
                                res_intervals[u.r][0].append(iv)
                                res_intervals[u.r][1].append(u.qty)
                        for mk, q in md.mats:
                            reservoir[mk][0].append(f.ws)
                            reservoir[mk][1].append(-q)
                            reservoir[mk][2].append(m.new_constant(1))
                else:
                    lo_w = max(cal.W(a.release_c) if a.release_c else 0, cp.cut_w)
                    dmin = min(md.duration for md in a.modes)
                    dmax = max(md.duration for md in a.modes)
                    ws = m.new_int_var(lo_w, self.H_w, f"ws_{i}")
                    we = m.new_int_var(lo_w + dmin, self.H_w + dmax, f"we_{i}")
                    for k, md in enumerate(a.modes):
                        if len(a.modes) == 1:
                            m.add(we == ws + md.duration)
                        else:
                            m.add(we == ws + md.duration).only_enforce_if(xs[k])
                        for u in md.usages:
                            if len(a.modes) == 1:
                                iv = m.new_fixed_size_interval_var(ws + u.offset, u.dur, f"iv_{i}_{k}_{u.r}_{u.offset}")
                            else:
                                iv = m.new_optional_fixed_size_interval_var(ws + u.offset, u.dur, xs[k],
                                                                            f"iv_{i}_{k}_{u.r}_{u.offset}")
                            self.usage_iv.setdefault(i, []).append((k, u.r, iv))
                            res_intervals[u.r][0].append(iv)
                            res_intervals[u.r][1].append(u.qty)
                        for mk, q in md.mats:
                            reservoir[mk][0].append(ws)
                            reservoir[mk][1].append(-q)
                            reservoir[mk][2].append(xs[k])
                    cs, r_s = self._cal_from_w(ws, f"s{i}", end=False) if i in need_s else (None, None)
                    ce = self._cal_from_w(we, f"e{i}", end=True)[0] if i in need_e else None
                    if not a.divisible and not cal.is_continuous:
                        if r_s is None:
                            r_s = self._residue(ws, f"s{i}")
                        for k, md in enumerate(a.modes):
                            if md.duration > 1:
                                allowed = cal.allowed_start_residues(md.duration)
                                m.add_allowed_assignments([r_s], [[v] for v in allowed]).only_enforce_if(xs[k])
                self.ws[i], self.we[i] = ws, we
            else:
                if f is not None:
                    cs, ce = m.new_constant(f.cs), m.new_constant(f.ce)
                else:
                    lo_c = max(a.release_c, cp.cut_c)
                    cs = m.new_int_var(lo_c, self.H_c, f"cs_{i}")
                    ce = m.new_int_var(lo_c, self.H_c + max(md.duration for md in a.modes), f"ce_{i}")
                    m.add(ce == cs + sum(md.duration * xs[k] for k, md in enumerate(a.modes)))
            self.cs[i], self.ce[i] = cs, ce
            if a.deadline_c is not None and f is None:
                m.add(ce <= a.deadline_c)

        # acoplamientos de modo
        for a in cp.acts:
            if a.fixed is not None:
                continue
            for k, md in enumerate(a.modes):
                if md.coupled is not None:
                    j, targets = md.coupled
                    m.add(self.x[a.idx][k] == sum(self.x[j][t] for t in targets))

        # precedencias
        for e in cp.edges:
            ai, aj = cp.acts[e.i], cp.acts[e.j]
            if ai.fixed is not None and aj.fixed is not None and not (ai.fixed.resumable or aj.fixed.resumable):
                continue
            if e.mode_lags:
                lag = sum(e.lag_for(k) * self.x[e.i][k] for k in range(len(ai.modes)))
            else:
                lag = e.lag
            if e.calendar:
                S_i, E_i, S_j, E_j = self.cs[e.i], self.ce[e.i], self.cs[e.j], self.ce[e.j]
            else:
                S_i, E_i, S_j, E_j = self.ws[e.i], self.we[e.i], self.ws[e.j], self.we[e.j]
            if e.type == PrecedenceType.FS:
                m.add(S_j >= E_i + lag)
            elif e.type == PrecedenceType.SS:
                m.add(S_j >= S_i + lag)
            elif e.type == PrecedenceType.FF:
                m.add(E_j >= E_i + lag)
            else:
                m.add(E_j >= S_i + lag)

        # recursos
        self.y = {}
        for r in cp.res:
            ivs, dem = res_intervals[r.idx]
            for (a_, b_, u) in r.unavail:
                if b_ > a_:
                    ivs.append(m.new_fixed_size_interval_var(a_, b_ - a_, f"un_{r.idx}_{a_}"))
                    dem.append(u)
            if not ivs:
                continue
            if r.extra_max > 0 and cfg.allow_extra_units:
                y = m.new_int_var(0, r.extra_max, f"y_{r.idx}")
                self.y[r.idx] = y
                if r.extra_cost:
                    cost_terms.append(r.extra_cost * y)
                cap = r.cap + y
            else:
                cap = r.cap
            if isinstance(cap, int) and cap == 1 and all(d == 1 for d in dem):
                m.add_no_overlap(ivs)
                continue
            m.add_cumulative(ivs, dem, cap)

        # materiales
        for mt in cp.mats:
            times, deltas, actives = reservoir[mt.idx]
            if not times:
                continue
            total_in = 0
            for (w, q) in mt.lots:
                times.append(w)
                deltas.append(q)
                actives.append(m.new_constant(1))
                total_in += q
            m.add_reservoir_constraint_with_active(times, deltas, actives, 0, max(total_in, 1))

        # objetivos
        self.makespan = m.new_int_var(0, self.H_c + 10 * WEEK_H, "Cmax")
        for a in cp.acts:
            if self.ce[a.idx] is not None:
                m.add(self.makespan >= self.ce[a.idx])
        self.cost = m.new_int_var(0, max(1, sum(max(md.cost for md in a.modes) for a in cp.acts)
                                         + sum(r.extra_cost * r.extra_max for r in cp.res)), "P")
        m.add(self.cost == sum(cost_terms) if cost_terms else self.cost == 0)
        limit = cfg.budget_limit if cfg.budget_limit is not None else cp.budget_limit
        if limit is not None:
            m.add(self.cost + cp.committed <= limit)
        if cfg.max_makespan is not None:
            m.add(self.makespan <= cfg.max_makespan)
        # perturbacion
        self.disruption = None
        if cfg.reference is not None:
            ref = cfg.reference.by_id()
            terms, dmax = [], 0
            for a in cp.acts:
                if a.fixed is not None or a.id not in ref or not a.labor or a.weight == 0:
                    continue
                ref_w = cal.W(ref[a.id].start_h)
                dev = m.new_int_var(0, self.H_w + ref_w, f"dev_{a.idx}")
                m.add_abs_equality(dev, self.ws[a.idx] - ref_w)
                terms.append(a.weight * dev)
                dmax += a.weight * (self.H_w + ref_w)
            self.Dmax = dmax
            self.disruption = m.new_int_var(0, max(dmax, 1), "D")
            m.add(self.disruption == sum(terms) if terms else self.disruption == 0)
            if cfg.max_disruption is not None:
                m.add(self.disruption <= cfg.max_disruption)
        if cfg.hint is not None and cfg.hint.feasible:
            self._add_hint(cfg.hint)
        elif cfg.partial_hint is not None:
            self._add_hint(cfg.partial_hint, upper_bound=False)
        if cfg.extra_constraints is not None:
            cfg.extra_constraints(self)

    def _add_hint(self, h: HeuristicResult, upper_bound: bool = True):
        m = self.m
        for i, p in h.placements.items():
            a = self.cp.acts[i]
            if a.fixed is not None:
                if i in self.resume and a.fixed.resumable and p.resume_w is not None:
                    m.add_hint(self.resume[i], p.resume_w)
                continue
            if a.labor:
                m.add_hint(self.ws[i], p.ws)
                m.add_hint(self.we[i], p.we)
            if self.cs[i] is not None:
                m.add_hint(self.cs[i], p.cs)
            if self.ce[i] is not None:
                m.add_hint(self.ce[i], p.ce)
            if len(a.modes) > 1:
                for k, x in enumerate(self.x[i]):
                    m.add_hint(x, 1 if k == p.mode_k else 0)
        for r, y in self.y.items():
            m.add_hint(y, h.extra_units.get(r, 0))
        limit = self.cfg.budget_limit if self.cfg.budget_limit is not None else self.cp.budget_limit
        budget_ok = limit is None or h.cost + self.cp.committed <= limit
        if upper_bound and h.feasible and self.cfg.use_hint_as_upper_bound and budget_ok:
            # la solucion heuristica pertenece al mismo dominio: cota superior valida del plazo
            m.add(self.makespan <= h.makespan)


def _status(code) -> SolverStatus:
    return {cp_model.OPTIMAL: SolverStatus.OPTIMAL, cp_model.FEASIBLE: SolverStatus.FEASIBLE,
            cp_model.INFEASIBLE: SolverStatus.INFEASIBLE, cp_model.MODEL_INVALID: SolverStatus.MODEL_INVALID
            }.get(code, SolverStatus.UNKNOWN)


def _all_vars(m: cp_model.CpModel):
    return [m.get_int_var_from_proto_index(i) for i in range(len(m.proto.variables))]


def _hint_full_solution(m: cp_model.CpModel, solver: cp_model.CpSolver) -> None:
    """Pista completa (todas las variables, auxiliares incluidas) desde la solucion actual."""
    m.clear_hints()
    for v in _all_vars(m):
        m.add_hint(v, solver.value(v))


def _complete_hint(m: cp_model.CpModel, workers: int, time_s: float = 10.0) -> bool:
    """Completa una pista parcial: resuelve una copia con las variables sugeridas fijas
    (solo propagacion) y usa la asignacion completa como pista. Devuelve True si lo logra."""
    if not m.proto.solution_hint.vars or time_s <= 0:
        return False
    m2 = m.clone()
    m2.clear_objective()
    sv = cp_model.CpSolver()
    sv.parameters.fix_variables_to_their_hinted_value = True
    sv.parameters.num_workers = max(1, min(workers, 8))
    sv.parameters.max_time_in_seconds = time_s
    if sv.solve(m2) not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return False
    m.clear_hints()
    vars2 = _all_vars(m2)
    for v, v2 in zip(_all_vars(m), vars2):
        m.add_hint(v, sv.value(v2))
    return True


def _phase_budgets(total: float, split: tuple[float, ...]) -> list[float]:
    """Parte un presupuesto segun ``split`` (normalizado). Usado tambien para el tiempo determinista."""
    tot = sum(split) or 1.0
    return [total * w / tot for w in split]


def solve(cp: CompiledProblem, cfg: SolveConfig | None = None) -> SolveResult:
    """Optimizacion lexicografica secuencial. Cada fase fija el valor alcanzado en la anterior.

    Presupuesto: un solo plazo monotonico ``fin = min(t0 + time_limit_s, deadline)``. La pista y
    cada fase usan solo lo que queda; una fase recibe su parte del tiempo restante segun
    ``phase_time_split`` (lo que una fase no usa pasa a las siguientes) y nunca mas que lo que
    queda: el minimo de 0,5 s ya no excede el plazo. Sin tiempo, la fase se omite y se conserva la
    ultima solucion.
    """
    cfg = cfg or SolveConfig()
    t0 = time.perf_counter()
    fin = t0 + cfg.time_limit_s
    if cfg.deadline is not None:
        fin = min(fin, cfg.deadline)

    def left() -> float:
        return fin - time.perf_counter()

    timings: dict = {}
    model = _Model(cp, cfg)
    timings["build_s"] = round(time.perf_counter() - t0, 4)
    m = model.m
    no_cost = all(md.cost == 0 for a in cp.acts for md in a.modes) and \
        all(r.extra_cost == 0 or r.extra_max == 0 or not cfg.allow_extra_units for r in cp.res)
    objs = [o for o in cfg.objectives if not (o == "disruption" and model.disruption is None)
            and not (o == "cost" and no_cost)]
    if not objs:
        objs = ["makespan"]
    split = cfg.phase_time_split or tuple([1.0 / len(objs)] * len(objs))
    split = tuple(split[:len(objs)]) + tuple([split[-1]] * max(0, len(objs) - len(split)))
    det_budget = _phase_budgets(cfg.deterministic_time, split) if cfg.deterministic_time is not None else None
    phases = []
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = cfg.workers
    solver.parameters.random_seed = cfg.seed
    solver.parameters.log_search_progress = cfg.log or cfg.profile
    if cfg.stop_after_first_solution:
        solver.parameters.stop_after_first_solution = True
    log_lines: list[str] = []
    if cfg.profile:
        solver.parameters.log_to_stdout = cfg.log
        solver.log_callback = log_lines.append
    if cfg.deterministic_time is not None:
        solver.parameters.interleave_search = True
    if cfg.probing_level is not None:
        solver.parameters.cp_model_probing_level = cfg.probing_level
    elif len(cp.acts) >= cfg.large_model_acts:
        # en modelos grandes el probing del presolve consume casi todo el tiempo
        solver.parameters.cp_model_probing_level = 0
    last_values = None
    overall_status = SolverStatus.UNKNOWN
    lb = makespan_lower_bound(cp)
    proven_cmax_lb = lb
    hint_completed = False
    if m.proto.solution_hint.vars:
        th = time.perf_counter()
        cap = cfg.hint_time_s if cfg.hint_time_s is not None else min(1.0, 0.1 * cfg.time_limit_s)
        hint_completed = _complete_hint(m, cfg.workers, min(cap, max(0.0, left() * 0.5)))
        timings["hint_s"] = round(time.perf_counter() - th, 4)
    for ph, obj in enumerate(objs):
        var = {"makespan": model.makespan, "cost": model.cost, "disruption": model.disruption}[obj]
        rest = left()
        share = split[ph] / (sum(split[ph:]) or 1.0)
        budget = min(rest, max(min(0.5, rest), rest * share))
        if budget < MIN_PHASE_S:
            phases.append({"objective": obj, "status": "SKIPPED", "reason": "sin_tiempo", "time_s": 0.0})
            break
        m.minimize(var)
        solver.parameters.max_time_in_seconds = budget
        if det_budget is not None:
            solver.parameters.max_deterministic_time = max(0.5, det_budget[ph])
        n_log = len(log_lines)
        code = solver.solve(m)
        st = _status(code)
        info = {"objective": obj, "status": st.value, "time_s": round(solver.wall_time, 3),
                "budget_s": round(budget, 3), "deterministic_time": round(solver.deterministic_time, 3),
                "branches": solver.num_branches, "conflicts": solver.num_conflicts}
        if cfg.profile:
            for line in log_lines[n_log:]:
                hit = _SEARCH_START.search(line)
                if hit:
                    info["presolve_s"] = float(hit.group(1))
                    break
        if ph == 0 and "hint_s" in timings:
            info["hint_completed"] = hint_completed
        if st in (SolverStatus.OPTIMAL, SolverStatus.FEASIBLE):
            val = int(solver.value(var))
            bound = int(solver.best_objective_bound)
            info.update(value=val, bound=bound, gap=round((val - bound) / val, 4) if val else 0.0)
            if obj == "makespan":
                proven_cmax_lb = max(lb, bound)
            last_values = _extract(model, solver)
            if ph == 0:
                overall_status = st
            elif st != SolverStatus.OPTIMAL and overall_status == SolverStatus.OPTIMAL:
                overall_status = SolverStatus.FEASIBLE
            # fijar fase y sembrar la siguiente con la solucion actual
            m.add(var <= val)
            _hint_full_solution(m, solver)
            if cfg.stop_after_first_solution:
                phases.append(info)
                break
        else:
            phases.append(info)
            if ph == 0:
                overall_status = st
            break
        phases.append(info)
    elapsed = time.perf_counter() - t0
    timings["phases_s"] = [p["time_s"] for p in phases]
    timings["total_s"] = round(elapsed, 4)
    if last_values is None:
        return SolveResult(overall_status, None, None, None, None, proven_cmax_lb, None, phases, elapsed,
                           timings)
    sched = _to_schedule(cp, model, last_values, overall_status, proven_cmax_lb, elapsed, cfg)
    return SolveResult(overall_status, sched, sched.makespan_h, sched.cost_clp, sched.disruption,
                       proven_cmax_lb, sched.gap, phases, elapsed, timings)


def _extract(model: _Model, solver) -> dict:
    cp = model.cp
    vals = {"acts": {}, "y": {r: int(solver.value(y)) for r, y in model.y.items()},
            "makespan": int(solver.value(model.makespan)), "cost": int(solver.value(model.cost)),
            "D": int(solver.value(model.disruption)) if model.disruption is not None else None}
    for a in cp.acts:
        i = a.idx
        k = next(k for k, x in enumerate(model.x[i]) if solver.value(x) == 1)
        cal = cp.cal
        ws_v = int(solver.value(model.ws[i])) if a.labor else None
        we_v = int(solver.value(model.we[i])) if a.labor else None
        cs_v = int(solver.value(model.cs[i])) if model.cs[i] is not None else cal.T_start(ws_v)
        ce_v = int(solver.value(model.ce[i])) if model.ce[i] is not None else cal.T_end(we_v)
        vals["acts"][i] = {"k": k, "cs": cs_v, "ce": ce_v,
                           "resume": int(solver.value(model.resume[i])) if i in model.resume else None,
                           "ws": int(solver.value(model.ws[i])) if a.labor else None,
                           "we": int(solver.value(model.we[i])) if a.labor else None}
    return vals


def _hint_from_values(model: _Model, v: dict):
    m = model.m
    for i, d in v["acts"].items():
        a = model.cp.acts[i]
        if a.fixed is not None:
            if i in model.resume and a.fixed.resumable:
                m.add_hint(model.resume[i], d["resume"])
            continue
        if a.labor:
            m.add_hint(model.ws[i], d["ws"])
            m.add_hint(model.we[i], d["we"])
        if model.cs[i] is not None:
            m.add_hint(model.cs[i], d["cs"])
        if model.ce[i] is not None:
            m.add_hint(model.ce[i], d["ce"])
        if len(a.modes) > 1:
            for k, x in enumerate(model.x[i]):
                m.add_hint(x, 1 if k == d["k"] else 0)
    for r, y in model.y.items():
        m.add_hint(y, v["y"].get(r, 0))


def _to_schedule(cp, model, v, status, lb, elapsed, cfg) -> Schedule:
    acts = []
    for i, d in sorted(v["acts"].items()):
        a = cp.acts[i]
        acts.append(ScheduledActivity(activity_id=a.id, mode_id=a.modes[d["k"]].id, start_h=d["cs"],
                                      end_h=d["ce"], fixed=a.fixed is not None,
                                      resume_h=cp.cal.T_start(d["resume"]) if d.get("resume") is not None else None))
    mk = max(d["ce"] for d in v["acts"].values())
    gap = (mk - lb) / mk if mk > 0 and lb is not None else None
    sched = Schedule(project_id=cp.project.id, project_version=cp.project.version, method="CP-SAT",
                     activities=acts, extra_units={cp.res[r].id: u for r, u in v["y"].items() if u},
                     makespan_h=mk, cost_clp=v["cost"], disruption=v["D"], solver_status=status,
                     lower_bound_h=lb, gap=gap, solve_time_s=elapsed, seed=cfg.seed,
                     metrics={"objectives": list(cfg.objectives)})
    if cfg.reference is not None:
        ref = cfg.reference.by_id()
        sched.n_changes = sum(1 for s in acts if s.activity_id in ref and s.start_h != ref[s.activity_id].start_h)
    return sched
