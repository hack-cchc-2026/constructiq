"""Proveedores LLM intercambiables (opcionales).

El motor funciona sin LLM. Las credenciales se leen de variables de entorno
(GROQ_API_KEY, OLLAMA_HOST); nunca se incluyen en el codigo. Si el proveedor falla, el
orquestador continua con el comportamiento determinista y lo registra en la traza.
"""

from __future__ import annotations

import json
import os
from typing import Any, Protocol


class LLMError(RuntimeError):
    pass


class LLMProvider(Protocol):
    name: str

    def chat(self, messages: list[dict], tools: list[dict] | None = None, timeout_s: float = 30.0) -> dict:
        """Devuelve {'content': str|None, 'tool_calls': [{'name': str, 'arguments': dict}]}"""
        ...


class NullProvider:
    """Sin LLM: el sistema opera con agentes deterministas."""

    name = "none"

    def chat(self, messages, tools=None, timeout_s=30.0):
        raise LLMError("sin proveedor LLM configurado")


class _OpenAICompatible:
    def __init__(self, base_url: str, model: str, api_key: str | None):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key

    def chat(self, messages, tools=None, timeout_s=30.0):
        try:
            import httpx
        except ImportError as exc:  # pragma: no cover
            raise LLMError("httpx no instalado") from exc
        body: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": 0}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            r = httpx.post(f"{self.base_url}/chat/completions", json=body, headers=headers, timeout=timeout_s)
            r.raise_for_status()
            msg = r.json()["choices"][0]["message"]
        except Exception as exc:  # red, cuota, formato
            raise LLMError(f"fallo del proveedor LLM: {exc}") from exc
        calls = []
        for tc in msg.get("tool_calls") or []:
            try:
                args = json.loads(tc["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {"__invalid_json__": tc["function"].get("arguments")}
            calls.append({"id": tc.get("id"), "name": tc["function"]["name"], "arguments": args})
        return {"content": msg.get("content"), "tool_calls": calls}


class GroqProvider(_OpenAICompatible):
    name = "groq"

    def __init__(self, model: str | None = None):
        key = os.environ.get("GROQ_API_KEY")
        if not key:
            raise LLMError("GROQ_API_KEY no definida")
        super().__init__("https://api.groq.com/openai/v1", model or os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile"), key)


class OllamaProvider(_OpenAICompatible):
    name = "ollama"

    def __init__(self, model: str | None = None):
        host = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
        super().__init__(f"{host}/v1", model or os.environ.get("OLLAMA_MODEL", "llama3.1"), None)


def provider_from_env() -> LLMProvider:
    choice = os.environ.get("CONSTRUCTIQ_LLM", "none").lower()
    try:
        if choice == "groq":
            return GroqProvider()
        if choice == "ollama":
            return OllamaProvider()
    except LLMError:
        pass
    return NullProvider()
