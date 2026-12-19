"""Frente de Pareto: un costo no cotizado (0 CLP) no domina a una alternativa ejecutable."""
from types import SimpleNamespace

from constructiq.agents.orchestrator import Orchestrator
from constructiq.domain.models import VerificationStatus


def _alt(i, mk, cost, approvable=True, cost_known=True, ok=True, disruption=0):
    econ = {} if cost_known else {"cost_known": False}
    st = VerificationStatus.PASSED if ok else VerificationStatus.FAILED
    return SimpleNamespace(id=i, makespan_h=mk, cost_clp=cost, disruption=disruption, approvable=approvable,
                           economics=econ, dominated=None, schedule=SimpleNamespace(verification_status=st))


def test_costo_no_cotizado_no_domina_a_la_ejecutable():
    a1 = _alt("A1", 9560, 0)                                           # ejecutable, 0 CLP real
    h1 = _alt("H1", 9368, 0, approvable=False, cost_known=False)       # cuadrilla sin cotizar
    ejec, expl = Orchestrator.mark_pareto([a1, h1])
    assert ejec == ["A1"] and not a1.dominated                         # antes: H1 la dominaba
    assert expl == ["H1"] and not h1.dominated


def test_frente_ejecutable_y_vetadas():
    a0 = _alt("A0", 9704, 0)
    a1 = _alt("A1", 9560, 0)
    s1 = _alt("S1", 9560, 0, disruption=3)
    v = _alt("V", 9000, 0, ok=False)
    ejec, _ = Orchestrator.mark_pareto([a0, a1, s1, v])
    assert ejec == ["A1"] and a0.dominated and s1.dominated and v.dominated


def test_exploratorias_se_comparan_por_plazo_y_perturbacion():
    h1 = _alt("H1", 9368, 0, approvable=False, cost_known=False)
    h2 = _alt("H2", 9314, 77_013_345, approvable=False)                # con cotizacion, falta evidencia
    _, expl = Orchestrator.mark_pareto([h1, h2])
    assert expl == ["H2"] and h1.dominated
