"""Frente de Pareto de alternativas (plazo, costo, perturbacion).

Distingue entre un frente EXACTO (todos los puntos provienen de subproblemas epsilon
resueltos a optimalidad) y un frente de soluciones NO DOMINADAS OBSERVADAS.
"""

from __future__ import annotations

from collections.abc import Sequence


def dominates(a: Sequence[float], b: Sequence[float]) -> bool:
    """a domina a b (minimizacion): <= en todo y < en al menos una dimension."""
    return all(x <= y for x, y in zip(a, b)) and any(x < y for x, y in zip(a, b))


def non_dominated(points: list[Sequence[float]]) -> list[int]:
    """Indices de los puntos no dominados (duplicados exactos: se conserva el primero)."""
    keep = []
    seen = set()
    for i, p in enumerate(points):
        t = tuple(p)
        if t in seen:
            continue
        if not any(dominates(q, p) for j, q in enumerate(points) if j != i):
            keep.append(i)
            seen.add(t)
    return keep


def front_label(all_optimal: bool, enumerated_epsilon: bool) -> str:
    if all_optimal and enumerated_epsilon:
        return "EXACT_EPSILON_FRONT"
    return "OBSERVED_NON_DOMINATED"


def weighted_lexicographic_coefficient(d_max: int, cmax_ub: int) -> int:
    """Coeficiente de Z = (D_max + 1) C_max + D, con chequeo de desborde (int64)."""
    coef = d_max + 1
    if coef * cmax_ub + d_max >= 2**62:
        raise OverflowError("Z lexicografico ponderado desborda int64: usar optimizacion secuencial")
    return coef
