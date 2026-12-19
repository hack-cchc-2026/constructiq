"""Calibracion constructiva: cuadrillas desde el JSON y cota de capacidad entre pisos."""
import copy
import json
from pathlib import Path

import pytest

from constructiq.adapters.caso_base_adapter import (CasoBaseAssumptions, build_from_caso_base, capacity_cycle_bound,
                                                    crews_needed)

DATA = json.loads((Path(__file__).resolve().parents[3] / "data" / "caso_base.json").read_text())


def _proj(cuadrillas=None, override=None, pisos=2):
    d = copy.deepcopy(DATA)
    d["demo"]["pisos_tipo"] = pisos
    if cuadrillas is not None:
        d["recursos"]["cuadrillas"] = {"valor": cuadrillas, "fuente": "test"}
    return build_from_caso_base(d, CasoBaseAssumptions(crews_per_kind=override))[0]


def caps(p):
    return {r.id: r.capacity for r in p.resources if r.id in ("enf", "mol", "hor", "ret")}


def test_json_crews_change_capacities():
    assert caps(_proj()) == {"enf": 1, "mol": 1, "hor": 1, "ret": 1}  # total 4 = 1 por especialidad
    assert caps(_proj(8)) == {"enf": 2, "mol": 2, "hor": 2, "ret": 2}
    assert caps(_proj({"enfierradura": 3, "moldaje": 3, "hormigonado": 1, "descimbre": 1})) == \
        {"enf": 3, "mol": 3, "hor": 1, "ret": 1}
    assert caps(_proj(8, override=1)) == {"enf": 1, "mol": 1, "hor": 1, "ret": 1}  # el supuesto manda
    with pytest.raises(ValueError):
        _proj({"enfierradura": 2})  # faltan especialidades: no se adivina


def test_capacity_bound_matches_hand_calculation():
    """Enfierradura: muros 5x2 + losas 3x3 = 19 jornadas; con 1 cuadrilla, T_min >= 19 dias."""
    b = capacity_cycle_bound(_proj())
    assert b["work_days_per_floor"]["enf"] == pytest.approx(19)
    assert b["work_days_per_floor"]["mol"] == pytest.approx(19)
    assert b["work_days_per_floor"]["hor"] == pytest.approx(8)
    assert b["work_days_per_floor"]["ret"] == pytest.approx(5)
    assert b["t_min_days"] == pytest.approx(19) and b["binding"] in ("enf", "mol")
    need = crews_needed(_proj(), 8)
    assert need["enf"] == need["mol"] == 3 and need["hor"] == need["ret"] == 1
    assert need["grua"] == 2  # 80 h de grua por piso (supuesto de izajes): 1 grua no alcanza 8 dias
