"""Bucle de herramientas (function calling) para agentes con LLM opcional.

Reglas de seguridad:
- el LLM solo ve las herramientas que el permiso del agente admite (read / compute);
- cada llamada pasa por el ToolRegistry: validacion Pydantic, limite de llamadas, traza;
- un error de herramienta se devuelve al LLM como mensaje, no se propaga;
- se limita el numero de pasos; si el proveedor falla o se agotan los pasos, el resultado
  indica ``fell_back=True`` y el llamador usa su comportamiento determinista;
- el LLM nunca aprueba, compra, contrata ni envia mensajes: esas herramientas no existen.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from constructiq.agents.llm import LLMError, LLMProvider, NullProvider
from constructiq.agents.tools import ToolRegistry

MAX_TOOL_OUTPUT_CHARS = 4000


@dataclass
class LoopResult:
    content: str | None
    steps: int
    tool_calls: list[dict] = field(default_factory=list)
    fell_back: bool = False
    error: str | None = None
    # Medido por llamada al proveedor (vacio si el proveedor no lo informa).
    llm_calls: list[dict] = field(default_factory=list)

    @property
    def llm_latency_ms(self) -> float:
        return round(sum(c.get("latency_ms") or 0 for c in self.llm_calls), 1)

    @property
    def llm_tokens(self) -> int:
        return sum((c.get("usage") or {}).get("total_tokens") or 0 for c in self.llm_calls)


def _to_jsonable(out: Any) -> Any:
    if isinstance(out, BaseModel):
        return out.model_dump(mode="json")
    if isinstance(out, (dict, list, str, int, float, bool)) or out is None:
        return out
    return str(out)


def _dump(out: Any) -> str:
    txt = json.dumps(_to_jsonable(out), ensure_ascii=False, default=str)
    if len(txt) > MAX_TOOL_OUTPUT_CHARS:
        txt = txt[:MAX_TOOL_OUTPUT_CHARS] + "...<truncado>"
    return txt


FINAL_PROMPT = ("No hay mas consultas disponibles. Responde ahora solo con el JSON final pedido, "
                "usando lo que ya consultaste.")


def tools_for(registry: ToolRegistry, permissions: set[str], exclude: set[str] | None = None) -> list[dict]:
    exclude = exclude or set()
    return [s for s in registry.schemas()
            if registry.tools[s["function"]["name"]].permission in permissions
            and s["function"]["name"] not in exclude]


def run_tool_loop(llm: LLMProvider, registry: ToolRegistry, agent: str, permissions: set[str],
                  system: str, user: str, max_steps: int = 6, timeout_s: float = 30.0,
                  exclude_tools: set[str] | None = None, deadline: float | None = None) -> LoopResult:
    """``deadline`` (time.perf_counter): plazo global; cada paso usa a lo mas lo que queda."""
    if isinstance(llm, NullProvider):
        return LoopResult(None, 0, fell_back=True, error="sin proveedor LLM")
    tools = tools_for(registry, permissions, exclude_tools)
    allowed = {t["function"]["name"] for t in tools}
    messages: list[dict] = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    calls: list[dict] = []
    metered: list[dict] = []
    for step in range(1, max_steps + 1):
        paso_s = timeout_s
        if deadline is not None:
            paso_s = min(timeout_s, deadline - time.perf_counter())
            if paso_s <= 0:
                return LoopResult(None, step, calls, fell_back=True, error="plazo global agotado",
                                  llm_calls=metered)
        # Ultimo paso: sin herramientas y con el pedido explicito de la respuesta final, para que el
        # bucle cierre con algo validable en vez de agotar los pasos consultando (medido con
        # Nemotron 3.5 Lightning: encadenaba consultas y no respondia en 6 pasos).
        final = step == max_steps and step > 1 and bool(tools)
        if final:
            messages.append({"role": "user", "content": FINAL_PROMPT})
        try:
            out = llm.chat(messages, tools=None if final else (tools or None), timeout_s=paso_s)
        except LLMError as exc:
            return LoopResult(None, step, calls, fell_back=True, error=str(exc), llm_calls=metered)
        metered.append({k: out[k] for k in ("model", "latency_ms", "usage") if k in out})
        tcs = out.get("tool_calls") or []
        if not tcs:
            return LoopResult(out.get("content"), step, calls, llm_calls=metered)
        if final:  # pidio herramientas igual: no se ejecutan
            break
        messages.append({"role": "assistant", "content": out.get("content") or "",
                         "tool_calls": [{"id": tc.get("id") or f"call_{step}_{k}", "type": "function",
                                         "function": {"name": tc["name"],
                                                      "arguments": json.dumps(tc.get("arguments") or {})}}
                                        for k, tc in enumerate(tcs)]})
        for k, tc in enumerate(tcs):
            name, args = tc["name"], tc.get("arguments") or {}
            rec = {"tool": name, "args": args}
            if name not in allowed:
                result = {"error": f"herramienta no disponible para {agent}: {name}"}
                rec["ok"] = False
            elif "__invalid_json__" in args:
                result = {"error": "argumentos no son JSON valido"}
                rec["ok"] = False
            else:
                try:
                    result = registry.call(name, args, agent=agent, agent_permissions=permissions)
                    rec["ok"] = True
                except Exception as exc:  # permiso, validacion, limite o fallo de la herramienta
                    result = {"error": f"{type(exc).__name__}: {str(exc)[:300]}"}
                    rec["ok"] = False
            calls.append(rec)
            messages.append({"role": "tool", "tool_call_id": tc.get("id") or f"call_{step}_{k}",
                             "content": _dump(result)})
    return LoopResult(None, max_steps, calls, fell_back=True, error="limite de pasos alcanzado", llm_calls=metered)


def parse_json_answer(content: str | None) -> Any:
    """Extrae el primer objeto JSON de la respuesta final (tolera texto o bloque ``` alrededor)."""
    if not content:
        return None
    start = min((i for i in (content.find("{"), content.find("[")) if i >= 0), default=-1)
    if start < 0:
        return None
    dec = json.JSONDecoder()
    try:
        obj, _ = dec.raw_decode(content[start:])
        return obj
    except json.JSONDecodeError:
        return None
