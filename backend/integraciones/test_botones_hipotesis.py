"""Botones de hipótesis, motivo de lo que no se evaluó y opción única cuando nada gana días al pasivo.

Sin solver: propuestas y trazas sintéticas con la forma que deja el orquestador. Lo medido con la
grúa de 5 días (12 pisos) está en el README, sección «Ajustar, análisis del agente y diagnóstico».
"""
from types import SimpleNamespace

from .analisis import NO_APLICA, hipotesis_aplicables, nota_alternativa
from .canal import NOMBRE_MANTENER, SesionTerreno, opciones
from .test_ho_p6 import _alt, _prog, _propuesta


def _decision(accion, **detalle):
    return {"type": "decision", "action": accion, "detail": detalle}


def _recurso(rid, tipo, nombre, costo_hora=0):
    return SimpleNamespace(id=rid, type=SimpleNamespace(value=tipo), name=nombre, cost_per_hour_clp=costo_hora,
                           extra_units_evidence_required=["cotizacion_subcontrato"], extra_units_evidence_provided=[])


PROYECTO = SimpleNamespace(resources=[_recurso("mol", "CREW", "Cuadrilla moldaje"),
                                      _recurso("hor", "CREW", "Cuadrilla hormigonado"),
                                      _recurso("grua", "EQUIPMENT", "Liebherr 78 EC-17")],
                           activities=[])
CFG = SimpleNamespace(max_hypotheses=3, expedite_premium_clp=1_500_000, expedite_advance_h=72)


def _sesion(proyecto=PROYECTO, vetos=None):
    """Lo que _lo_que_dice_la_traza usa de la sesión: el proyecto del motor."""
    s = SimpleNamespace(motor=SimpleNamespace(ws=SimpleNamespace(project=proyecto)))
    s._variante = lambda i: SesionTerreno._variante(s, i)
    s._hay_tarifas = lambda: SesionTerreno._hay_tarifas(s)
    s._vetos = lambda p: vetos or {}
    return s


def _traza(propuesta, tipo, vetos=None):
    return SesionTerreno._lo_que_dice_la_traza(_sesion(vetos=vetos), propuesta, tipo)


# ---------------------------------------------------------------------- 1. motivo correcto
def test_tiempo_agotado_dice_el_motivo_real_y_no_dice_evalue():
    """Grúa de 5 días con el plazo normal: el investigador eligió hipótesis y se quedó sin tiempo."""
    p = _propuesta([_alt("A1", _prog(0), hypothesis_id=None)], "A1", trace=[
        _decision("hipotesis_seleccionadas", ids=["H-crew-mol", "H-crew-hor", "H-shift"]),
        _decision("detencion", reason="tiempo de calculo agotado")])
    texto = _traza(p, "add_crew")
    assert texto == "No evalué cuadrilla adicional: se acabó el tiempo de cálculo antes de evaluarla."
    assert not texto.startswith("Evalué") and "pedido 6" not in texto


def test_evaluada_sin_mejora_nombra_las_cuadrillas():
    p = _propuesta([_alt("A1", _prog(0), hypothesis_id=None)], "A1", trace=[
        _decision("hipotesis_evaluada", id="H-crew-hor", G_H=0, premium=0, missing=["cotizacion_subcontrato"]),
        _decision("hipotesis_evaluada", id="H-crew-mol", G_H=0, premium=0, missing=["cotizacion_subcontrato"]),
        _decision("sin_mejoras", detail="ninguna hipotesis mejora el plazo")])
    assert _traza(p, "add_crew") == ("Evalué cuadrilla adicional (Cuadrilla hormigonado, Cuadrilla moldaje): "
                                     "ninguna acorta el término respecto de la reprogramación.")


