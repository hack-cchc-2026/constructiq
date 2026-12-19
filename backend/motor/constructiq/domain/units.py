"""Conversion explicita de unidades hacia las unidades canonicas.

Unidades canonicas: tiempo [h], volumen [m3], masa [kg], longitud [m], area [m2],
moneda [CLP]. Toda conversion queda registrada en el informe de mapeo.
"""

from __future__ import annotations

_TIME = {"h": 1.0, "hr": 1.0, "hrs": 1.0, "hora": 1.0, "horas": 1.0, "hour": 1.0, "hours": 1.0,
         "min": 1 / 60, "minuto": 1 / 60, "minutos": 1 / 60, "minutes": 1 / 60,
         "d": 24.0, "dia": 24.0, "dias": 24.0, "día": 24.0, "días": 24.0, "day": 24.0, "days": 24.0,
         "jornada": 8.0, "jornadas": 8.0, "semana": 168.0, "semanas": 168.0, "week": 168.0}
_VOLUME = {"m3": 1.0, "m³": 1.0, "l": 1e-3, "lt": 1e-3, "litro": 1e-3, "litros": 1e-3}
_MASS = {"kg": 1.0, "t": 1000.0, "ton": 1000.0, "tonelada": 1000.0, "toneladas": 1000.0, "g": 1e-3}
_LENGTH = {"m": 1.0, "ml": 1.0, "cm": 0.01, "mm": 0.001, "km": 1000.0}
_AREA = {"m2": 1.0, "m²": 1.0, "cm2": 1e-4, "ha": 1e4}

DIMENSIONS = {"time": (_TIME, "h"), "volume": (_VOLUME, "m3"), "mass": (_MASS, "kg"),
              "length": (_LENGTH, "m"), "area": (_AREA, "m2")}


class UnitError(ValueError):
    pass


def dimension_of(unit: str) -> str | None:
    u = unit.strip().lower()
    for dim, (table, _) in DIMENSIONS.items():
        if u in table:
            return dim
    return None


def to_canonical(value: float, unit: str) -> tuple[float, str]:
    u = unit.strip().lower()
    dim = dimension_of(u)
    if dim is None:
        raise UnitError(f"unidad desconocida: {unit!r}")
    table, canon = DIMENSIONS[dim]
    return value * table[u], canon


def hours(value: float, unit: str = "h") -> float:
    v, canon = to_canonical(value, unit)
    if canon != "h":
        raise UnitError(f"{unit} no es una unidad de tiempo")
    return v


def celsius_to_kelvin(t_c: float) -> float:
    return t_c + 273.15
