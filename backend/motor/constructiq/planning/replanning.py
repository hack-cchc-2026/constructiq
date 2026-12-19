"""Motor de (re)planificacion hibrido: heuristicas + CP-SAT + verificacion independiente.

Estrategia: programa base -> programa pasivo con contingencia -> heuristica determinista ->
heuristicas alternativas (hasta 16 ordenes) -> CP-SAT global con pista (add_hint) y cota
superior heuristica. La mejor solucion VERIFICADA se conserva aunque CP-SAT agote su tiempo;
nunca se reemplaza una solucion factible por una peor.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from pydantic import BaseModel, Field

from constructiq.domain.models import (
    PrecedenceType,
    Project,
    Schedule,
    SolverStatus,
)
from constructiq.planning.compiled import CompiledProblem, compile_project
from constructiq.planning.cp_sat_solver import SolveConfig, solve
from constructiq.planning.critical_path import makespan_lower_bound
from constructiq.planning.heuristic import best_of, passive_schedule, run_portfolio, to_schedule
from constructiq.verification.independent_validator import VerificationReport, stamp, verify_schedule


class EngineConfig(BaseModel):
    cp_time_s: float = 20.0
    hypothesis_cp_time_s: float = 8.0
    n_orders: int = 16
    mode_policies: tuple[str, ...] = ("cheapest", "fastest")
    workers: int = 8
    seed: int = 0
    use_cpsat: bool = True
    objectives: tuple[str, ...] = ("makespan", "cost", "disruption")
    max_hypotheses: int = 3
    residual_tolerance_h: int = 0  # atraso residual aceptable (detencion por recuperacion suficiente)
    epsilon_steps_h: tuple[int, ...] = (24, 72)  # variantes de estabilidad para Pareto
    expedite_premium_clp: int = 1_500_000  # supuesto ficticio si no hay cotizacion
    expedite_advance_h: int = 72
    # LNS por ventanas sobre el mejor programa verificado (0 = desactivado)
    lns_time_s: float = 0.0
    lns_min_activities: int = 150
    lns_window_s: float = 3.0
    llm_max_steps: int = 6  # pasos maximos del bucle de herramientas del LLM
    # Con LLM activo y presupuesto de tiempo: segundos reservados al comunicador al final de la
    # corrida (el solver y la investigacion usan el resto; a lo menos la mitad del presupuesto).
    llm_reserve_s: float = 2.0
    # Programa pasivo: "serial" (no monotono, el de siempre) o "por_recurso" (conserva el orden
    # vigente en cada recurso compartido; monotono). Ver docs/motor/monotonia_pasivo.md.
    passive_order: str = "serial"
    # tiempo determinista de CP-SAT por solve (reproducible); None = limite solo por reloj
    cp_deterministic_time: float | None = None
    # Presupuesto de CP-SAT: tope para completar la pista (None: 10 % del limite, max 1 s; 0 apaga),
    # reparto por fase lexicografica (None: partes iguales) y perfil con presolve (agrega log)
    hint_time_s: float | None = None
    phase_time_split: tuple[float, ...] | None = None
    profile_solver: bool = False
    # Recuperacion rapida (A1): antes de la busqueda general, una busqueda de factibilidad con
    # plazo <= el del programa aprobado y costo incremental 0, que para en la primera solucion.
    # Su resultado se verifica como cualquier candidato y se declara FEASIBLE (no optimo).
    fast_recovery: bool = False
    fast_recovery_share: float = 0.6  # fraccion maxima del tiempo de CP-SAT para esa busqueda
    fast_hint: str = "parcial"  # "parcial" (base aprobada en lo no afectado), "base" o "ninguna"
    fast_recovery_stop: bool = False  # con recuperacion completa, omitir la busqueda general
    # con recuperacion completa verificada, diferir las variantes de menor perturbacion (S1, S2) al
    # analisis ampliado: la respuesta interactiva las omite y lo deja registrado en la traza
    defer_variants: bool = False


@dataclass
class ScenarioResult:
    label: str
    project: Project
    schedule: Schedule | None
    report: VerificationReport | None
    heuristic_makespan: int | None
    cpsat_status: str | None
    lower_bound: int
    trace: list[dict] = field(default_factory=list)
    elapsed_s: float = 0.0


def _finalize(project: Project, sched: Schedule, reference: Schedule | None,
              budget_limit: int | None = None) -> tuple[Schedule, VerificationReport]:
    rep0 = verify_schedule(project, sched.model_copy(update={"disruption": None}), reference=reference,
                           budget_limit=budget_limit)
    sched = sched.model_copy(update={"disruption": rep0.recomputed_disruption,
                                     "n_changes": rep0.recomputed_n_changes})
    rep = verify_schedule(project, sched, reference=reference, budget_limit=budget_limit)
    return stamp(sched, rep), rep


def _key(s: Schedule) -> tuple:
    return (s.makespan_h, s.cost_clp, s.disruption if s.disruption is not None else 0)


def optimize_scenario(project: Project, reference: Schedule | None = None, cfg: EngineConfig | None = None,
                      label: str = "optimizado", time_s: float | None = None, budget_limit: int | None = None,
                      max_makespan: int | None = None, objectives: tuple[str, ...] | None = None,
                      seeds: list[Schedule] | None = None, deadline: float | None = None,
                      target_makespan: int | None = None, cache: dict | None = None) -> ScenarioResult:
    cfg = cfg or EngineConfig()
    t0 = time.perf_counter()
    trace: list[dict] = []
    etapas: dict[str, float] = {}

    def marca(nombre: str, desde: float) -> float:
        ahora = time.perf_counter()
        etapas[nombre] = round(etapas.get(nombre, 0.0) + ahora - desde, 4)
        return ahora

    # ``cache`` (por corrida): el mismo escenario (mismo objeto Project) no se recompila ni repite el
    # portafolio heuristico, que es determinista para (n_orders, seed, politicas). Solo ahorra tiempo.
    clave = (id(project), project.version, cfg.n_orders, cfg.seed, tuple(cfg.mode_policies))
    if cache is not None and clave in cache and cache[clave][0] is project:
        _, cp, lb, hs = cache[clave]
        t = marca("cache_portafolio_s", t0)
    else:
        cp = compile_project(project)
        t = marca("compilar_s", t0)
        lb = makespan_lower_bound(cp)
        t = marca("cota_s", t)
        hs = run_portfolio(cp, n_orders=cfg.n_orders, base_seed=cfg.seed, mode_policies=cfg.mode_policies)
        t = marca("portafolio_s", t)
        if cache is not None:
            cache[clave] = (project, cp, lb, hs)
    feas = [h for h in hs if h.feasible]
    trace.append({"tool": "run_heuristic", "orders": len(hs), "feasible": len(feas),
                  "best": min((h.makespan for h in feas), default=None),
                  "worst": max((h.makespan for h in feas), default=None)})
    candidates: list[tuple[Schedule, VerificationReport]] = []
    # la mejor heuristica bajo el presupuesto vigente
    limit = budget_limit if budget_limit is not None else project.budget.limit_clp
    ok = [h for h in feas if limit is None or h.cost + project.budget.committed_clp <= limit]
    best_h = best_of(ok)
    # semillas: programas ya conocidos que siguen siendo factibles en este escenario (p.ej. el pasivo,
    # el aprobado o el de una hipotesis que solo relaja restricciones). Garantizan monotonia.
    t = time.perf_counter()
    for k, seed in enumerate(seeds or []):
        if seed is None:
            continue
        hr = schedule_to_placements(cp, seed)
        if hr is None:
            continue
        cand = to_schedule(cp, hr, f"semilla:{seed.method}")
        s_, rep_ = _finalize(project, cand, reference, budget_limit)
        trace.append({"tool": "verify_schedule", "method": cand.method, "passed": rep_.passed})
        if rep_.passed:
            candidates.append((s_, rep_))
            if best_h is None or (hr.makespan, hr.cost) < (best_h.makespan, best_h.cost):
                best_h = hr
    t = marca("semillas_s", t)
    if best_h is not None and not best_h.rule.startswith("SEED"):
        s, rep = _finalize(project, to_schedule(cp, best_h, f"heuristica:{best_h.rule}"), reference, budget_limit)
        trace.append({"tool": "verify_schedule", "method": s.method, "passed": rep.passed,
                      "violations": [v.code for v in rep.violations[:5]]})
        if rep.passed:
            candidates.append((s, rep))
    t = marca("verificar_heuristica_s", t)
    cps = None
    # Todas las hipótesis y sus contrafactuales comparten el mismo reloj.
    left = float("inf") if deadline is None else deadline - time.perf_counter()
    recuperada = False
    if (cfg.use_cpsat and cfg.fast_recovery and target_makespan is not None and left > 0
            and reference is not None and (best_h is None or best_h.makespan > target_makespan)):
        recuperada = _recuperacion_rapida(project, cp, reference, cfg, seeds, target_makespan,
                                          min(time_s or cfg.cp_time_s, left) * cfg.fast_recovery_share,
                                          deadline, budget_limit, candidates, trace)
        t = marca("recuperacion_rapida_s", t)
        if recuperada:
            hr = schedule_to_placements(cp, candidates[-1][0])
            if hr is not None:
                best_h = hr  # pista factible para la busqueda general: acota el plazo al objetivo
        left = float("inf") if deadline is None else deadline - time.perf_counter()
        if recuperada and cfg.fast_recovery_stop:
            left = 0.0
            trace.append({"tool": "skip_cp_sat", "reason": "recuperacion_completa", "limit_s": 0.0})
    if cfg.use_cpsat and left <= 0 and not (recuperada and cfg.fast_recovery_stop):
        trace.append({"tool": "skip_cp_sat", "reason": "presupuesto_agotado", "limit_s": 0.0})
    if cfg.use_cpsat and left > 0:
        hint = best_h if best_h is not None and (max_makespan is None or best_h.makespan <= max_makespan) else None
        sc = SolveConfig(time_limit_s=min(time_s or cfg.cp_time_s, left), objectives=objectives or cfg.objectives,
                         workers=cfg.workers, seed=cfg.seed, reference=reference, hint=hint,
                         budget_limit=budget_limit, max_makespan=max_makespan,
                         deterministic_time=cfg.cp_deterministic_time, deadline=deadline,
                         hint_time_s=cfg.hint_time_s, profile=cfg.profile_solver,
                         phase_time_split=cfg.phase_time_split)
        r = solve(cp, sc)
        t = marca("cp_sat_s", t)
        cps = r.status.value
        trace.append({"tool": "run_cp_sat", "status": r.status.value, "makespan": r.makespan,
                      "bound": r.lower_bound, "phases": r.phases, "time_s": round(r.elapsed_s, 2),
                      "limit_s": round(sc.time_limit_s, 3), "timings": r.timings})
        lb = max(lb, r.lower_bound or 0)
        if r.schedule is not None:
            s, rep = _finalize(project, r.schedule, reference, budget_limit)
            trace.append({"tool": "verify_schedule", "method": "CP-SAT", "passed": rep.passed,
                          "violations": [v.code for v in rep.violations[:5]]})
            if rep.passed:
                candidates.append((s, rep))
        t = marca("verificar_cp_sat_s", t)
    if max_makespan is not None:
        candidates = [c for c in candidates if c[0].makespan_h <= max_makespan]
    best = min(candidates, key=lambda c: _key(c[0])) if candidates else (None, None)
    sched, rep = best
    lns_s = cfg.lns_time_s if deadline is None else min(cfg.lns_time_s, deadline - time.perf_counter())
    if (sched is not None and cfg.use_cpsat and lns_s > 0
            and len(cp.acts) >= cfg.lns_min_activities):
        from constructiq.planning.lns import lns_improve

        def _ok(s_: Schedule) -> bool:
            return _finalize(project, s_, reference, budget_limit)[1].passed

        improved, log = lns_improve(cp, sched, _ok, time_budget_s=lns_s,
                                    per_window_s=cfg.lns_window_s, workers=cfg.workers, seed=cfg.seed,
                                    budget_limit=budget_limit)
        trace.append({"tool": "run_lns", "iterations": log.iterations, "improvements": log.improvements,
                      "from": log.start_makespan, "to": log.end_makespan, "time_s": round(log.elapsed_s, 2)})
        if improved is not sched:
            s2, rep2 = _finalize(project, improved, reference, budget_limit)
            if rep2.passed and (max_makespan is None or s2.makespan_h <= max_makespan) \
                    and _key(s2) < _key(sched):
                sched, rep = s2, rep2
    if sched is not None:
        gap = (sched.makespan_h - lb) / sched.makespan_h if sched.makespan_h else 0.0
        sched = sched.model_copy(update={"lower_bound_h": lb, "gap": gap})
    marca("lns_y_cierre_s", t)
    trace.append({"tool": "etapas", **etapas, "total_s": round(time.perf_counter() - t0, 4)})
    return ScenarioResult(label, project, sched, rep, best_h.makespan if best_h else None, cps, lb, trace,
                          time.perf_counter() - t0)


def _pista_parcial(cp: CompiledProblem, reference: Schedule, pasivo: Schedule | None, modo: str):
    """Pista desde el programa aprobado: completa ("base") o solo lo que el pasivo no movio ("parcial").

    Lo que el pasivo desplaza son las actividades afectadas por la contingencia y sus sucesoras
    (precedencias y recursos): esas quedan libres para que CP-SAT las repare. La pista puede ser
    infactible y por eso nunca se usa como cota del plazo.
    """
    if modo == "ninguna":
        return None
    hr = schedule_to_placements(cp, reference)
    if hr is None:
        return None
    pl = {i: p for i, p in hr.placements.items() if cp.acts[i].fixed is None}
    if modo == "parcial" and pasivo is not None:
        ps, rs = pasivo.by_id(), reference.by_id()
        pl = {i: p for i, p in pl.items()
              if (a := cp.acts[i].id) in ps and a in rs and ps[a].start_h == rs[a].start_h
              and ps[a].mode_id == rs[a].mode_id}
    from constructiq.planning.heuristic import HeuristicResult
    return HeuristicResult(pl, dict(hr.extra_units), hr.makespan, hr.cost, f"PISTA_{modo.upper()}", 0, False)


def _recuperacion_rapida(project, cp, reference, cfg, seeds, target, limite_s, deadline, budget_limit,
                         candidates, trace) -> bool:
    """Busqueda de factibilidad: plazo <= ``target`` y costo incremental 0. True si se verifico una.

    FEASIBLE: candidato verificado (no se declara optimo). UNKNOWN: no prueba nada, sigue la busqueda
    general. INFEASIBLE: no hay recuperacion completa a costo 0 bajo estas restricciones.
    """
    pasivo = next((s for s in seeds or [] if s is not None and s.method.startswith("pasivo")), None)
    pista = _pista_parcial(cp, reference, pasivo, cfg.fast_hint)
    tope = cp.committed if budget_limit is None else min(budget_limit, cp.committed)
    sc = SolveConfig(time_limit_s=limite_s, objectives=("makespan",), workers=cfg.workers, seed=cfg.seed,
                     reference=reference, budget_limit=tope, max_makespan=target,
                     stop_after_first_solution=True, partial_hint=pista, deadline=deadline,
                     hint_time_s=cfg.hint_time_s, profile=cfg.profile_solver,
                     deterministic_time=cfg.cp_deterministic_time)
    r = solve(cp, sc)
    paso = {"tool": "recuperacion_rapida", "status": r.status.value, "objetivo_h": target,
            "makespan": r.makespan, "time_s": round(r.elapsed_s, 3), "limit_s": round(limite_s, 3),
            "pista": cfg.fast_hint, "actividades_con_pista": len(pista.placements) if pista else 0,
            "phases": r.phases, "timings": r.timings}
    if r.status == SolverStatus.INFEASIBLE:
        paso["conclusion"] = "sin_recuperacion_completa_a_costo_cero"
    elif r.schedule is None:
        paso["conclusion"] = "sin_resultado_en_el_tiempo"
    trace.append(paso)
    if r.schedule is None:
        return False
    s_, rep_ = _finalize(project, r.schedule.model_copy(update={"method": "CP-SAT:recuperacion_rapida"}),
                         reference, budget_limit)
    trace.append({"tool": "verify_schedule", "method": s_.method, "passed": rep_.passed,
                  "violations": [v.code for v in rep_.violations[:5]]})
    if rep_.passed:
        candidates.append((s_, rep_))
    return rep_.passed


def schedule_to_placements(cp: CompiledProblem, schedule: Schedule):
    """Convierte un programa en una pista para el solver si sus modos existen en el escenario."""
    from constructiq.planning.heuristic import HeuristicResult, Placement
    sch = schedule.by_id()
    pl = {}
    for a in cp.acts:
        s = sch.get(a.id)
        if s is None:
            return None
        k = next((m.k for m in a.modes if m.id == s.mode_id), None)
        if k is None:
            return None
        if a.fixed is not None:
            f = a.fixed
            if f.completed or not a.labor:
                pl[a.idx] = Placement(f.mode_k, f.cs, f.ce, f.ws, f.we)
            else:
                rw = cp.cal.W(s.resume_h) if s.resume_h is not None else f.res_from_w
                pl[a.idx] = Placement(f.mode_k, f.cs, s.end_h, f.ws, cp.cal.W(s.end_h), rw)
        elif a.labor:
            pl[a.idx] = Placement(k, s.start_h, s.end_h, cp.cal.W(s.start_h), cp.cal.W(s.end_h))
        else:
            pl[a.idx] = Placement(k, s.start_h, s.end_h)
    extra = {}
    for rid, u in schedule.extra_units.items():
        r = next((r for r in cp.res if r.id == rid), None)
        if r is None or u > r.extra_max:
            return None
        extra[r.idx] = u
    mk = max(p.ce for p in pl.values())
    cost = sum(cp.acts[i].modes[p.mode_k].cost for i, p in pl.items()) + sum(cp.res[r].extra_cost * u
                                                                               for r, u in extra.items())
    return HeuristicResult(pl, extra, mk, cost, "SEED", 0, True)


def passive_impact(project: Project, reference: Schedule,
                   order: str = "serial") -> tuple[Schedule | None, VerificationReport | None]:
    """Programa pasivo. Si el programa vigente sigue factible con la contingencia, ES el pasivo
    (cero cambios); si no, se desplaza manteniendo el orden de inicio."""
    keep = reference.model_copy(update={"project_version": project.version, "method": "pasivo:programa_vigente",
                                        "disruption": None})
    s0, rep0 = _finalize(project, keep, reference, budget_limit=10**15)
    if rep0.passed:
        return s0, rep0
    cp = compile_project(project)
    res = passive_schedule(cp, reference, order)
    if not res.feasible:
        return None, None
    s = to_schedule(cp, res, "pasivo:mantener_orden")
    return _finalize(project, s, reference, budget_limit=10**15)


def passive_makespan(project: Project, reference: Schedule, order: str = "serial") -> int | None:
    """Termino del pasivo (desplazamiento a la derecha) sin verificar ni armar el Schedule.

    Para curvas de sensibilidad que evaluan muchos escenarios: si el programa vigente sigue
    factible, el desplazamiento a la derecha lo reproduce y da su mismo termino. Para proponer
    o aprobar se usa passive_impact, que pasa por el verificador independiente.
    """
    cp = compile_project(project)
    res = passive_schedule(cp, reference, order)
    return res.makespan if res.feasible else None


def affected_activities(reference: Schedule, other: Schedule) -> list[dict]:
    ref = reference.by_id()
    out = []
    for s in other.activities:
        r = ref.get(s.activity_id)
        if r is None:
            continue
        if s.start_h != r.start_h or s.end_h != r.end_h:
            out.append({"activity_id": s.activity_id, "start_shift_h": s.start_h - r.start_h,
                        "end_shift_h": s.end_h - r.end_h})
    out.sort(key=lambda d: -d["end_shift_h"])
    return out


# ------------------------------------------------------------------ diagnostico de restricciones activas
class ChainLink(BaseModel):
    activity_id: str
    start_h: int
    cause: str  # PRECEDENCE | PHYSICAL_WAIT | RESOURCE | MATERIAL | RELEASE | CUT | START | FIXED | UNKNOWN
    detail: dict = Field(default_factory=dict)


def critical_chain(project: Project, schedule: Schedule, max_len: int = 2000) -> list[ChainLink]:
    """Recorre hacia atras desde la actividad que termina ultima identificando la restriccion activa."""
    cp: CompiledProblem = compile_project(project)
    cal = cp.cal
    sch = schedule.by_id()
    S = {cp.index[k]: v for k, v in sch.items() if k in cp.index}

    def ws(i):
        return cal.W(S[i].start_h)

    def we(i):
        return cal.W(S[i].end_h)

    usage_end: dict[tuple[int, int], list[int]] = {}
    for i, s in S.items():
        a = cp.acts[i]
        if not a.labor:
            continue
        k = next(m.k for m in a.modes if m.id == s.mode_id) if a.fixed is None else a.fixed.mode_k
        for u in a.modes[k].usages:
            usage_end.setdefault((u.r, ws(i) + u.offset + u.dur), []).append(i)
    chain: list[ChainLink] = []
    j = max(S, key=lambda i: (S[i].end_h, i))
    visited = set()
    while len(chain) < max_len and j not in visited:
        visited.add(j)
        a = cp.acts[j]
        s = S[j]
        if a.fixed is not None:
            chain.append(ChainLink(activity_id=a.id, start_h=s.start_h, cause="FIXED"))
            break
        nxt = None
        for ei in a.preds:
            e = cp.edges[ei]
            p = S[e.i]
            pk = next((m.k for m in cp.acts[e.i].modes if m.id == p.mode_id), None)
            lag = e.lag_for(pk)
            if e.type != PrecedenceType.FS:
                continue
            if e.calendar:
                tight = (cal.W(p.end_h + lag) == ws(j)) if a.labor else (p.end_h + lag == s.start_h)
            else:
                tight = we(e.i) + lag == ws(j)
            if tight:
                physical = (not cp.acts[e.i].labor) or (e.calendar and lag > 0)
                chain.append(ChainLink(activity_id=a.id, start_h=s.start_h,
                                       cause="PHYSICAL_WAIT" if physical else "PRECEDENCE",
                                       detail={"pred": cp.acts[e.i].id, "lag_h": lag}))
                nxt = e.i
                break
        if nxt is None and a.labor:
            k = next(m.k for m in a.modes if m.id == s.mode_id)
            m = a.modes[k]
            for mk, _q in m.mats:
                for (w_av, _qq), lot_id in zip(cp.mats[mk].lots, cp.mats[mk].lot_ids):
                    if w_av == ws(j):
                        chain.append(ChainLink(activity_id=a.id, start_h=s.start_h, cause="MATERIAL",
                                               detail={"material": cp.mats[mk].id, "lot_id": lot_id}))
                        nxt = -1
                        break
                if nxt is not None:
                    break
            if nxt is None:
                for u in m.usages:
                    blockers = usage_end.get((u.r, ws(j) + u.offset), [])
                    blockers = [b for b in blockers if b != j]
                    unav = any(b_ == ws(j) + u.offset for (_a, b_, _u) in cp.res[u.r].unavail)
                    if blockers or unav:
                        chain.append(ChainLink(activity_id=a.id, start_h=s.start_h, cause="RESOURCE",
                                               detail={"resource": cp.res[u.r].id, "unavailability": unav,
                                                       "blocked_by": cp.acts[blockers[0]].id if blockers else None}))
                        nxt = blockers[0] if blockers else -1
                        break
        if nxt is None and a.labor and not a.divisible and a.preds:
            # ventana laboral: indivisible que espera la siguiente ventana admisible
            def bound(e):
                p = S[e.i]
                pk = next((m.k for m in cp.acts[e.i].modes if m.id == p.mode_id), None)
                lag = e.lag_for(pk)
                if e.type == PrecedenceType.FS:
                    return cal.W(p.end_h + lag) if e.calendar else we(e.i) + lag
                if e.type == PrecedenceType.SS:
                    return cal.W(p.start_h + lag) if e.calendar else ws(e.i) + lag
                return -1
            e_max = max((cp.edges[ei] for ei in a.preds), key=bound)
            b = bound(e_max)
            k = next(m.k for m in a.modes if m.id == s.mode_id)
            allowed = set(cal.allowed_start_residues(a.modes[k].duration))
            if b < ws(j) and not any(cal.residue(w) in allowed for w in range(b, ws(j))):
                chain.append(ChainLink(activity_id=a.id, start_h=s.start_h, cause="CALENDAR_WINDOW",
                                       detail={"pred": cp.acts[e_max.i].id, "waited_working_h": ws(j) - b}))
                nxt = e_max.i
        if nxt is None:
            if a.labor and ws(j) == cp.cut_w and cp.cut_c > 0:
                chain.append(ChainLink(activity_id=a.id, start_h=s.start_h, cause="CUT"))
            elif s.start_h == a.release_c and a.release_c > 0 or (a.labor and a.release_c and ws(j) == cal.W(a.release_c)):
                chain.append(ChainLink(activity_id=a.id, start_h=s.start_h, cause="RELEASE"))
            elif s.start_h <= cal.T_start(0):
                chain.append(ChainLink(activity_id=a.id, start_h=s.start_h, cause="START"))
            else:
                chain.append(ChainLink(activity_id=a.id, start_h=s.start_h, cause="UNKNOWN"))
            break
        if nxt == -1:
            break
        j = nxt
    return chain


def summarize_chain(chain: list[ChainLink]) -> dict:
    causes: dict[str, int] = {}
    resources: dict[str, int] = {}
    lots: dict[str, int] = {}
    unav = 0
    for c in chain:
        causes[c.cause] = causes.get(c.cause, 0) + 1
        if c.cause == "RESOURCE":
            resources[c.detail["resource"]] = resources.get(c.detail["resource"], 0) + 1
            unav += 1 if c.detail.get("unavailability") else 0
        if c.cause == "MATERIAL":
            lots[c.detail["lot_id"]] = lots.get(c.detail["lot_id"], 0) + 1
    return {"length": len(chain), "causes": causes, "resources": resources, "lots": lots,
            "unavailability_hits": unav}
