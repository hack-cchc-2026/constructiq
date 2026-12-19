"""Política adaptativa (interactivo → análisis ampliado) y propuesta ampliada sin sustitución silenciosa."""
import pytest

from constructiq.domain.models import ApprovalStatus

from .api import nueva_sesion
from .canal import Conflicto, SolicitudAmpliado, SolicitudAprobacion, politica_adaptativa
from .reporte import MensajeTerreno
from .test_ho_p6 import SEIS_PISOS, _alt, _prog, _propuesta


def _rr(estado):
    return {"type": "decision", "action": "reprogramacion_resultado",
            "detail": {"recuperacion_rapida": {"estado": estado}}}


def test_politica_no_sugiere_si_recupera_todo_o_no_hay_impacto():
    a1 = _alt("A1", _prog(0), mk=90)
    assert politica_adaptativa(_propuesta([a1], "A1", [_rr("FEASIBLE")]))["sugerir"] is False
    assert politica_adaptativa(_propuesta([a1], "A1", pasivo=90))["sugerir"] is False


def test_politica_sugiere_con_atraso_residual_o_sin_alternativa():
    a1 = _alt("A1", _prog(0), mk=110)
    p = politica_adaptativa(_propuesta([a1], "A1", [_rr("UNKNOWN")]))
    assert p["sugerir"] and "20 h de atraso residual" in p["motivos"][0]
    assert "no está demostrado que no exista" in p["motivos"][1]
    p = politica_adaptativa(_propuesta([a1], "A1", [_rr("INFEASIBLE")]))
    assert "con esas condiciones no existe" in p["motivos"][1]
    assert politica_adaptativa(_propuesta([], None))["motivos"] == ["no hay una alternativa aprobable"]


@pytest.fixture()
def sesion_con_propuesta():
    sesion = nueva_sesion(**SEIS_PISOS, time_budget_s=5)
    r = sesion.recibir(MensajeTerreno(mensaje_id="HO-P6-amp", remitente="jefe_obra",
                                      texto="El hormigón del piso 6 viene atrasado 20 días"))
    assert r.estado == "propuesta" and r.modo_calculo == "interactivo"
    return sesion, r


def test_ampliado_es_otra_propuesta_y_no_reemplaza_a_la_interactiva(sesion_con_propuesta, monkeypatch):
    monkeypatch.setenv("CONSTRUCTIQ_TERRENO_TIEMPO_S", "5")  # el ampliado usa al menos 15 s
    sesion, r = sesion_con_propuesta
    amp = sesion.analisis_ampliado(SolicitudAmpliado(propuesta_id=r.propuesta_id, remitente="jefe_obra"))
    assert amp.modo_calculo == "exhaustivo" and amp.mejora_de == r.propuesta_id
    assert amp.propuesta_id != r.propuesta_id and not amp.analisis_ampliado_sugerido
    original, nueva = sesion.motor.proposals[r.propuesta_id], sesion.motor.proposals[amp.propuesta_id]
    assert original.status == ApprovalStatus.PROPOSED and nueva.status == ApprovalStatus.PROPOSED
    assert original.content_hash != nueva.content_hash
    assert "no la reemplaza" in amp.texto
    # aprobar una deja vencida a la otra (por versión): nunca dos programas aprobados a la vez
    sesion.aprobar(SolicitudAprobacion(propuesta_id=amp.propuesta_id, alternativa_id=amp.alternativas[0].alternativa_id,
                                       remitente="jefe_obra"))
    with pytest.raises(Conflicto):
        sesion.aprobar(SolicitudAprobacion(propuesta_id=r.propuesta_id, alternativa_id=r.alternativas[0].alternativa_id,
                                           remitente="jefe_obra"))
    assert sesion.motor.ws.project.version == 2


def test_ampliado_de_una_propuesta_desconocida_o_vencida_se_rechaza(sesion_con_propuesta):
    sesion, r = sesion_con_propuesta
    with pytest.raises(Conflicto, match="desconocida"):
        sesion.analisis_ampliado(SolicitudAmpliado(propuesta_id="P-no", remitente="jefe_obra"))
    sesion.aprobar(SolicitudAprobacion(propuesta_id=r.propuesta_id, alternativa_id=r.alternativas[0].alternativa_id,
                                       remitente="jefe_obra"))
    with pytest.raises(Conflicto):
        sesion.analisis_ampliado(SolicitudAmpliado(propuesta_id=r.propuesta_id, remitente="jefe_obra"))


