"""Regresión HO-P6: «El hormigón del piso 6 viene atrasado 20 días» devolvía solo el pasivo.

Causa medida (scripts/diagnostico_ho_p6.py, docs/motor/diagnostico_ho_p6.md):
1. El plazo global de la corrida (time_budget_s = 5) dejaba a CP-SAT de A1 unos 4,7 s de los 6 s
   configurados; las variantes S1/S2 y la referencia sin contingencia quedaban sin tiempo.
2. Sin tiempo para mejorar, el mejor candidato de A1 era la semilla pasiva: el mismo programa que A0
   con el rótulo «Reprogramación verificada».
3. canal.opciones deduplicaba por (plazo, costo, cambios) y quedaba solo «Mantener orden vigente», sin
   explicar que no hubo mejora en el tiempo dado. Esa misma firma podía ocultar un programa distinto.

Datos ficticios del caso base; sin LLM.
"""
from types import SimpleNamespace

import pytest

from constructiq.agents.orchestrator import Orchestrator
from constructiq.domain.integrity import schedule_hash
from constructiq.domain.models import VerificationStatus

from .api import nueva_sesion
from .canal import nota_calculo, opciones
from .config import ConfigCalculo
from .reporte import MensajeTerreno

FRASE = "El hormigón del piso 6 viene atrasado {dias} días"


# ---- Piezas sin solver -------------------------------------------------------------------------
def _prog(*inicios, gap=None):
    acts = [SimpleNamespace(activity_id=f"T{k}", mode_id="m", start_h=s, end_h=s + 8) for k, s in enumerate(inicios)]
    return SimpleNamespace(project_version=0, activities=acts, extra_units={}, gap=gap,
                           verification_status=VerificationStatus.PASSED)


def _alt(aid, prog, mk=100, costo=0, cambios=3, perturbacion=10, label=None, **kw):
    return SimpleNamespace(id=aid, label=label or aid, schedule=prog, makespan_h=mk, cost_clp=costo,
                           n_changes=cambios, disruption=perturbacion, approvable=True, dominated=False,
                           economics={}, risks=[], same_schedule_as=None, **kw)


def _propuesta(alts, recomendada, trace=(), pasivo=120):
    return SimpleNamespace(alternatives=alts, recommended_id=recomendada, baseline_makespan_h=90,
                           passive_makespan_h=pasivo, trace=list(trace))


def test_el_mismo_programa_con_otro_nombre_es_una_sola_decision():
    a0 = _alt("A0", _prog(0, 10), label="Mantener orden vigente (pasivo)")
    a1 = _alt("A1", _prog(0, 10), label="Reprogramación verificada")
    assert Orchestrator.mark_same_schedule([a0, a1]) == {"A1": "A0"}
    assert a1.same_schedule_as == "A0" and not a1.approvable and a0.approvable
    assert any("Mismo programa que A0" in r for r in a1.risks)
    ejec, expl = Orchestrator.mark_pareto([a0, a1])
    assert ejec == ["A0"] and expl == [] and a1.dominated          # la repetida no compite en ningún frente
    assert Orchestrator.recommend([a0, a1], None) == "A0"           # el pasivo queda como referencia
    assert [o.alternativa_id for o in opciones(_propuesta([a0, a1], "A0"))] == ["A0"]


def test_mismos_indicadores_con_otra_secuencia_se_ofrecen_los_dos():
    """Antes la firma (plazo, costo, cambios) ocultaba el segundo programa."""
    a1 = _alt("A1", _prog(0, 10), perturbacion=12)
    s1 = _alt("S1", _prog(0, 12), perturbacion=7)
    assert Orchestrator.mark_same_schedule([a1, s1]) == {}
    salida = opciones(_propuesta([a1, s1], "A1"))
    assert [o.alternativa_id for o in salida] == ["A1", "S1"]
    assert salida[0].huella != salida[1].huella
    assert (salida[0].perturbacion_h, salida[1].perturbacion_h) == (12, 7)
    assert salida[0].huella == schedule_hash(a1.schedule)[:12]


def _decision(**detalle):
    base = dict(cp_sat_omitido=False, limite_s=4.7, optimo_demostrado=False, mejora_vs_pasivo_h=0)
    return {"type": "decision", "action": "reprogramacion_resultado", "detail": {**base, **detalle}}


def test_nota_sin_mejora_no_dice_que_el_atraso_sea_inevitable():
    nota = nota_calculo(_propuesta([], None, [_decision()]))
    assert "no encontró un programa que termine antes" in nota and "en 5 s de cálculo" in nota
    assert "No está demostrado que el atraso sea inevitable" in nota
    nota = nota_calculo(_propuesta([], None, [_decision(cp_sat_omitido=True, limite_s=0.0)]))
    assert "sin tiempo para CP-SAT" in nota
    sin_atraso = nota_calculo(_propuesta([], None, [_decision()], pasivo=90))
    assert "ya cumple el término" in sin_atraso and "inevitable" not in sin_atraso


def test_nota_distingue_optimo_demostrado_de_factible_por_tiempo():
    demostrado = nota_calculo(_propuesta([], None, [_decision(optimo_demostrado=True)]))
    assert "óptimo demostrado" in demostrado
    factible = nota_calculo(_propuesta([], None, [_decision(mejora_vs_pasivo_h=48, limite_s=20)]))
    assert "mejor programa encontrado en 20 s" in factible and "no está demostrado" in factible
    assert nota_calculo(_propuesta([], None, [])) is None


