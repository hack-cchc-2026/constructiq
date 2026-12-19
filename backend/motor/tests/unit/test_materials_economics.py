import math

import numpy as np
import pytest

from constructiq.materials.concrete import (
    SYNTHETIC_MIXES, arrhenius_age, equivalent_release_time, fit_hyperbolic, nurse_saul, release_time, strength,
)
from constructiq.optimization.economics import evaluate, hypothesis_effect, recovery_metrics
from constructiq.optimization.pareto import dominates, non_dominated, weighted_lexicographic_coefficient


def test_arrhenius_reference_temperature_is_identity():
    te = arrhenius_age([20.0] * 10)
    assert te[-1] == pytest.approx(10.0)


def test_arrhenius_uses_kelvin_and_is_monotone_in_temperature():
    cold, hot = arrhenius_age([5.0] * 24)[-1], arrhenius_age([35.0] * 24)[-1]
    assert cold < 24 < hot
    expected = 24 * math.exp(-40000 / 8.314462618 * (1 / 278.15 - 1 / 293.15))
    assert cold == pytest.approx(expected)


def test_nurse_saul():
    assert nurse_saul([20, 20], datum_c=-10)[-1] == 60


def test_high_early_strength_releases_earlier_but_never_approvable():
    est = equivalent_release_time(SYNTHETIC_MIXES["CONV"], SYNTHETIC_MIXES["HRI"], 48, 15)
    assert est.t_release_h < 48 and not est.approvable
    assert any("no autoriza" in n for n in est.notes)


def test_release_time_not_reached():
    assert release_time(SYNTHETIC_MIXES["CONV"], 1000).t_release_h is None


def test_calibration_recovers_parameters():
    mix = SYNTHETIC_MIXES["HRI"]
    te = np.array([6, 12, 24, 48, 72, 168, 336.0])
    f = strength(mix, te)
    cal = fit_hyperbolic(te, f, t0_grid=np.linspace(0, 5, 51))
    assert cal.su_mpa == pytest.approx(mix.su_mpa, rel=0.02) and cal.r2 > 0.999


def test_economics_formulas():
    e = evaluate(makespan_h=12, premium_clp=100_000, c0_h=13, passive_h=16, daily_cost_clp=2_400_000)
    assert e.recovered_h == 1 and e.benefit_clp == pytest.approx(1 / 24 * 2_400_000 - 100_000)
    assert e.breakeven_daily_cost_clp == pytest.approx(2_400_000)
    e2 = evaluate(12, 100_000, 12, 16, None)
    assert e2.breakeven_daily_cost_clp is None and e2.benefit_clp is None
    assert recovery_metrics(10336, 10504, 10360)["recovered_pct"] == pytest.approx(85.714, rel=1e-3)
    eff = hypothesis_effect(100, 130, 95, 110)
    assert eff["G_H"] == 20 and eff["M_H"] == 15


def test_pareto_dominance():
    pts = [(10, 5, 1), (10, 5, 1), (9, 7, 1), (11, 6, 2), (10, 4, 3)]
    assert dominates((10, 4, 1), (10, 5, 1)) and not dominates((10, 5, 1), (10, 5, 1))
    nd = non_dominated(pts)
    assert 3 not in nd and set(nd) == {0, 2, 4}
    with pytest.raises(OverflowError):
        weighted_lexicographic_coefficient(2**40, 2**30)
