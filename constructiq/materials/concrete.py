"""Madurez del hormigon y estimacion de tiempos de liberacion tecnica.

Metodos (ASTM C1074 como referencia metodologica; los parametros de este modulo son
SINTETICOS y deben calibrarse por mezcla con ensayos):
- Nurse-Saul:   M(t) = sum_j (T_j - T0) dt_j           [°C·h]
- Arrhenius:    t_e = sum_j exp[-Ea/R (1/T_j - 1/T_ref)] dt_j   (T en Kelvin, Ea en J/mol)
- Resistencia-madurez hiperbolica (Carino): f(t_e) = Su k (t_e - t0) / (1 + k (t_e - t0))
- Banda inferior: f_inf = f * (1 - z * cv)   (cv = coeficiente de variacion de la mezcla)

t* = min { t : f_inf(t) >= f_requerida }

ADVERTENCIA: la estimacion NO autoriza el descimbre. La liberacion efectiva requiere
evidencia tecnica (ensayos), revision de cargas/apoyos y aprobacion del profesional
responsable. La resistencia requerida debe venir de antecedentes del proyecto.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
from pydantic import BaseModel, Field

R_GAS = 8.314462618  # J/(mol K)


class MixModel(BaseModel):
    id: str
    description: str = ""
    su_mpa: float = Field(gt=0)  # resistencia limite
    k_per_h: float = Field(gt=0)  # constante de velocidad a T_ref
    t0_h: float = Field(ge=0)  # edad equivalente de inicio de desarrollo
    activation_energy_j_mol: float = Field(default=40_000, gt=0)
    t_ref_c: float = 20.0
    datum_c: float = -10.0  # T0 de Nurse-Saul
    cv: float = Field(default=0.10, ge=0, lt=1)
    z: float = 1.5
    calibrated: bool = False  # True solo con ensayos de la mezcla real
    domain_te_h: tuple[float, float] = (0.0, 28 * 24.0)  # dominio de aplicabilidad
    source: str = "SINTETICO"


# Mezclas sinteticas (NO son datos de proveedores reales)
SYNTHETIC_MIXES: dict[str, MixModel] = {
    "CONV": MixModel(id="CONV", description="Hormigon convencional (sintetico)", su_mpa=30, k_per_h=0.010, t0_h=4),
    "HRI": MixModel(id="HRI", description="Alta resistencia inicial (sintetico)", su_mpa=35, k_per_h=0.025, t0_h=3),
    "ACEL": MixModel(id="ACEL", description="Convencional con acelerante (sintetico)", su_mpa=30, k_per_h=0.016,
                     t0_h=3),
}


def _as_profile(duration_h: float, temperature_c: float | Sequence[float], dt_h: float = 1.0) -> np.ndarray:
    n = int(math.ceil(duration_h / dt_h))
    if isinstance(temperature_c, (int, float)):
        return np.full(n, float(temperature_c))
    arr = np.asarray(temperature_c, dtype=float)
    if len(arr) < n:
        arr = np.concatenate([arr, np.full(n - len(arr), arr[-1])])
    return arr[:n]


def nurse_saul(temps_c: Sequence[float], dt_h: float = 1.0, datum_c: float = -10.0) -> np.ndarray:
    """Indice temperatura-tiempo acumulado M(t) [°C h] (contribuciones negativas truncadas a 0)."""
    t = np.asarray(temps_c, dtype=float)
    return np.cumsum(np.maximum(t - datum_c, 0.0) * dt_h)


def arrhenius_age(temps_c: Sequence[float], dt_h: float = 1.0, ea_j_mol: float = 40_000,
                  t_ref_c: float = 20.0) -> np.ndarray:
    """Edad equivalente acumulada t_e [h] a T_ref. Usa temperaturas absolutas."""
    tk = np.asarray(temps_c, dtype=float) + 273.15
    tref = t_ref_c + 273.15
    if np.any(tk <= 0):
        raise ValueError("temperatura absoluta no positiva")
    return np.cumsum(np.exp(-ea_j_mol / R_GAS * (1.0 / tk - 1.0 / tref)) * dt_h)


def strength(mix: MixModel, te_h: float | np.ndarray) -> np.ndarray:
    x = np.maximum(np.asarray(te_h, dtype=float) - mix.t0_h, 0.0) * mix.k_per_h
    return mix.su_mpa * x / (1.0 + x)


def strength_lower(mix: MixModel, te_h) -> np.ndarray:
    return strength(mix, te_h) * (1.0 - mix.z * mix.cv)


class ReleaseEstimate(BaseModel):
    mix_id: str
    required_mpa: float
    t_release_h: int | None
    te_at_release_h: float | None
    within_domain: bool
    calibrated: bool
    approvable: bool  # nunca True sin calibracion; ademas requiere aprobacion humana
    notes: list[str] = Field(default_factory=list)


def release_time(mix: MixModel, required_mpa: float, temperature_c: float | Sequence[float] = 20.0,
                 max_h: int = 28 * 24) -> ReleaseEstimate:
    """t* = min{t entero : f_inf(t_e(t)) >= f_req} con historial termico horario."""
    temps = _as_profile(max_h, temperature_c)
    te = arrhenius_age(temps, 1.0, mix.activation_energy_j_mol, mix.t_ref_c)
    f = strength_lower(mix, te)
    idx = np.flatnonzero(f >= required_mpa)
    notes = []
    if mix.source == "SINTETICO":
        notes.append("parametros sinteticos: requiere calibracion con ensayos de la mezcla")
    if len(idx) == 0:
        return ReleaseEstimate(mix_id=mix.id, required_mpa=required_mpa, t_release_h=None, te_at_release_h=None,
                               within_domain=False, calibrated=mix.calibrated, approvable=False,
                               notes=notes + ["resistencia requerida no alcanzada en el horizonte"])
    k = int(idx[0])
    t_rel = k + 1  # la hora k completa
    te_r = float(te[k])
    within = mix.domain_te_h[0] <= te_r <= mix.domain_te_h[1]
    if not within:
        notes.append("fuera del dominio de aplicabilidad de la curva")
    return ReleaseEstimate(mix_id=mix.id, required_mpa=required_mpa, t_release_h=t_rel, te_at_release_h=te_r,
                           within_domain=within, calibrated=mix.calibrated,
                           approvable=False, notes=notes + ["la estimacion no autoriza el descimbre"])


def equivalent_release_time(reference: MixModel, alternative: MixModel, reference_wait_h: int,
                            temperature_c: float | Sequence[float] = 15.0) -> ReleaseEstimate:
    """Criterio de equivalencia: la mezcla alternativa debe alcanzar la MISMA resistencia (banda
    inferior) que la mezcla de referencia alcanza al cumplir la espera vigente del proyecto.

    Evita inventar umbrales universales: el umbral se deriva del criterio ya aceptado en obra.
    """
    temps = _as_profile(reference_wait_h, temperature_c)
    te = arrhenius_age(temps, 1.0, reference.activation_energy_j_mol, reference.t_ref_c)
    f_req = float(strength_lower(reference, te[-1]))
    est = release_time(alternative, f_req, temperature_c)
    est.notes.insert(0, f"umbral equivalente {f_req:.2f} MPa = resistencia inferior de {reference.id} a "
                        f"{reference_wait_h} h")
    return est


# ------------------------------------------------------------------ calibracion
class Calibration(BaseModel):
    su_mpa: float
    k_per_h: float
    t0_h: float
    residual_std_mpa: float
    n: int
    r2: float


def fit_hyperbolic(te_h: Sequence[float], f_mpa: Sequence[float],
                   t0_grid: Sequence[float] | None = None) -> Calibration:
    """Ajuste de Carino por linealizacion 1/f = 1/Su + (1/(Su k)) * 1/(te - t0) y busqueda en t0."""
    te = np.asarray(te_h, dtype=float)
    f = np.asarray(f_mpa, dtype=float)
    if len(te) < 4:
        raise ValueError("se requieren al menos 4 ensayos para calibrar")
    grid = t0_grid if t0_grid is not None else np.linspace(0, max(0.0, te.min() - 0.5), 25)
    best = None
    for t0 in grid:
        mask = (te - t0 > 0) & (f > 0)
        if mask.sum() < 3:
            continue
        X = 1.0 / (te[mask] - t0)
        Y = 1.0 / f[mask]
        b, a = np.polyfit(X, Y, 1)
        if a <= 0 or b <= 0:
            continue
        su, k = 1 / a, a / b
        pred = su * k * np.maximum(te - t0, 0) / (1 + k * np.maximum(te - t0, 0))
        sse = float(np.sum((pred - f) ** 2))
        if best is None or sse < best[0]:
            best = (sse, su, k, t0, pred)
    if best is None:
        raise ValueError("no fue posible calibrar la curva")
    sse, su, k, t0, pred = best
    sst = float(np.sum((f - f.mean()) ** 2)) or 1.0
    std = math.sqrt(sse / max(1, len(f) - 3))
    return Calibration(su_mpa=su, k_per_h=k, t0_h=float(t0), residual_std_mpa=std, n=len(f), r2=1 - sse / sst)
