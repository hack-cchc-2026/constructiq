"""Textos del chat para la demo: costo total de cada opción, párrafo del ahorro y días del Gantt.

Los tres casos del costo usan propuestas sintéticas con la forma del orquestador (sin solver) y el
``EscenarioAhorro`` real de abastecimiento (42.453,25 UF / 551 días × 50 % × $22.313,43 por UF):
7 días de atraso valen $6.017.190, lo mismo que el párrafo del ahorro.
"""
import re
from decimal import Decimal
from types import SimpleNamespace

import pytest

from backend.abastecimiento.ahorro import EscenarioAhorro

from .canal import ID_PASIVO, NOMBRE_MANTENER, SesionTerreno, opciones
from .gantt import etiqueta
from .test_botones_hipotesis import PROYECTO, _recurso
from .test_ho_p6 import _alt, _prog
from .textos import (dias_de_horas, horas_en_dias, costo_opcion, detalle_ahorro, etiqueta_dias, millones, numero, parrafo_ahorro,
                     termino_texto)

BASE_H = 9000
SIETE_DIAS_H = 7 * 24


def _propuesta(alts, recomendada):
    return SimpleNamespace(alternatives=alts, recommended_id=recomendada, baseline_makespan_h=BASE_H,
                           passive_makespan_h=BASE_H + SIETE_DIAS_H, trace=[])


def _sesion(escenario=EscenarioAhorro(), proyecto=PROYECTO):
    """Lo que _con_costos usa de la sesión: el escenario de ahorro de abastecimiento y el proyecto."""
    s = SimpleNamespace(integracion=SimpleNamespace(abastecimiento=SimpleNamespace(escenario_ahorro=escenario)),
                        motor=SimpleNamespace(ws=SimpleNamespace(project=proyecto)))
    s.costo_diario = lambda: SesionTerreno.costo_diario(s)
    s._hay_tarifas = lambda: SesionTerreno._hay_tarifas(s)
    s.prima_desconocida = lambda a: SesionTerreno.prima_desconocida(s, a)
    s.costo_alternativa = lambda p, a, *d: SesionTerreno.costo_alternativa(s, p, a, *d)
    return s


def _costos(propuesta, sesion=None):
    sesion = sesion or _sesion()
    return {o.alternativa_id: o for o in SesionTerreno._con_costos(sesion, propuesta, opciones(propuesta))}


def _nunca_solo_cero(ops):
    """Una opción con días de atraso nunca muestra solo «$0»: siempre el costo del atraso o que falta."""
    for o in ops.values():
        if o.dias_atraso > 0:
            assert "por atraso" in o.costo_texto or "costo del atraso sin dato" in o.costo_texto, o
            assert not re.fullmatch(r"\$0( extra)?", o.costo_texto), o


def _hormigon_piso_6():
    """«El hormigón del piso 6 viene atrasado 5 días» el 1 de julio: +7 → 0 días a $0."""
    a1 = _alt("A1", _prog(0, 10), mk=BASE_H, costo=0, cambios=9, label="Reprogramación verificada")
    a0 = _alt(ID_PASIVO, _prog(0, 20), mk=BASE_H + SIETE_DIAS_H, costo=0, cambios=222,
              label="Mantener orden vigente (pasivo)")
    return _propuesta([a1, a0], "A1")


# ---------------------------------------------------------------------- (a) hormigón piso 6
def test_hormigon_piso_6_reprogramacion_sin_costo_y_mantener_cuesta_el_atraso():
    ops = _costos(_hormigon_piso_6())
    assert ops["A1"].costo_texto == "$0 extra" and ops["A1"].costo_atraso_clp == 0
    assert ops["A1"].cambios_texto == "9 cambios"
    assert ops["A0"].costo_texto == "≈ $6,0 M por atraso"
    assert ops["A0"].costo_atraso_clp == 6_017_190  # el mismo monto que el párrafo del ahorro
    assert ops["A0"].cambios_texto == "222 partidas se atrasan"
    _nunca_solo_cero(ops)


