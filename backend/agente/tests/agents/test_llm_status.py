"""Indicador de que intervino en cada propuesta, reserva de tiempo del LLM y proveedor por entorno.

Los LLM de estas pruebas son guiones locales: verifican el cableado, no la calidad de un modelo real.
"""
from constructiq.agents.llm import LLMError, NullProvider
from constructiq.domain.models import ApprovalStatus, DisruptionEvent, EventType
from constructiq.examples.synthetic_building import BuildingParams, build_project
from constructiq.planning.replanning import EngineConfig
from constructiq.storage.service import ReplanningService

FAST = EngineConfig(cp_time_s=2, hypothesis_cp_time_s=1, n_orders=4, epsilon_steps_h=(48,), max_hypotheses=2)
EVENT = [DisruptionEvent(id="E", type=EventType.RESOURCE_UNAVAILABLE, effective_h=0,
                         magnitude={"resource_id": "grua", "start_h": 0, "end_h": 30}, evidence=["doc"],
                         confidence=0.9)]


class Guion:
    """LLM falso: el investigador recibe texto sin JSON; el comunicador, un borrador cualitativo."""
    name = "guion"
    model = "modelo-de-prueba"

    def __init__(self, falla=False):
        self.falla = falla

    def chat(self, messages, tools=None, timeout_s=30.0):
        if self.falla:
            raise LLMError("proveedor caido")
        if "NO escribas numeros" in messages[0]["content"]:
            return {"content": "Conviene revisar la alternativa recomendada con el equipo de obra.",
                    "model": "modelo-que-respondio", "latency_ms": 12.5, "usage": {"total_tokens": 40}}
        return {"content": "sin seleccion", "tool_calls": [], "model": "modelo-que-respondio",
                "latency_ms": 7.5, "usage": {"total_tokens": 10}}


def _svc(llm=None):
    s = ReplanningService(build_project(BuildingParams(floors=1, wall_sectors=2, slab_sectors=1)), FAST, llm=llm)
    s.generate_baseline(time_s=1)
    return s


def test_servicio_sin_configuracion_usa_respaldo_determinista(monkeypatch):
    monkeypatch.delenv("CONSTRUCTIQ_LLM", raising=False)
    s = _svc()
    assert isinstance(s.llm, NullProvider)
    prop = s.submit_events(EVENT, cut_h=0)
    assert prop.llm_status["estado"] == "sin_llm" and prop.llm_status["proveedor"] is None


def test_servicio_con_nvidia_sin_clave_no_finge_ia(monkeypatch):
    monkeypatch.setenv("CONSTRUCTIQ_LLM", "nvidia")
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    assert isinstance(_svc().llm, NullProvider)


def test_llm_activo_declara_modelo_y_mediciones_informadas():
    prop = _svc(Guion()).submit_events(EVENT, cut_h=0)
    assert prop.status == ApprovalStatus.PROPOSED
    st = prop.llm_status
    assert st["estado"] == "llm_activo" and st["proveedor"] == "guion" and st["modelo"] == "modelo-de-prueba"
    assert st["modelos_que_respondieron"] == ["modelo-que-respondio"]
    assert st["llamadas"] == 2 and st["tokens"] == 50 and st["latencia_ms"] == 20.0
    assert st["con_fallas"]  # la seleccion del investigador no traia JSON y se descarto
    metrics = next(t for t in prop.trace if t.get("type") == "run_metrics")
    assert metrics["llm"]["estado"] == "llm_activo"


def test_proveedor_caido_queda_como_respaldo_determinista():
    prop = _svc(Guion(falla=True)).submit_events(EVENT, cut_h=0)
    assert prop.status == ApprovalStatus.PROPOSED
    st = prop.llm_status
    assert st["estado"] == "respaldo_determinista" and st["con_fallas"]
    assert st["llamadas"] == 0 and st["tokens"] is None and st["modelos_que_respondieron"] == []


def test_reserva_tiempo_para_el_comunicador():
    prop = _svc(Guion()).submit_events(EVENT, cut_h=0, time_budget_s=10)
    res = next(t for t in prop.trace if t.get("action") == "reserva_tiempo_llm")
    assert res["detail"]["calculo_s"] == 10 - FAST.llm_reserve_s and res["detail"]["total_s"] == 10
    # presupuesto corto: el calculo conserva al menos la mitad
    prop = _svc(Guion()).submit_events(EVENT, cut_h=0, time_budget_s=3)
    res = next(t for t in prop.trace if t.get("action") == "reserva_tiempo_llm")
    assert res["detail"]["calculo_s"] == 1.5


def test_sin_llm_no_reserva_tiempo():
    prop = _svc(NullProvider()).submit_events(EVENT, cut_h=0, time_budget_s=10)
    assert not any(t.get("action") == "reserva_tiempo_llm" for t in prop.trace)


def test_la_suite_no_usa_un_proveedor_real():
    """conftest.py de la raíz: sin opt-in explícito, el servicio queda con el respaldo determinista."""
    import os
    if os.environ.get("CONSTRUCTIQ_PRUEBAS_CON_LLM") == "1":
        return
    assert os.environ.get("CONSTRUCTIQ_LLM") == "none" and "NVIDIA_API_KEY" not in os.environ
    assert isinstance(_svc().llm, NullProvider)