def _variantes(sesion, defer):
    sesion.motor.cfg = sesion.motor.cfg.model_copy(update=dict(
        defer_variants=defer, cp_time_s=8, fast_recovery=True, fast_hint="base", fast_recovery_share=0.25,
        fast_recovery_stop=True))
    r = sesion.recibir(MensajeTerreno(mensaje_id=f"HO-P6-dif-{defer}", remitente="jefe_obra",
                                      texto="El hormigón del piso 6 viene atrasado 5 días"))
    p = sesion.motor.proposals[r.propuesta_id]
    diferidas = [t for t in p.trace if t.get("type") == "decision" and t.get("action") == "variantes_diferidas"]
    return r, p, diferidas


def test_variantes_diferidas_solo_con_recuperacion_completa_y_quedan_registradas():
    sesion = nueva_sesion(**SEIS_PISOS, time_budget_s=10)
    r, p, diferidas = _variantes(sesion, True)
    a1 = next(a for a in p.alternatives if a.id == "A1")
    if a1.makespan_h <= p.baseline_makespan_h:  # A1 recupera el término vigente: se difieren
        assert diferidas and not [a for a in p.alternatives if a.id.startswith("S")]
        assert r.analisis_ampliado_sugerido
        assert any("variantes de menor perturbación" in m for m in r.motivos_ampliado)
    else:  # sin recuperación completa no se difiere nada
        assert not diferidas


def test_sin_diferir_no_hay_decision_de_diferimiento():
    sesion = nueva_sesion(**SEIS_PISOS, time_budget_s=10)
    _, _, diferidas = _variantes(sesion, False)
    assert not diferidas


def test_ampliado_de_un_evento_de_grua_recalcula_el_mismo_evento_en_el_motor(monkeypatch):
    """Grúa o clima no pasan por abastecimiento: el ampliado vuelve a calcular ese evento en el motor
    (no las evidencias de abastecimiento) y no reemplaza a la propuesta interactiva."""
    from .test_api import RAPIDO
    monkeypatch.setenv("CONSTRUCTIQ_TERRENO_TIEMPO_S", "5")
    sesion = nueva_sesion(**RAPIDO)
    novedades = len(sesion.svc.novedades)
    r = sesion.recibir(MensajeTerreno(mensaje_id="WA-g1", remitente="jefe_obra",
                                      texto="La grúa no funciona por 10 días"))
    assert r.estado == "propuesta", r.texto
    amp = sesion.analisis_ampliado(SolicitudAmpliado(propuesta_id=r.propuesta_id, remitente="jefe_obra"))
    original, nueva = sesion.motor.proposals[r.propuesta_id], sesion.motor.proposals[amp.propuesta_id]
    assert amp.propuesta_id != r.propuesta_id and amp.mejora_de == r.propuesta_id
    assert nueva.event_ids == original.event_ids and "EV-WA-g1" in nueva.event_ids
    assert original.status == ApprovalStatus.PROPOSED and nueva.status == ApprovalStatus.PROPOSED
    assert nueva.id not in sesion.integracion.revisiones_propuestas  # no salió de Integracion.proponer
    assert len(sesion.svc.novedades) == novedades
    assert any(t.get("tool") == "run_cp_sat" for t in nueva.trace)
    # aprobar la ampliada deja vencida la interactiva
    sesion.aprobar(SolicitudAprobacion(propuesta_id=amp.propuesta_id,
                                       alternativa_id=amp.alternativas[0].alternativa_id, remitente="jefe_obra"))
    with pytest.raises(Conflicto):
        sesion.aprobar(SolicitudAprobacion(propuesta_id=r.propuesta_id,
                                           alternativa_id=r.alternativas[0].alternativa_id, remitente="jefe_obra"))


def test_la_sugerencia_no_alarga_el_chat_sobre_el_limite(sesion_con_propuesta):
    """La sugerencia es opcional en el texto: nunca lo deja sobre MAX_TEXTO_CHAT; el campo estructurado
    la lleva siempre."""
    from .canal import MAX_TEXTO_CHAT
    _, r = sesion_con_propuesta
    assert len(r.texto) < MAX_TEXTO_CHAT and r.texto.endswith("Toca una opción para aprobarla.")
    if "análisis ampliado" in r.texto:
        assert r.analisis_ampliado_sugerido