def test_nota_de_recuperacion_rapida_no_dice_sin_tiempo_ni_optimo():
    """Con recuperación rápida y respuesta inmediata, CP-SAT general se omite por haber recuperado."""
    d = _decision(origen="CP-SAT:recuperacion_rapida", cp_sat_omitido=True, limite_s=0.0,
                  motivo_omision="recuperacion_completa", mejora_vs_pasivo_h=168,
                  recuperacion_rapida=dict(estado="FEASIBLE", limite_s=2.0, usado_s=1.2))
    nota = nota_calculo(_propuesta([], None, [d]))
    assert "búsqueda rápida en 1.2 s" in nota and "no agrega costo" in nota
    assert "sin tiempo" not in nota and "No está demostrado" in nota and "óptimo demostrado" not in nota


def test_la_config_de_la_demo_deja_a_cp_sat_su_tiempo():
    """time_budget_s también limita a A1, que corre primero: debe cubrir cp_time_s y lo previo."""
    from .config import MARGEN_PREVIO_A1_S
    c = ConfigCalculo()
    assert c.a1_recibe_cp_time and c.time_budget_s >= c.cp_time_s + MARGEN_PREVIO_A1_S


# ---- Escenario HO-P6 por la ruta real del chat ---------------------------------------------------
# 6 pisos y CP-SAT con límite en tiempo determinista: la línea base es reproducible.
SEIS_PISOS = dict(pisos=6, baseline_s=30,
                  motor_cfg=dict(cp_time_s=30, hypothesis_cp_time_s=1, max_hypotheses=1,
                                 cp_deterministic_time=1.0))


def _chat(sesion, dias, mid="HO-P6"):
    r = sesion.recibir(MensajeTerreno(mensaje_id=mid, remitente="jefe_obra", texto=FRASE.format(dias=dias)))
    propuesta = sesion.motor.proposals[r.propuesta_id] if r.propuesta_id else None
    return r, propuesta


def _invariantes(r, propuesta):
    """Lo que el chat nunca debe hacer, encuentre o no el motor una mejora."""
    assert r.estado == "propuesta" and r.lote_id == "HO-P6"
    alts = {a.id: a for a in propuesta.alternatives}
    huellas = [o.huella for o in r.alternativas]
    assert len(huellas) == len(set(huellas))                          # ninguna decisión repetida
    assert "A0" in [o.alternativa_id for o in r.alternativas]         # el pasivo, como referencia
    for a in alts.values():
        if a.same_schedule_as is not None:
            assert schedule_hash(a.schedule) == schedule_hash(alts[a.same_schedule_as].schedule)
            assert not a.approvable and a.id not in [o.alternativa_id for o in r.alternativas]
    a1 = alts["A1"]
    if a1.makespan_h >= propuesta.passive_makespan_h:                 # sin mejora: se explica
        assert r.nota_calculo and "no encontró" in r.nota_calculo and r.nota_calculo in r.texto
    assert r.descartadas == []                                        # HO-P6: sin veto logístico


def test_ho_p6_sin_tiempo_para_cp_sat_se_explica_y_no_repite_el_pasivo():
    """La falla de la demo, forzada: el plazo global se agota antes de CP-SAT."""
    sesion = nueva_sesion(**SEIS_PISOS, time_budget_s=0.01)
    r, propuesta = _chat(sesion, 20)
    _invariantes(r, propuesta)
    decision = next(t["detail"] for t in propuesta.trace if t.get("action") == "reprogramacion_resultado")
    assert decision["cp_sat_omitido"] and decision["limite_s"] == 0.0 and not decision["optimo_demostrado"]
    a1 = next(a for a in propuesta.alternatives if a.id == "A1")
    if a1.same_schedule_as == "A0":
        assert propuesta.recommended_id != "A1"
        assert "sin tiempo para CP-SAT" in r.nota_calculo


def test_ho_p6_con_tiempo_la_reprogramacion_se_ofrece_y_es_verificada():
    sesion = nueva_sesion(**SEIS_PISOS, time_budget_s=60)
    r, propuesta = _chat(sesion, 20)
    _invariantes(r, propuesta)
    a1 = next(a for a in propuesta.alternatives if a.id == "A1")
    assert a1.schedule.verification_status == VerificationStatus.PASSED
    if a1.makespan_h < propuesta.passive_makespan_h:                  # recupera plazo: se ofrece
        assert a1.same_schedule_as is None and "A1" in [o.alternativa_id for o in r.alternativas]
    decision = next(t["detail"] for t in propuesta.trace if t.get("action") == "reprogramacion_resultado")
    assert decision["limite_s"] == 30 and not decision["cp_sat_omitido"]


@pytest.mark.parametrize("dias", [3, 10])
def test_ho_p6_otros_atrasos_cumplen_los_invariantes(dias):
    sesion = nueva_sesion(**SEIS_PISOS, time_budget_s=5)
    r, propuesta = _chat(sesion, dias, mid=f"HO-P6-{dias}")
    if r.estado == "sin_cambios":
        return
    _invariantes(r, propuesta)


def test_a1_recibe_cp_time_segun_plazo_global():
    from .config import MARGEN_PREVIO_A1_S, ConfigCalculo
    assert ConfigCalculo().a1_recibe_cp_time
    assert not ConfigCalculo(time_budget_s=5, cp_time_s=6, hypothesis_cp_time_s=2).a1_recibe_cp_time
    assert ConfigCalculo(time_budget_s=6 + MARGEN_PREVIO_A1_S, cp_time_s=6).a1_recibe_cp_time
    # con LLM activo cuenta el plazo sin la reserva de redacción (10 − 2 = 8 < 8 + 1,5)
    con_llm = ConfigCalculo(llm_activo=True)
    assert con_llm.calculo_s == 8 and not con_llm.a1_recibe_cp_time
    assert ConfigCalculo(time_budget_s=12, llm_activo=True).a1_recibe_cp_time
