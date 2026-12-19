"""Proveedores LLM intercambiables (opcionales).

El motor funciona sin LLM. Las credenciales se leen de variables de entorno
(NVIDIA_API_KEY, GROQ_API_KEY, OLLAMA_HOST); nunca se incluyen en el codigo. Si el proveedor falla, el
orquestador continua con el comportamiento determinista y lo registra en la traza.
"""

from __future__ import annotations

import json
import os
import time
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
    name = "openai-compatible"

    # Circuito: tras FALLOS_MAX fallos seguidos no se llama al proveedor durante ENFRIAMIENTO_S;
    # cada llamada en ese lapso falla al instante y rige el respaldo determinista.
    FALLOS_MAX = 3
    ENFRIAMIENTO_S = 60.0

    def __init__(self, base_url: str, model: str, api_key: str | None):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        # Tope de tokens de salida por llamada (CONSTRUCTIQ_LLM_MAX_TOKENS, defecto 512).
        self.max_tokens = int(os.environ.get("CONSTRUCTIQ_LLM_MAX_TOKENS", "512"))
        self._client = None  # httpx.Client reutilizado: evita abrir una conexion TLS por llamada
        self._fallos = 0
        self._abierto_hasta = 0.0

    def extra_body(self) -> dict[str, Any]:
        """Campos adicionales del proveedor para cada petición (ninguno por defecto)."""
        return {}

    def _cliente(self):
        if self._client is None:
            import httpx
            self._client = httpx.Client()
        return self._client

    def chat(self, messages, tools=None, timeout_s=30.0):
        try:
            import httpx  # noqa: F401
        except ImportError as exc:  # pragma: no cover
            raise LLMError("httpx no instalado") from exc
        if time.monotonic() < self._abierto_hasta:
            raise LLMError(f"proveedor LLM ({self.name}) en pausa tras {self.FALLOS_MAX} fallos seguidos")
        body: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": 0,
                                "max_tokens": self.max_tokens}
        body.update(self.extra_body())
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        t0 = time.perf_counter()
        try:
            r = self._cliente().post(f"{self.base_url}/chat/completions", json=body, headers=headers,
                                     timeout=timeout_s)
            r.raise_for_status()
            data = r.json()
            msg = data["choices"][0]["message"]
        except Exception as exc:  # red, cuota, formato
            self._fallos += 1
            if self._fallos >= self.FALLOS_MAX:
                self._abierto_hasta = time.monotonic() + self.ENFRIAMIENTO_S
            # Solo el tipo de excepcion: el texto podria arrastrar cabeceras con la credencial.
            raise LLMError(f"fallo del proveedor LLM ({self.name}): {type(exc).__name__}") from exc
        self._fallos = 0
        latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        calls = []
        for tc in msg.get("tool_calls") or []:
            try:
                args = json.loads(tc["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {"__invalid_json__": tc["function"].get("arguments")}
            calls.append({"id": tc.get("id"), "name": tc["function"]["name"], "arguments": args})
        usage = data.get("usage") or {}
        # Latencia y tokens medidos en cada llamada real; no se estiman.
        # "model": el que declara la respuesta del proveedor (el configurado si no lo informa).
        return {"content": msg.get("content"), "tool_calls": calls, "model": data.get("model") or self.model,
                "finish_reason": data["choices"][0].get("finish_reason"), "latency_ms": latency_ms,
                "usage": {k: usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens") if k in usage}}


class GroqProvider(_OpenAICompatible):
    name = "groq"

    def __init__(self, model: str | None = None):
        key = os.environ.get("GROQ_API_KEY")
        if not key:
            raise LLMError("GROQ_API_KEY no definida")
        super().__init__("https://api.groq.com/openai/v1", model or os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile"), key)


# Roles del "sistema de modelos": cada rol puede usar un modelo distinto de la misma familia.
NVIDIA_ROLES = {
    "chat": "NVIDIA_CHAT_MODEL",            # interpretacion, consultas, explicacion
    "decision": "NVIDIA_DECISION_MODEL",    # clasificacion y enrutamiento (fase 2)
    "reasoning": "NVIDIA_REASONING_MODEL",  # investigacion compleja / multimodal (fase 3)
}


class NvidiaProvider(_OpenAICompatible):
    """Modelos Nemotron servidos por NVIDIA NIM (API compatible con OpenAI).

    No hay modelo por defecto: el identificador se toma de la variable del rol, para no
    depender de un nombre que no hayamos verificado en el catalogo de NVIDIA.
    """

    name = "nvidia"

    def __init__(self, role: str = "chat", model: str | None = None):
        if role not in NVIDIA_ROLES:
            raise LLMError(f"rol NVIDIA desconocido: {role}")
        key = os.environ.get("NVIDIA_API_KEY")
        if not key:
            raise LLMError("NVIDIA_API_KEY no definida")
        model = model or os.environ.get(NVIDIA_ROLES[role])
        if not model:
            raise LLMError(f"{NVIDIA_ROLES[role]} no definida")
        self.role = role
        base = os.environ.get("NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1")
        super().__init__(base, model, key)

    def extra_body(self) -> dict[str, Any]:
        """Nemotron 3.5 razona por defecto y, con el tope de tokens, puede gastarlos todos en
        ``reasoning_content`` y devolver ``content`` vacío (medido con Lightning el 2026-12-19). El
        agente solo necesita redacción y selección breves: se desactiva salvo ``NVIDIA_THINKING=1``.
        El prefijo de sistema ``/no_think`` no lo desactivó en esa medición."""
        if os.environ.get("NVIDIA_THINKING") == "1":
            return {}
        return {"chat_template_kwargs": {"enable_thinking": False}}


class OllamaProvider(_OpenAICompatible):
    name = "ollama"

    def __init__(self, model: str | None = None):
        host = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
        super().__init__(f"{host}/v1", model or os.environ.get("OLLAMA_MODEL", "llama3.1"), None)


def provider_from_env(role: str = "chat") -> LLMProvider:
    """Proveedor segun CONSTRUCTIQ_LLM. Si falta configuracion, NullProvider (respaldo determinista)."""
    choice = os.environ.get("CONSTRUCTIQ_LLM", "none").lower()
    try:
        if choice == "nvidia":
            return NvidiaProvider(role)
        if choice == "groq":
            return GroqProvider()
        if choice == "ollama":
            return OllamaProvider()
    except LLMError:
        pass
    return NullProvider()
