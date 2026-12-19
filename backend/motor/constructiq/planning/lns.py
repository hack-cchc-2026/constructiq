"""Large Neighborhood Search con CP-SAT por ventanas de tiempo (CP-SAT local / multipiso).

En cada iteracion:
- actividades que inician antes de la ventana: fijas en el programa incumbente;
- actividades dentro de la ventana: libres (inicio y modo);
- actividades posteriores: modo fijo y orden incumbente impuesto en recursos unitarios
  (pueden desplazarse, pero no reordenarse entre si).
Cada mejora se acepta solo si el verificador independiente la aprueba y mejora
(plazo, costo). Nunca se reemplaza el incumbente por una solucion peor.
"""

from __future__ import annotations

import time

from pydantic import BaseModel, Field

from constructiq.domain.models import Schedule
from constructiq.planning.compiled import CompiledProblem
from constructiq.planning.cp_sat_solver import SolveConfig, solve


class LNSLog(BaseModel):
    iterations: int = 0
    improvements: int = 0
    start_makespan: int
    end_makespan: int
    history: list[dict] = Field(default_factory=list)
    elapsed_s: float = 0.0


def lns_improve(cp: CompiledProblem, incumbent: Schedule, verify, time_budget_s: float = 30.0,
                window_h: int | None = None, step_h: int | None = None, per_window_s: float = 3.0,
                workers: int = 8, seed: int = 0, budget_limit: int | None = None) -> tuple[Schedule, LNSLog]:
    """``verify(schedule) -> bool`` es el verificador independiente (inyectado)."""
    from constructiq.planning.replanning import schedule_to_placements

    t0 = time.perf_counter()
    log = LNSLog(start_makespan=incumbent.makespan_h, end_makespan=incumbent.makespan_h)
    best = incumbent
    H = best.makespan_h - cp.cut_c
    window_h = window_h or max(168, H // 8)
    step_h = step_h or max(84, window_h // 2)
    unary = {r.idx for r in cp.res if r.cap == 1 and r.extra_max == 0}
    stale = 0
    pass_no = 0
    while time.perf_counter() - t0 < time_budget_s:
        improved_pass = False
        # pasadas alternadas: desfase de media ventana y ventana reducida tras una pasada sin mejora
        start = cp.cut_c + (step_h // 2 if pass_no % 2 else 0)
        pass_no += 1
        while start < best.makespan_h and time.perf_counter() - t0 < time_budget_s:
            hint = schedule_to_placements(cp, best)
            if hint is None:
                return best, log
            inc = best.by_id()
            lo, hi = start, start + window_h

            def extra(model, inc=inc, lo=lo, hi=hi, hint=hint):
                m = model.m
                after: list[int] = []
                for a in cp.acts:
                    if a.fixed is not None:
                        continue
                    p = hint.placements[a.idx]
                    if p.cs < lo:
                        if a.labor:
                            m.add(model.ws[a.idx] == p.ws)
                        else:
                            m.add(model.cs[a.idx] == p.cs)
                        m.add(model.x[a.idx][p.mode_k] == 1)
                    elif p.cs >= hi:
                        m.add(model.x[a.idx][p.mode_k] == 1)
                        after.append(a.idx)
                # orden incumbente en recursos unitarios para las posteriores
                by_res: dict[int, list[tuple[int, object]]] = {}
                for i in after:
                    p = hint.placements[i]
                    for k, r, iv in model.usage_iv.get(i, []):
                        if k == p.mode_k and r in unary:
                            off = next(u.offset for u in cp.acts[i].modes[k].usages if u.r == r)
                            by_res.setdefault(r, []).append((p.ws + off, iv))
                for r, lst in by_res.items():
                    lst.sort(key=lambda x: x[0])
                    for (_, a_iv), (_, b_iv) in zip(lst, lst[1:]):
                        m.add(b_iv.start_expr() >= a_iv.end_expr())

            r = solve(cp, SolveConfig(time_limit_s=per_window_s, objectives=("makespan", "cost"),
                                      phase_time_split=(0.8, 0.2), workers=workers, seed=seed + log.iterations,
                                      hint=hint, budget_limit=budget_limit, extra_constraints=extra))
            log.iterations += 1
            rec = {"window": [lo, hi], "status": r.status.value, "makespan": r.makespan}
            if r.schedule is not None and (r.makespan, r.cost) < (best.makespan_h, best.cost_clp):
                if verify(r.schedule):
                    best = r.schedule.model_copy(update={"method": "CP-SAT+LNS"})
                    log.improvements += 1
                    improved_pass = True
                    rec["accepted"] = True
                else:
                    rec["accepted"] = False
                    rec["veto"] = True
            log.history.append(rec)
            start += step_h
        if improved_pass:
            stale = 0
        else:
            stale += 1
            if stale >= 2:
                break
            window_h = max(48, window_h // 2)
            step_h = max(24, window_h // 2)
    log.end_makespan = best.makespan_h
    log.elapsed_s = time.perf_counter() - t0
    return best, log