def test_ampliado_conserva_las_restricciones_del_jefe_de_obra(monkeypatch):
    """E21: «No quiero gastar más de 500.000» → análisis ampliado: el nuevo cálculo conserva el tope."""
    from constructiq.agents.feedback import FeedbackConstraints
    from .test_api import RAPIDO
    monkeypatch.setenv("CONSTRUCTIQ_TERRENO_TIEMPO_S", "5")
    sesion = nueva_sesion(**RAPIDO)
    r = sesion.recibir(MensajeTerreno(mensaje_id="WA-c1", remitente="jefe_obra",
                                      texto="La grúa no funciona por 10 días"))
    assert r.estado == "propuesta", r.texto
    fc = FeedbackConstraints(max_incremental_cost_clp=500_000, source_text="No quiero gastar más de $500.000")
    # la ruta «Ajustar» del chat (PR #27) registra así las restricciones con que se calculó la propuesta
    sesion.motor.proposal_constraints[r.propuesta_id] = fc
    amp = sesion.analisis_ampliado(SolicitudAmpliado(propuesta_id=r.propuesta_id, remitente="jefe_obra"))
    nueva = sesion.motor.proposals[amp.propuesta_id]
    dec = [t for t in nueva.trace if t.get("type") == "decision" and t.get("action") == "restricciones_jefe_obra"]
    assert dec and dec[0]["detail"]["detalle"] == fc.describe()
    assert sesion.motor.proposal_constraints[amp.propuesta_id] == fc
    assert all(not a.approvable for a in nueva.alternatives if a.cost_clp > 500_000)


def test_integracion_registra_las_restricciones_de_su_propuesta():
    from constructiq.agents.feedback import FeedbackConstraints
    from backend.abastecimiento.inventario import Corte
    from backend.abastecimiento.modelos import AtrasoDespacho
    from backend.abastecimiento.test_sensibilidad import _puente
    puente = _puente(pisos=2)
    svc = puente.abastecimiento
    svc.registrar(AtrasoDespacho(lote_id="AC-P2", fecha=svc.hoy, dias=14))
    svc.inventario.registrar(svc, Corte(version_base=0, fecha=svc.hoy, fisico_kg=0, certificado_kg=0,
                                        reservas_kg={}, evidencia_bodega="B"))
    fc = FeedbackConstraints(max_incremental_cost_clp=500_000, source_text="tope")
    r = puente.proponer({"AC-P2": ["SIM-despacho"]}, time_budget_s=10, constraints=fc)
    assert puente.motor.proposal_constraints[r["propuesta"].id] == fc


def test_ajustar_y_luego_ampliado_conserva_las_condiciones_del_jefe(monkeypatch):
    """E21 por el flujo real (#27 + #25): «Ajustar» con un tope de costo y después análisis ampliado
    sobre la propuesta ajustada. El ampliado se calcula con las mismas condiciones y la nueva
    propuesta las hereda para el filtro de opciones."""
    from .canal import SolicitudAjuste
    from .test_api import RAPIDO
    monkeypatch.setenv("CONSTRUCTIQ_TERRENO_TIEMPO_S", "5")
    sesion = nueva_sesion(**RAPIDO)
    r = sesion.recibir(MensajeTerreno(mensaje_id="WA-a1", remitente="jefe_obra",
                                      texto="La grúa no funciona por 10 días"))
    assert r.estado == "propuesta", r.texto
    aj = sesion.ajustar(SolicitudAjuste(mensaje_id="WA-a2", propuesta_id=r.propuesta_id, remitente="jefe_obra",
                                        texto="No quiero gastar más de 500 mil"))
    assert aj.propuesta_id and aj.propuesta_id != r.propuesta_id, aj.texto
    fc = sesion.motor.proposal_constraints[aj.propuesta_id]
    assert fc.max_incremental_cost_clp == 500_000
    amp = sesion.analisis_ampliado(SolicitudAmpliado(propuesta_id=aj.propuesta_id, remitente="jefe_obra"))
    assert amp.mejora_de == aj.propuesta_id and amp.propuesta_id not in (r.propuesta_id, aj.propuesta_id)
    nueva = sesion.motor.proposals[amp.propuesta_id]
    dec = [t for t in nueva.trace if t.get("type") == "decision" and t.get("action") == "restricciones_jefe_obra"]
    assert dec and dec[0]["detail"]["detalle"] == fc.describe()
    assert sesion.condiciones.get(amp.propuesta_id) == sesion.condiciones.get(aj.propuesta_id)