def test_la_prima_se_suma_al_costo_del_atraso():
    a1 = _alt("A1", _prog(0, 10), mk=BASE_H + 24, costo=800_000, cambios=4)
    a2 = _alt("A2", _prog(0, 12), mk=BASE_H, costo=2_400_000, cambios=6)
    ops = _costos(_propuesta([a1, a2], "A1"))
    assert ops["A1"].costo_texto == "≈ $0,9 M por atraso + $800.000 extra"
    assert ops["A2"].costo_texto == "$2,4 M extra"


def test_mantener_el_programa_cuando_nada_gana_dias():
    """Si la recomendada no termina antes, la única opción es mantener, con «partidas se atrasan»."""
    a0 = _alt(ID_PASIVO, _prog(0, 20), mk=BASE_H + SIETE_DIAS_H, cambios=1)
    a1 = _alt("A1", _prog(0, 10), mk=BASE_H + SIETE_DIAS_H, cambios=5)
    p = _propuesta([a1, a0], "A1")
    s = _sesion()
    ops = SesionTerreno._con_costos(s, p, SesionTerreno._sin_repetir_el_pasivo(opciones(p), {}))
    assert [(o.nombre, o.cambios_texto) for o in ops] == [(NOMBRE_MANTENER, "1 partida se atrasa")]


# ---------------------------------------------------------------------- (b) grúa con turno extendido
def _grua_con_turno(cost_known):
    """Grúa detenida 5 días: la reprogramación recupera 6 de 7 días; el turno extendido (hipótesis,
    sin tarifa de cuadrillas) los recupera todos, con prima desconocida."""
    a1 = _alt("A1", _prog(0, 10), mk=BASE_H + 24, costo=0, cambios=14, label="Reprogramación verificada")
    a0 = _alt(ID_PASIVO, _prog(0, 20), mk=BASE_H + SIETE_DIAS_H, costo=0, cambios=180,
              label="Mantener orden vigente (pasivo)")
    econ = {} if cost_known else {"cost_known": False}
    turno = _alt("H1", _prog(0, 5), mk=BASE_H, costo=0, cambios=300, hypothesis_id="H-shift",
                 label="Turno extendido (L-V +2 h, sab 08-13)")
    turno.economics = econ
    return _propuesta([a1, a0, turno], "A1")


@pytest.mark.parametrize("cost_known", [False, True], ids=["sin_cotizar", "sin_tarifa"])
def test_grua_con_turno_extendido_nunca_muestra_cero_si_la_prima_no_se_conoce(cost_known):
    """Marcada sin cotizar por el motor, o hipótesis en $0 sin costo horario de las cuadrillas."""
    ops = _costos(_grua_con_turno(cost_known))
    assert ops["H1"].costo_texto == "costo extra sin dato"
    assert ops["A1"].costo_texto == "≈ $0,9 M por atraso"
    assert ops["A0"].costo_texto == "≈ $6,0 M por atraso"
    _nunca_solo_cero(ops)


def test_turno_extendido_con_atraso_y_prima_desconocida():
    turno = _alt("H1", _prog(0, 5), mk=BASE_H + 48, costo=0, cambios=3, hypothesis_id="H-shift")
    turno.economics = {"cost_known": False}
    ops = _costos(_propuesta([turno], "H1"))
    assert ops["H1"].costo_texto == "≈ $1,7 M por atraso + costo extra sin dato"


def test_hipotesis_en_cero_con_tarifas_si_es_un_costo_real():
    """Con costo horario de las cuadrillas, $0 en una hipótesis es dato: se muestra «$0 extra»."""
    con_tarifa = SimpleNamespace(resources=[_recurso("mol", "CREW", "Cuadrilla moldaje", costo_hora=25_000)],
                                 activities=[])
    turno = _alt("H1", _prog(0, 5), mk=BASE_H, costo=0, cambios=3, hypothesis_id="H-shift")
    assert _costos(_propuesta([turno], "H1"), _sesion(proyecto=con_tarifa))["H1"].costo_texto == "$0 extra"


