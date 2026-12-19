"""Evaluacion tecnico-economica de alternativas.

B_i = (C0 - Ci)/24 * Cd - P_i         (tiempos en horas)
Cd_equilibrio = 24 P_i / (C0 - Ci)    (solo si C0 > Ci)

C0: termino de la mejor alternativa factible SIN prima; Ci: termino evaluado;
Cd: costo diario efectivamente evitable; P_i: prima incremental.
Sin Cd informado no se atribuyen ahorros (beneficio = None).
"""

from __future__ import annotations

from pydantic import BaseModel


class Economics(BaseModel):
    premium_clp: int
    recovered_h: int  # vs mejor alternativa sin prima (C0 - Ci)
    recovered_vs_passive_h: int
    cost_per_hour_clp: float | None
    cost_per_day_clp: float | None
    benefit_clp: float | None
    breakeven_daily_cost_clp: float | None
    committed_clp: int
    budget_remaining_clp: int | None
    notes: list[str] = []


def evaluate(makespan_h: int, premium_clp: int, c0_h: int, passive_h: int, daily_cost_clp: int | None,
             committed_clp: int = 0, budget_limit_clp: int | None = None) -> Economics:
    rec = c0_h - makespan_h
    notes = []
    cph = cpd = ben = be = None
    if rec > 0:
        cph = premium_clp / rec
        cpd = 24 * premium_clp / rec
        be = 24 * premium_clp / rec
    elif premium_clp > 0:
        notes.append("prima sin recuperacion de plazo respecto de la mejor alternativa sin prima")
    if daily_cost_clp is not None:
        ben = rec / 24 * daily_cost_clp - premium_clp
    else:
        notes.append("sin costo diario evitable informado: no se atribuye beneficio economico")
    remaining = None if budget_limit_clp is None else budget_limit_clp - committed_clp - premium_clp
    return Economics(premium_clp=premium_clp, recovered_h=rec, recovered_vs_passive_h=passive_h - makespan_h,
                     cost_per_hour_clp=cph, cost_per_day_clp=cpd, benefit_clp=ben, breakeven_daily_cost_clp=be,
                     committed_clp=committed_clp + premium_clp, budget_remaining_clp=remaining, notes=notes)


def recovery_metrics(baseline_h: int, passive_h: int, optimized_h: int) -> dict:
    impact = passive_h - baseline_h
    recovered = passive_h - optimized_h
    return {"baseline_h": baseline_h, "passive_h": passive_h, "optimized_h": optimized_h,
            "impact_h": impact, "recovered_h": recovered,
            "recovered_pct": (100.0 * recovered / impact) if impact > 0 else None,
            "residual_delay_h": optimized_h - baseline_h}


def hypothesis_effect(c_b0: int, c_b1: int, c_h0: int, c_h1: int) -> dict:
    """G_H = C_B1 - C_H1 (ganancia total); M_H = (C_B1-C_B0) - (C_H1-C_H0) (mitigacion atribuible)."""
    return {"C_B0": c_b0, "C_B1": c_b1, "C_H0": c_h0, "C_H1": c_h1,
            "G_H": c_b1 - c_h1, "M_H": (c_b1 - c_b0) - (c_h1 - c_h0),
            "general_improvement_h": c_b0 - c_h0}