def test_evaluada_con_mejora_dice_donde_queda_el_termino_y_por_que_no_se_ofrece():
    """Turno extendido en la grúa: termina antes que el programa vigente, sin tarifa y sin acuerdo."""
    faltan = ["acuerdo_trabajadores", "autorizacion_horario_municipal"]
    h1 = _alt("H1", _prog(5), mk=90 - 82 * 24, hypothesis_id="H-shift", missing_evidence=faltan)
    h1.approvable = False
    p = _propuesta([_alt("A1", _prog(0), mk=90 + 6 * 24, hypothesis_id=None), h1], "A1", trace=[
        _decision("hipotesis_evaluada", id="H-shift", G_H=88 * 24, premium=0, missing=faltan),
        _decision("detencion", reason="recuperacion suficiente")])
    # En el chat, lo que recupera del imprevisto (pasivo +7 en la grúa); el «82 días antes» va al panel.
    p.passive_makespan_h = 90 + 7 * 24
    assert _traza(p, "extended_shift") == (
        "Evalué turno extendido: recuperaría los 7 días de atraso (detalle en «Ver análisis del agente»); "
        "costo sin dato: el caso no trae el costo horario de las cuadrillas. No se ofrece como opción hasta "
        "confirmar: acuerdo trabajadores, autorizacion horario municipal.")
    assert "82 días" not in _traza(p, "extended_shift")
    assert nota_alternativa(h1, 90) == (
        "El motor aplica el turno extendido a toda la obra restante, no solo a los días del imprevisto: el "
        "término quedaría 82 días antes del programa vigente. Con un turno acotado a una ventana de días el "
        "resultado sería otro (pedido al motor).")
    assert nota_alternativa(_alt("A1", _prog(0), hypothesis_id=None), 90) is None
    # Medido en la grúa de 5 días: además adelanta losas antes de que llegue HL-P2 (veto logístico).
    assert _traza(p, "extended_shift", vetos={"H1": [{"motivo": "HL-P2 llega después"}]}).endswith(
        "No se ofrece como opción: usaría material antes de su llegada (detalle abajo) y falta confirmar "
        "acuerdo trabajadores, autorizacion horario municipal.")


# ---------------------------------------------------------------------- 2. botones con sentido
def test_aplicables_salen_de_la_cadena_critica_con_la_regla_del_orquestador():
    """Cuadrillas en la cadena: cuadrilla adicional; turno extendido siempre es candidato. Sin lotes ni
    modos CONV_B/HRI_B: proveedor, material y despacho no aplican."""
    cadena = _decision("restricciones_activas", length=6, causes={"RESOURCE": 5, "PRECEDENCE": 1},
                       resources={"mol": 3, "hor": 1, "grua": 1}, lots={}, unavailability_hits=0)
    # El investigador eligió solo cuadrillas (max_hypotheses): el turno extendido sigue aplicando.
    seleccion = _decision("hipotesis_seleccionadas", ids=["H-crew-mol", "H-crew-hor"])
    p = _propuesta([], None, trace=[cadena, seleccion])
    assert hipotesis_aplicables(p, PROYECTO, CFG) == {"add_crew", "extended_shift"}
    # Sin proyecto o sin cadena: las seleccionadas. Sin investigador activado: ninguna.
    assert hipotesis_aplicables(p) == {"add_crew"}
    assert hipotesis_aplicables(_propuesta([], None, trace=[_decision("omitido", reason="x")])) == set()


def test_no_aplica_tiene_un_texto_unico():
    assert NO_APLICA == "No aplica a este imprevisto"


# ---------------------------------------------------------------------- 4. opciones repetidas
def test_recomendada_con_los_mismos_dias_que_el_pasivo_deja_una_sola_opcion():
    a0 = _alt("A0", _prog(0, 10), mk=90 + 6 * 24, label="Mantener orden vigente (pasivo)")
    a1 = _alt("A1", _prog(0, 12), mk=90 + 6 * 24, label="Reprogramación verificada")
    p = _propuesta([a0, a1], "A1", pasivo=90 + 6 * 24)
    motivos = {}
    salida = SesionTerreno._sin_repetir_el_pasivo(opciones(p), motivos)
    assert [(o.opcion, o.alternativa_id, o.nombre, o.recomendada, o.dias_atraso) for o in salida] == [
        (1, "A0", NOMBRE_MANTENER, False, 6)]
    assert motivos == {"A1": "mismo atraso que mantener el programa actual"}


def test_si_la_recomendada_gana_dias_se_ofrecen_las_dos():
    a0 = _alt("A0", _prog(0, 10), mk=90 + 7 * 24, label="Mantener orden vigente (pasivo)")
    a1 = _alt("A1", _prog(0, 12), mk=90 + 6 * 24, label="Reprogramación verificada")
    p = _propuesta([a0, a1], "A1", pasivo=90 + 7 * 24)
    motivos = {}
    salida = SesionTerreno._sin_repetir_el_pasivo(opciones(p), motivos)
    assert [(o.alternativa_id, o.recomendada) for o in salida] == [("A1", True), ("A0", False)] and motivos == {}
