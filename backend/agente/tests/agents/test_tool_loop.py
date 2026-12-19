"""Bucle de herramientas del LLM: permisos, validacion, limites y respaldo determinista."""
import json

from constructiq.agents.llm import LLMError
from constructiq.agents.tool_loop import parse_json_answer, run_tool_loop, tools_for
from constructiq.agents.tools import Workspace, build_registry
from constructiq.domain.models import ApprovalStatus, DisruptionEvent, EventType
from constructiq.examples.synthetic_building import BuildingParams, build_project
from constructiq.planning.replanning import EngineConfig
from constructiq.storage.service import ReplanningService

FAST = EngineConfig(cp_time_s=2, hypothesis_cp_time_s=1, n_orders=4, epsilon_steps_h=(48,), max_hypotheses=2)


class Scripted:
    """LLM falso: devuelve respuestas guionizadas y registra lo que recibe."""
    name = "scripted"

    def __init__(self, script):
        self.script = list(script)
        self.seen = []

    def chat(self, messages, tools=None, timeout_s=30.0):
        self.seen.append({"messages": list(messages), "tools": [t["function"]["name"] for t in tools or []]})
        step = self.script.pop(0) if self.script else {"content": "fin", "tool_calls": []}
        if callable(step):
            step = step(messages, tools)
        if isinstance(step, Exception):
            raise step
        return step


def call(name, **args):
    return {"content": None, "tool_calls": [{"id": f"c-{name}", "name": name, "arguments": args}]}


def _reg():
    return build_registry(Workspace(project=build_project(BuildingParams(floors=1))))


def test_only_permitted_tools_are_exposed():
    reg = _reg()
    names = {t["function"]["name"] for t in tools_for(reg, {"read"})}
    assert "get_project_state" in names and "verify_schedule" not in names


def test_loop_handles_forbidden_invalid_and_valid_calls():
    reg = _reg()
    llm = Scripted([call("verify_schedule", schedule_key="x"), call("get_activity_details"),
                    call("get_project_state"), {"content": '{"ok": true}', "tool_calls": []}])
    r = run_tool_loop(llm, reg, "investigador", {"read"}, "sys", "user")
    assert not r.fell_back and parse_json_answer(r.content) == {"ok": True}
    assert [c["ok"] for c in r.tool_calls] == [False, False, True]
    tool_msgs = [m for m in llm.seen[-1]["messages"] if m["role"] == "tool"]
    assert "no disponible" in tool_msgs[0]["content"] and "error" in tool_msgs[1]["content"]
    assert "verify_schedule" not in llm.seen[0]["tools"]


def test_loop_step_limit_and_provider_failure_fall_back():
    reg = _reg()
    r = run_tool_loop(Scripted([call("get_project_state")] * 10), reg, "x", {"read"}, "s", "u", max_steps=3)
    assert r.fell_back and r.steps == 3
    r = run_tool_loop(Scripted([LLMError("caida")]), reg, "x", {"read"}, "s", "u")
    assert r.fell_back and "caida" in r.error


def test_parse_json_answer():
    assert parse_json_answer('texto ```json\n{"seleccion": ["a"]}\n```') == {"seleccion": ["a"]}
    assert parse_json_answer("sin json") is None


def _svc(llm):
    p = build_project(BuildingParams(floors=1, wall_sectors=2, slab_sectors=1))
    s = ReplanningService(p, FAST, llm=llm)
    s.generate_baseline(time_s=1)
    return s


EVENT = [DisruptionEvent(id="E", type=EventType.RESOURCE_UNAVAILABLE, effective_h=0,
                         magnitude={"resource_id": "grua", "start_h": 0, "end_h": 30}, evidence=["doc"],
                         confidence=0.9)]


