"""Metodo de la ruta critica (CPM) y cotas inferiores validas del plazo."""

from __future__ import annotations

import math

from constructiq.domain.models import PrecedenceType
from constructiq.planning.compiled import (
    CompiledProblem,
    min_we_for_calendar_end,
    min_ws_for_calendar_start,
)


def cpm_approx(cp: CompiledProblem) -> tuple[list[float], list[float], list[float]]:
    """CPM aproximado en escala de horas laborales (solo para reglas de prioridad).

    Las duraciones/desfases fisicos se convierten con el factor P/168.
    Devuelve (ES, LS, cola) por actividad.
    """
    f = cp.cal.P / 168.0
    n = len(cp.acts)
    order = cp.topological_order()

    def dur(i):
        a = cp.acts[i]
        d = min(m.duration for m in a.modes)
        return d if a.labor else d * f

    def lag(e):
        return e.min_lag * (f if e.calendar else 1.0)

    es = [0.0] * n
    for i in order:
        a = cp.acts[i]
        v = max(cp.cal.W(a.release_c) if a.release_c else 0, cp.cut_w)
        if a.fixed is not None:
            v = a.fixed.ws if a.fixed.ws is not None else cp.cal.W(a.fixed.cs)
        for ei in a.preds:
            e = cp.edges[ei]
            di, dj = dur(e.i), dur(i)
            if e.type == PrecedenceType.FS:
                v = max(v, es[e.i] + di + lag(e))
            elif e.type == PrecedenceType.SS:
                v = max(v, es[e.i] + lag(e))
            elif e.type == PrecedenceType.FF:
                v = max(v, es[e.i] + di + lag(e) - dj)
            else:
                v = max(v, es[e.i] + lag(e) - dj)
        # materiales: primer lote
        for m in a.modes[:1]:
            for mk, _ in m.mats:
                lots = cp.mats[mk].lots
                if lots:
                    v = max(v, min(t for t, _ in lots))
        es[i] = v
    tail = [0.0] * n
    for i in reversed(order):
        a = cp.acts[i]
        t = dur(i)
        for ei in a.succs:
            e = cp.edges[ei]
            if e.type == PrecedenceType.FS:
                t = max(t, dur(i) + lag(e) + tail[e.j])
            elif e.type == PrecedenceType.SS:
                t = max(t, lag(e) + tail[e.j])
            else:
                t = max(t, dur(i) + lag(e) + tail[e.j] - dur(e.j))
        tail[i] = t
    H = max((es[i] + tail[i] for i in range(n)), default=0.0)
    ls = [H - tail[i] for i in range(n)]
    return es, ls, tail


def precedence_lower_bound(cp: CompiledProblem) -> int:
    """Cota inferior valida (calendario exacto) relajando recursos y materiales.

    Usa por actividad la menor duracion entre modos y el menor desfase entre modos.
    """
    cal = cp.cal
    n = len(cp.acts)
    cs = [0] * n
    ce = [0] * n
    ws = [0] * n
    we = [0] * n
    for i in cp.topological_order():
        a = cp.acts[i]
        if a.fixed is not None:
            f = a.fixed
            cs[i], ce[i] = f.cs, f.ce
            ws[i] = f.ws if f.ws is not None else 0
            we[i] = f.we if f.we is not None else 0
            continue
        d = min(m.duration for m in a.modes)
        if a.labor:
            lb = max(cal.W(a.release_c) if a.release_c else 0, cp.cut_w)
        else:
            lb = max(a.release_c, cp.cut_c)
        for ei in a.preds:
            e = cp.edges[ei]
            lag = e.min_lag
            if e.calendar:
                xs = {PrecedenceType.FS: ce[e.i] + lag, PrecedenceType.SS: cs[e.i] + lag}.get(e.type)
                xe = {PrecedenceType.FF: ce[e.i] + lag, PrecedenceType.SF: cs[e.i] + lag}.get(e.type)
                if a.labor:
                    lb = max(lb, min_ws_for_calendar_start(cal, xs) if xs is not None
                             else min_we_for_calendar_end(cal, xe) - d)
                else:
                    lb = max(lb, xs if xs is not None else xe - d)
            else:
                v = {PrecedenceType.FS: we[e.i] + lag, PrecedenceType.SS: ws[e.i] + lag,
                     PrecedenceType.FF: we[e.i] + lag - d, PrecedenceType.SF: ws[e.i] + lag - d}[e.type]
                lb = max(lb, v)
        if a.labor:
            ws[i], we[i] = lb, lb + d
            cs[i], ce[i] = cal.T_start(lb), cal.T_end(lb + d)
        else:
            cs[i], ce[i] = lb, lb + d
    return max(ce, default=0)


