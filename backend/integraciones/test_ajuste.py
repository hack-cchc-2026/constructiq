"""Condiciones del jefe de obra: montos, intención de tope y lo que no se entiende (pedido 8)."""
import pytest

pytest.importorskip("constructiq.agents.feedback")
from constructiq.agents.feedback import FeedbackConstraints, parse_feedback

from .ajuste import combinar, frase, fuera_de_condiciones, interpretar, tipo_hipotesis


@pytest.mark.parametrize("texto, monto, fragmento", [
    ("hasta 800 mil", 800_000, "hasta 800 mil"),
    ("Hasta 800.000", 800_000, "Hasta 800.000"),
    ("máximo $800.000", 800_000, "máximo $800.000"),
    ("No puedo gastar más de 800 mil", 800_000, "No puedo gastar más de 800 mil"),
    ("tope de 2 millones", 2_000_000, "tope de 2 millones"),
    ("presupuesto de 1,5 millones", 1_500_000, "presupuesto de 1,5 millones"),
    ("un millón como máximo", 1_000_000, "un millón como máximo"),
    ("Tengo un presupuesto adicional de 500.000 CLP", 500_000, "presupuesto adicional de 500.000 CLP"),
    ("800 lucas máximo", 800_000, "800 lucas máximo"),
    ("hasta 2.5 millones", 2_500_000, "hasta 2.5 millones"),
    ("sin costo adicional", 0, "sin costo adicional"),
])
def test_montos_y_tope(texto, monto, fragmento):
    a = interpretar(texto)
    assert a.pregunta is None and a.aplicable
    assert a.restricciones.max_incremental_cost_clp == monto
    assert a.fragmento_monto == fragmento and fragmento in texto  # el monto sale del texto
    assert a.no_entendido == []


def test_parse_feedback_sigue_leyendo_mal_los_miles():
    """El arreglo vive en integraciones: si el motor lo corrige, esta prueba avisa que ya no hace falta."""
    assert parse_feedback("hasta 800 mil").max_incremental_cost_clp == 800
    assert interpretar("hasta 800 mil").restricciones.max_incremental_cost_clp == 800_000


def test_condicion_aplicada_en_castellano():
    a = interpretar("No puedo gastar más de 800 mil y sin horas extra")
    assert a.condiciones == ["costo adicional ≤ $800.000", "sin turno extendido"]
    assert a.restricciones.forbid_kinds == ["extended_shift"]
    assert frase(a.condiciones) == "costo adicional ≤ $800.000 y sin turno extendido"


def test_el_resto_lo_interpreta_parse_feedback():
    a = interpretar("No puedo contratar otra cuadrilla. Hasta 800 mil.")
    assert a.restricciones.forbid_kinds == ["add_crew"] and a.restricciones.max_incremental_cost_clp == 800_000


def test_el_monto_no_se_confunde_con_una_prohibicion():
    """«no puedo gastar más de 800 mil en cuadrillas» pone un tope; no prohíbe la cuadrilla."""
    a = interpretar("No puedo gastar más de 800 mil en cuadrillas")
    assert a.restricciones.forbid_kinds == [] and a.restricciones.max_incremental_cost_clp == 800_000


@pytest.mark.parametrize("texto, en_pregunta", [
    ("como 800", "«como 800»"),
    ("hasta 800", "«hasta 800»"),
    ("hasta $800", "«hasta $800»"),
    ("presupuesto de 1,5", "«presupuesto de 1,5»"),
    ("hasta 800 mil o 1 millón", "$800.000, $1.000.000"),
    ("la grúa cuesta 800 mil", "¿$800.000 es el tope"),
])
def test_ambiguo_se_pregunta(texto, en_pregunta):
    a = interpretar(texto)
    assert a.pregunta and en_pregunta in a.pregunta
    assert not a.aplicable and a.condiciones == []
    assert a.restricciones.max_incremental_cost_clp is None


@pytest.mark.parametrize("texto", ["hasta el viernes", "hasta 2 días", "hasta un 10%", "hasta las 8",
                                   "no más de 3 cuadrillas al mismo tiempo"])
def test_no_son_montos(texto):
    a = interpretar(texto)
    assert a.restricciones.max_incremental_cost_clp is None and a.pregunta is None


def test_lo_que_no_se_entiende_se_dice():
    a = interpretar("Hasta 800 mil; tiene que terminar antes del 30 de mayo")
    assert a.restricciones.max_incremental_cost_clp == 800_000
    assert a.no_entendido == ["tiene que terminar antes del 30 de mayo"]
    assert a.restricciones.unparsed == a.no_entendido


def test_sin_nada_que_aplicar():
    a = interpretar("hola, revisa de nuevo")
    assert not a.aplicable and a.pregunta is None and a.no_entendido == ["hola, revisa de nuevo"]


def test_las_condiciones_se_acumulan():
    primera = interpretar("hasta 800 mil").restricciones
    segunda = interpretar("sin horas extra").restricciones
    junta = combinar(primera, segunda)
    assert junta.max_incremental_cost_clp == 800_000 and junta.forbid_kinds == ["extended_shift"]
    assert combinar(junta, interpretar("hasta 1 millón").restricciones).max_incremental_cost_clp == 1_000_000


class _Alt:
    def __init__(self, cost_clp, hypothesis_id=None, economics=None, makespan_h=100):
        self.cost_clp, self.hypothesis_id, self.makespan_h = cost_clp, hypothesis_id, makespan_h
        self.economics = economics or {}


def test_fuera_de_condiciones():
    fc = FeedbackConstraints(max_incremental_cost_clp=800_000, forbid_kinds=["add_crew"])
    assert fuera_de_condiciones(_Alt(0), fc) == []
    assert fuera_de_condiciones(_Alt(900_000), fc) == ["cuesta $900.000, sobre el tope de $800.000"]
    assert fuera_de_condiciones(_Alt(0, "H-crew-enf"), fc) == ["usa cuadrilla adicional"]
    no_cotizada = _Alt(0, "H-shift", {"cost_known": False})
    assert fuera_de_condiciones(no_cotizada, fc) == ["su costo no está cotizado y el tope es $800.000"]
    assert fuera_de_condiciones(_Alt(900_000), None) == []


def test_tipo_de_hipotesis_desde_su_id():
    assert [tipo_hipotesis(h) for h in ("H-crew-enf", "H-supplier-B", "H-expedite-HO-P2", "H-material-HRI",
                                         "H-shift", "A1", None)] == [
        "add_crew", "supplier_change", "expedite_lot", "material_option", "extended_shift", None, None]
