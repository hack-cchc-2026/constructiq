"""Calendario laboral y tiempo fisico.

Dos escalas relacionadas:
- tiempo calendario ``t`` (horas continuas desde el inicio del proyecto);
- indice laboral ``w`` (numero de horas laborales transcurridas).

Funciones (periodicas con periodo semanal de 168 h y ``P`` horas laborales):
- ``W(t)``       horas laborales en [0, t). Primera hora laboral >= t tiene indice W(t).
- ``T_start(w)`` instante calendario en que comienza la hora laboral w (0-based).
- ``T_end(w)``   instante calendario en que se completan w horas laborales (w >= 1).

Una actividad laboral divisible con duracion productiva d que comienza en la hora
laboral ``ws`` ocupa el intervalo laboral [ws, ws+d) y en calendario va de
T_start(ws) a T_end(ws+d). Esto satisface sum_{t=s}^{e-1} A(t) = d.
Un proceso fisico cumple e = s + d.
"""

from __future__ import annotations

from datetime import datetime
from functools import cached_property

from constructiq.domain.models import CalendarSpec

WEEK_H = 168


class WorkCalendar:
    def __init__(self, spec: CalendarSpec, start: datetime):
        self.spec = spec
        self.start = start
        mask = [False] * WEEK_H
        for day, wins in spec.weekly_windows.items():
            for w in wins:
                for h in range(w.start_hour, w.end_hour):
                    mask[day * 24 + h] = True
        self.mask: list[bool] = mask
        self.P: int = sum(mask)
        if self.P == 0:
            raise ValueError("calendario sin horas laborales")
        # hora de la semana (lunes 00:00 = 0) del instante t=0, truncado a la hora
        self.phase: int = start.weekday() * 24 + start.hour
        self.cum: list[int] = [0] * (WEEK_H + 1)
        for h in range(WEEK_H):
            self.cum[h + 1] = self.cum[h] + (1 if mask[h] else 0)
        self.ts_tab: list[int] = [h for h in range(WEEK_H) if mask[h]]  # len P
        self.te_tab: list[int] = [h + 1 for h in self.ts_tab]
        self.w0: int = self.cum[self.phase]

    # ------------------------------------------------------------------ core maps
    @property
    def is_continuous(self) -> bool:
        return self.P == WEEK_H

    def is_working(self, t: int) -> bool:
        return self.mask[(t + self.phase) % WEEK_H]

    def W(self, t: int) -> int:
        q, r = divmod(t + self.phase, WEEK_H)
        return q * self.P + self.cum[r] - self.w0

    def T_start(self, w: int) -> int:
        q, r = divmod(w + self.w0, self.P)
        return q * WEEK_H + self.ts_tab[r] - self.phase

    def T_end(self, w: int) -> int:
        if w <= 0:
            # 0 horas laborales completadas: por convencion el instante 0
            return 0
        return self.T_start(w - 1) + 1

    def labor_end(self, start_t: int, d: int) -> int:
        """Termino calendario de d horas productivas iniciando en la primera hora laboral >= start_t."""
        ws = self.W(start_t)
        return self.T_end(ws + d) if d > 0 else self.T_start(ws)

    # ------------------------------------------------------------------ indivisible
    @cached_property
    def window_lengths(self) -> list[int]:
        """Largo de las corridas de horas laborales contiguas (circular)."""
        if self.is_continuous:
            return [WEEK_H]
        runs, cur = [], 0
        # rotar para empezar en una hora no laboral
        first_off = self.mask.index(False)
        for k in range(WEEK_H):
            h = (first_off + k) % WEEK_H
            if self.mask[h]:
                cur += 1
            elif cur:
                runs.append(cur)
                cur = 0
        if cur:
            runs.append(cur)
        return runs

    def allowed_start_residues(self, d: int) -> list[int]:
        """Residuos r=(w+w0) mod P tales que las horas laborales r..r+d-1 son contiguas en calendario."""
        if self.is_continuous or d <= 1:
            return list(range(self.P))
        out = []
        for r in range(self.P):
            ok = True
            base = self.ts_tab[r]
            for k in range(1, d):
                rr = r + k
                h = self.ts_tab[rr % self.P] + WEEK_H * (rr // self.P)
                if h != base + k:
                    ok = False
                    break
            if ok:
                out.append(r)
        return out

    def residue(self, w: int) -> int:
        return (w + self.w0) % self.P

    def fits_indivisible(self, ws: int, d: int) -> bool:
        return self.is_continuous or d <= 1 or (self.T_end(ws + d) - self.T_start(ws) == d)

    # ------------------------------------------------------------------ utils
    def to_datetime(self, t: int) -> datetime:
        from datetime import timedelta
        base = self.start.replace(minute=0, second=0, microsecond=0)
        return base + timedelta(hours=t)
