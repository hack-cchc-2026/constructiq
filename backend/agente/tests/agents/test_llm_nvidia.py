"""Proveedor NVIDIA (Nemotron via NIM) sin red: httpx.Client.post se reemplaza por un doble local.

Estas pruebas no miden calidad ni latencia de un modelo real; solo el contrato del adaptador.
"""

import httpx
import pytest

from constructiq.agents import llm
from constructiq.agents.llm import LLMError, NullProvider, NvidiaProvider, provider_from_env

FAKE_KEY = "clave-de-prueba"  # valor ficticio, no es una credencial


class _Resp:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("error", request=httpx.Request("POST", "http://x"), response=None)

    def json(self):
        return self.payload


@pytest.fixture()
def env(monkeypatch):
    for v in ("NVIDIA_API_KEY", "NVIDIA_BASE_URL", *llm.NVIDIA_ROLES.values()):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("CONSTRUCTIQ_LLM", "nvidia")
    monkeypatch.setenv("NVIDIA_API_KEY", FAKE_KEY)
    monkeypatch.setenv("NVIDIA_CHAT_MODEL", "modelo-chat")
    return monkeypatch


def test_sin_clave_o_sin_modelo_vuelve_al_respaldo_determinista(env):
    env.delenv("NVIDIA_API_KEY")
    assert isinstance(provider_from_env(), NullProvider)
    env.setenv("NVIDIA_API_KEY", FAKE_KEY)
    assert isinstance(provider_from_env("decision"), NullProvider)  # NVIDIA_DECISION_MODEL no definida
    with pytest.raises(LLMError):
        NvidiaProvider("rol-inexistente")


def test_rol_elige_modelo_y_url(env):
    env.setenv("NVIDIA_DECISION_MODEL", "modelo-decision")
    env.setenv("NVIDIA_BASE_URL", "https://nim.local/v1/")
    p = provider_from_env("decision")
    assert isinstance(p, NvidiaProvider) and p.model == "modelo-decision"
    assert p.base_url == "https://nim.local/v1"
    assert provider_from_env().model == "modelo-chat"


def test_chat_envia_contrato_openai_y_mide_latencia_y_tokens(env):
    seen = {}

    def fake_post(self, url, json, headers, timeout):
        seen.update(url=url, body=json, headers=headers)
        return _Resp({"choices": [{"message": {"content": None, "tool_calls": [
            {"id": "c1", "function": {"name": "consultar_lote", "arguments": '{"lot_id": "L1"}'}}]}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17}})

    env.setattr(httpx.Client, "post", fake_post)
    out = provider_from_env().chat([{"role": "user", "content": "hola"}], tools=[{"type": "function"}])
    assert seen["url"] == "https://integrate.api.nvidia.com/v1/chat/completions"
    assert seen["body"]["model"] == "modelo-chat" and seen["body"]["temperature"] == 0
    assert seen["body"]["max_tokens"] == 512
    assert seen["headers"]["Authorization"] == f"Bearer {FAKE_KEY}"
    assert out["tool_calls"] == [{"id": "c1", "name": "consultar_lote", "arguments": {"lot_id": "L1"}}]
    assert out["usage"]["total_tokens"] == 17 and out["latency_ms"] >= 0 and out["model"] == "modelo-chat"


def test_error_del_proveedor_no_expone_la_clave(env):
    def fake_post(self, url, json, headers, timeout):
        raise httpx.ConnectError(f"fallo con {headers['Authorization']}")

    env.setattr(httpx.Client, "post", fake_post)
    with pytest.raises(LLMError) as exc:
        provider_from_env().chat([{"role": "user", "content": "hola"}])
    assert FAKE_KEY not in str(exc.value)


def test_circuito_se_abre_tras_fallos_seguidos_y_no_llama_mas(env):
    n = {"llamadas": 0}

    def fake_post(self, url, json, headers, timeout):
        n["llamadas"] += 1
        raise httpx.ConnectError("caida")

    env.setattr(httpx.Client, "post", fake_post)
    p = provider_from_env()
    for _ in range(p.FALLOS_MAX):
        with pytest.raises(LLMError):
            p.chat([{"role": "user", "content": "hola"}])
    with pytest.raises(LLMError, match="pausa"):
        p.chat([{"role": "user", "content": "hola"}])
    assert n["llamadas"] == p.FALLOS_MAX  # la ultima no salio a la red


def test_tope_de_tokens_configurable(env):
    env.setenv("CONSTRUCTIQ_LLM_MAX_TOKENS", "128")
    assert provider_from_env().max_tokens == 128


def test_razonamiento_desactivado_por_defecto_y_modelo_declarado_por_la_respuesta(env):
    """Nemotron 3.5 gasta el tope en razonamiento si no se desactiva; el modelo informado es el
    que declara la respuesta (no el configurado)."""
    seen = []

    def fake_post(self, url, json, headers, timeout):
        seen.append(json)
        return _Resp({"model": "nvidia/modelo-servido", "choices": [
            {"message": {"content": "ok"}, "finish_reason": "stop"}]})

    env.setattr(httpx.Client, "post", fake_post)
    env.delenv("NVIDIA_THINKING", raising=False)
    out = provider_from_env().chat([{"role": "user", "content": "hola"}])
    assert seen[-1]["chat_template_kwargs"] == {"enable_thinking": False}
    assert out["model"] == "nvidia/modelo-servido" and out["finish_reason"] == "stop"
    env.setenv("NVIDIA_THINKING", "1")
    provider_from_env().chat([{"role": "user", "content": "hola"}])
    assert "chat_template_kwargs" not in seen[-1]


def test_respuesta_solo_con_razonamiento_no_se_usa_como_texto(env):
    def fake_post(self, url, json, headers, timeout):
        return _Resp({"choices": [{"message": {"content": None, "reasoning_content": "pensando..."},
                                   "finish_reason": "length"}]})

    env.setattr(httpx.Client, "post", fake_post)
    out = provider_from_env().chat([{"role": "user", "content": "hola"}])
    assert out["content"] is None and out["finish_reason"] == "length"