def test_llm_selects_only_catalog_hypotheses():
    def answer(messages, tools):
        cat = json.loads(messages[1]["content"])["catalogo"]
        pick = cat[-1]["id"]
        return {"content": json.dumps({"seleccion": ["H-INVENTADA", pick], "motivo": "prueba"}), "tool_calls": []}

    llm = Scripted([call("get_project_state"), answer])
    s = _svc(llm)
    prop = s.submit_events(EVENT, cut_h=0)
    assert prop.status == ApprovalStatus.PROPOSED
    sel = next(t for t in prop.trace if t.get("action") == "llm_seleccion")
    assert sel["detail"]["ids_rechazados"] == ["H-INVENTADA"] and len(sel["detail"]["seleccion"]) == 1
    # toda alternativa aprobable sigue verificada por el verificador independiente
    assert all(a.schedule.verification_status.value == "PASSED" for a in prop.alternatives if a.approvable)


def test_invalid_llm_answer_falls_back_to_deterministic_selection():
    s = _svc(Scripted([{"content": "no se", "tool_calls": []}]))
    prop = s.submit_events(EVENT, cut_h=0)
    assert prop.status == ApprovalStatus.PROPOSED
    assert any(t.get("action") == "llm_seleccion_descartada" for t in prop.trace)


def test_loop_acumula_latencia_y_tokens_medidos():
    from constructiq.agents.tool_loop import LoopResult

    r = LoopResult("ok", 2, llm_calls=[{"latency_ms": 120.5, "usage": {"total_tokens": 30}},
                                       {"latency_ms": 80.0, "usage": {}}])
    assert r.llm_latency_ms == 200.5 and r.llm_tokens == 30


def test_plazo_global_limita_cada_paso_y_corta_sin_llamar():
    import time
    reg = _reg()
    llm = Scripted([call("get_project_state")] * 5)
    r = run_tool_loop(llm, reg, "x", {"read"}, "s", "u", deadline=time.perf_counter() - 1)
    assert r.fell_back and "plazo" in r.error and llm.seen == []

    pasos = []

    class Medido(Scripted):
        def chat(self, messages, tools=None, timeout_s=30.0):
            pasos.append(timeout_s)
            return super().chat(messages, tools, timeout_s)

    run_tool_loop(Medido([{"content": "{}", "tool_calls": []}]), reg, "x", {"read"}, "s", "u",
                  timeout_s=20, deadline=time.perf_counter() + 3)
    assert pasos and 0 < pasos[0] <= 3


def test_ultimo_paso_sin_herramientas_pide_la_respuesta_final():
    """Un modelo que solo consulta igual termina con una respuesta validable en el último paso."""
    from constructiq.agents.tool_loop import FINAL_PROMPT
    llm = Scripted([call("get_project_state"), call("get_project_state"), {"content": '{"seleccion": []}'}])
    r = run_tool_loop(llm, _reg(), "investigador", {"read"}, "s", "u", max_steps=3)
    assert not r.fell_back and r.content == '{"seleccion": []}' and r.steps == 3
    assert llm.seen[-1]["tools"] == [] and llm.seen[-1]["messages"][-1]["content"] == FINAL_PROMPT
    assert llm.seen[0]["tools"]  # los pasos anteriores sí ofrecen herramientas


def test_comunicador_no_recibe_cantidades():
    seen = []

    class Espia:
        name = "espia"

        def chat(self, messages, tools=None, timeout_s=30.0):
            seen.append(messages)
            return {"content": "sin seleccion", "tool_calls": []}

    prop = _svc(Espia()).submit_events(EVENT, cut_h=0)
    assert prop.status == ApprovalStatus.PROPOSED
    texto = next(m for m in seen if "NO escribas numeros" in m[0]["content"])[1]["content"]
    from constructiq.agents.orchestrator import _QTY
    assert "[cifra]" in texto and not _QTY.findall(texto.replace("[cifra]", ""))
    assert "[Cifras verificadas]" in prop.summary and any(ch.isdigit() for ch in prop.summary)