def _labor_tails(cp: CompiledProblem) -> list[int]:
    """Horas laborales minimas que deben ejecutarse DESPUES del termino de cada actividad
    (cadena de sucesoras FS con desfase >= 0; los procesos fisicos aportan 0, cota valida)."""
    tail = [0] * len(cp.acts)
    for i in reversed(cp.topological_order()):
        best = 0
        for ei in cp.acts[i].succs:
            e = cp.edges[ei]
            if e.type != PrecedenceType.FS or e.min_lag < 0:
                continue
            b = cp.acts[e.j]
            d = min(m.duration for m in b.modes) if b.labor and b.fixed is None else 0
            lag = e.min_lag if not e.calendar else 0
            best = max(best, lag + d + tail[e.j])
        tail[i] = best
    return tail


def _labor_heads(cp: CompiledProblem) -> list[int]:
    """Indice laboral minimo de inicio por precedencias (relajando recursos)."""
    head = [0] * len(cp.acts)
    for i in cp.topological_order():
        a = cp.acts[i]
        v = max(cp.cal.W(a.release_c) if a.release_c else 0, cp.cut_w)
        for ei in a.preds:
            e = cp.edges[ei]
            if e.type != PrecedenceType.FS or e.min_lag < 0:
                continue
            b = cp.acts[e.i]
            d = min(m.duration for m in b.modes) if b.labor and b.fixed is None else 0
            lag = e.min_lag if not e.calendar else 0
            v = max(v, head[e.i] + d + lag)
        head[i] = v
    return head


def resource_lower_bound(cp: CompiledProblem) -> int:
    """Cota por recurso con cabeza y cola: toda la carga W_r ocurre despues del menor inicio
    posible de sus actividades y la ultima de ellas deja al menos la menor cola laboral."""
    best = 0
    heads, tails = _labor_heads(cp), _labor_tails(cp)
    for r in cp.res:
        load = 0
        hmin, tmin = None, None
        for a in cp.acts:
            if not a.labor or (a.fixed is not None and a.fixed.completed):
                continue
            if a.fixed is not None:
                m = a.modes[a.fixed.mode_k]
                q = sum(u.qty * max(0, u.offset + u.dur - max(u.offset, a.fixed.done_h))
                        for u in m.usages if u.r == r.idx)
                if q:
                    # carga en curso: puede ocurrir desde el corte, la cabeza es cut_w
                    load += q
                    hmin = cp.cut_w
                    tmin = tails[a.idx] if tmin is None else min(tmin, tails[a.idx])
                continue
            q = min(sum(u.qty * u.dur for u in m.usages if u.r == r.idx) for m in a.modes)
            if q == 0:
                continue
            load += q
            # el uso puede terminar antes que la actividad: cola desde el fin de la actividad
            hmin = heads[a.idx] if hmin is None else min(hmin, heads[a.idx])
            tmin = tails[a.idx] if tmin is None else min(tmin, tails[a.idx])
        cap = r.cap + r.extra_max
        if load == 0:
            continue
        if cap == 0:
            return 10**9
        need = math.ceil(load / cap)
        start = max(cp.cut_w, hmin if hmin is not None else cp.cut_w)
        best = max(best, cp.cal.T_end(start + need + (tmin or 0)))
    return best


def makespan_lower_bound(cp: CompiledProblem) -> int:
    return max(precedence_lower_bound(cp), resource_lower_bound(cp))