# ---------------------------------------------------------------------- (c) sin costo diario
def test_sin_costo_diario_el_atraso_queda_sin_dato():
    ops = _costos(_hormigon_piso_6(), _sesion(escenario=None))
    assert ops["A0"].costo_texto == "costo del atraso sin dato" and ops["A0"].costo_atraso_clp is None
    assert ops["A1"].costo_texto == "$0 extra"
    _nunca_solo_cero(ops)
    ops = _costos(_grua_con_turno(False), _sesion(escenario=None))
    assert ops["H1"].costo_texto == "costo extra sin dato"
    assert ops["A1"].costo_texto == "costo del atraso sin dato"
    _nunca_solo_cero(ops)


@pytest.mark.parametrize("prima,atraso_h,diario,texto", [
    (0, 0, Decimal(1_000_000), "$0 extra"),
    (1_250_000, 0, None, "$1,3 M extra"),
    (None, 0, None, "costo extra sin dato"),
    (0, 168, Decimal("859598.57"), "≈ $6,0 M por atraso"),
    (500_000, 168, None, "costo del atraso sin dato + $500.000 extra"),
    (None, 168, None, "costo del atraso sin dato + costo extra sin dato"),
])
def test_costo_opcion(prima, atraso_h, diario, texto):
    assert costo_opcion(prima, atraso_h, diario)[1] == texto


def test_costo_diario_configurado_tiene_prioridad():
    """Con CONSTRUCTIQ_COSTO_DIARIO_CLP (o el del proyecto) el escenario usa ese monto."""
    ops = _costos(_hormigon_piso_6(), _sesion(escenario=EscenarioAhorro(costo_diario_clp=1_000_000)))
    assert ops["A0"].costo_texto == "≈ $7,0 M por atraso" and ops["A0"].costo_atraso_clp == 7_000_000


# ---------------------------------------------------------------------- límite de 600 caracteres
def test_las_lineas_de_opciones_se_compactan_si_no_caben():
    """Caso medido con 2 pisos (HO-P2, 20 días): con tres opciones el texto llegaba a 629 caracteres."""
    from .canal import MAX_TEXTO_CHAT, _largo_chat, _lineas_opciones
    s1 = _alt("S2", _prog(0, 10), mk=BASE_H + 192, cambios=40, label="Menor perturbacion (plazo <= optimo + 72 h)")
    a0 = _alt(ID_PASIVO, _prog(0, 20), mk=BASE_H + 240, cambios=22, label="Mantener orden vigente (pasivo)")
    a1 = _alt("A1", _prog(0, 12), mk=BASE_H + 192, cambios=40, label="Reprogramación verificada")
    ops = list(_costos(_propuesta([s1, a0, a1], "S2")).values())
    completas, sin_atraso, minimas = (_lineas_opciones(ops, n) for n in range(3))
    assert "8 días de atraso, ≈ $6,9 M por atraso, 40 cambios (otra secuencia) (recomendada)" in completas[0]
    assert completas[2].endswith("10 días de atraso, ≈ $8,6 M por atraso, 22 partidas se atrasan")
    assert sin_atraso[2].endswith("10 días, ≈ $8,6 M por atraso, 22 partidas se atrasan")
    assert "(otra secuencia)" in sin_atraso[0] and "(otra secuencia)" not in minimas[0]
    largo = [_largo_chat(lineas) for lineas in (completas, sin_atraso, minimas)]
    assert largo[0] > largo[1] > largo[2]
    # Nunca se pierde el costo del atraso: en todos los niveles, la opción con atraso lo muestra.
    assert all("por atraso" in l for nivel in (completas, sin_atraso, minimas) for l in nivel)
    assert MAX_TEXTO_CHAT == 600


# ---------------------------------------------------------------------- párrafo del ahorro
def test_parrafo_del_ahorro():
    e = EscenarioAhorro().estimar(BASE_H, BASE_H + SIETE_DIAS_H, BASE_H)
    texto = parrafo_ahorro(e)
    assert texto == "Recuperar los 7 días ahorra unos $6,0 M en gastos generales (supuesto: 50 % evitables)."
    assert "UF" not in texto and "prima" not in texto
    # El detalle en UF va en el panel.
    detalle = detalle_ahorro(e)
    assert detalle == ("Detalle: 7 días × 38,52 UF por día = 269,67 UF, unos $6.017.190 al valor de la UF del "
                       "contrato ($22.313,43). Supuesto: se evita el 50 % de los gastos generales.")
    assert "CLP" not in detalle and "histór" not in detalle


def test_parrafo_del_ahorro_con_costo_diario_provisional_y_sobrecosto():
    e = EscenarioAhorro(costo_diario_clp=1_000_000).estimar(0, 24, 0)
    assert parrafo_ahorro(dict(e, provisional=True)) == (
        "Recuperar el 1 día ahorra unos $1,0 M en gastos generales (supuesto: $1.000.000 diarios). "
        "Estimación provisional.")
    # Los motivos internos de abastecimiento no llegan al detalle que ve la gerencia.
    motivos = ["H1 (Cuadrilla adicional) terminaría 24 h antes, pero falta cotizacion_subcontrato",
               "AC-P1: entrega vencida; el motor la supuso recibida (8 consumo(s))"]
    detalle = detalle_ahorro(dict(e, provisional=True, motivos_provisional=motivos))
    assert detalle.endswith("Estimación provisional: quedan entregas o cotizaciones por confirmar.")
    assert not re.search(r"\d h\b|motor|_|consumo", detalle)
    peor = EscenarioAhorro().estimar(0, 24, 72)
    assert parrafo_ahorro(peor).startswith("La opción atrasa 2 días más: suma unos $1,7 M en gastos generales")


def test_millones_y_numero():
    assert millones(6_017_190) == "$6,0 M" and millones(6_050_000) == "$6,1 M" and millones(0) == "$0,0 M"
    assert numero(Decimal("42453.25"), 2) == "42.453,25" and numero(Decimal("50.0000"), 4) == "50"


# ---------------------------------------------------------------------- Gantt: días redondeados
@pytest.mark.parametrize("horas,texto", [
    (120, "+5 d"), (-48, "−2 d"), (36, "+2 d"), (30, "+1 d"), (12, "+1 d"), (11.5, "<1 d"), (3, "<1 d"),
    (-8, "<1 d"), (-60, "−3 d"), (100.8, "+4 d"),
])
def test_etiqueta_del_gantt_en_dias_redondeados(horas, texto):
    assert etiqueta_dias(horas) == etiqueta(horas) == texto
    assert " h" not in texto and "," not in texto


@pytest.mark.parametrize("horas,texto", [
    (0, "sin cambios"), (168, "+7 días"), (24, "+1 día"), (-36, "−2 días"), (5, "<1 día"), (163, "+7 días"),
])
def test_resumen_del_encabezado_del_gantt(horas, texto):
    assert termino_texto(horas) == texto


@pytest.mark.parametrize("horas,texto", [
    (24, "1 día"), (36, "2 días"), (60, "3 días"), (168, "7 días"), (12, "1 día"), (11.9, "<1 día"), (4, "<1 día"),
])
def test_duracion_en_dias_redondeados(horas, texto):
    assert dias_de_horas(horas) == texto


@pytest.mark.parametrize("antes,despues", [
    ("se mueve el término de obra en 24 h.", "se mueve el término de obra en 1 día."),
    ("en 24.0 h", "en 1 día"), ("en 1,5 h", "en <1 día"), ("+36 h", "+2 días"), ("−60h", "−3 días"),
    ("1.500 h", "63 días"), ("entre 12 h y 48 h", "entre 1 día y 2 días"),
    ("lote A3h", "lote A3h"), ("12 horas", "12 horas"), ("HO-P6", "HO-P6"),
])
def test_cualquier_texto_en_horas_pasa_a_dias(antes, despues):
    assert horas_en_dias(antes) == despues


def test_horas_en_dias_recorre_dicts_y_listas_sin_tocar_claves_ni_numeros():
    datos = {"24 h": ["atrasa 72 h", {"detalle": "6 h"}], "impacto_h": 24, "vacio": None}
    assert horas_en_dias(datos) == {"24 h": ["atrasa 3 días", {"detalle": "<1 día"}], "impacto_h": 24, "vacio": None}
    gg = {"resumen": "Ahorro de 30 h", "resumen_chat": "ahorra unos $1,1 M"}
    assert horas_en_dias({"estimacion_gg": gg, "x": "30 h"}, conservar=frozenset({"estimacion_gg"})) == \
        {"estimacion_gg": gg, "x": "1 día"}
