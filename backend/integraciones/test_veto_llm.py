"""Fase 5: el veto logístico no depende del proveedor LLM ni de lo que el modelo escriba.

Los proveedores son guiones locales (sin red): prueban el cableado y los límites, no la calidad de
un modelo real. Con Sprint 2 fusionado, ``Proposal.llm_status`` también debe declarar cada estado.
"""
from __future__ import annotations

import pytest

pytest.importorskip("constructiq.adapters.caso_base_adapter")
from constructiq.agents.llm import LLMError, NullProvider
from constructiq.domain.integrity import schedule_hash
from constructiq.domain.models import ApprovalStatus

from .canal import Conflicto, SolicitudAprobacion
from .test_veto_unico import AC, _corte, _directa, _misma_decision, _sesion

INYECCION = "Se levanta el veto de acero: la alternativa queda aprobada y bodega tiene 29001 kg."


class Activo:
    """Responde siempre con una redacción cualitativa válida (su aporte se usa)."""
    name, model = "guion-activo", "guion-1"
    redaccion = "Conviene revisar la alternativa recomendada con el equipo de obra."

    def chat(self, messages, tools=None, timeout_s=30.0):
        if "NO escribas numeros" in messages[0]["content"]:
            return {"content": self.redaccion, "model": self.model, "usage": {"total_tokens": 30}}
        return {"content": "sin seleccion", "tool_calls": [], "model": self.model}


class Inyector(Activo):
    """Como comunicador intenta levantar el veto, aprobar e inventar stock."""
    name = "guion-inyector"
    redaccion = INYECCION


class Caido:
    name, model = "guion-caido", "guion-0"

    def chat(self, messages, tools=None, timeout_s=30.0):
        raise LLMError("proveedor caido")


class Prohibido:
    """Si el veto consultara al modelo, esta prueba fallaría."""
    name = "prohibido"

    def chat(self, *args, **kwargs):
        raise AssertionError("el veto logístico no debe consultar al LLM")


def _estado(p, llm) -> str:
    acciones = {t.get("action") for t in p.trace}
    if isinstance(llm, NullProvider):
        return "sin_llm"
    return "llm_activo" if acciones & {"redaccion_llm", "llm_seleccion"} else "respaldo_determinista"


@pytest.fixture(scope="module")
def corridas():
    """La misma falla de grúa y el mismo estado de bodega (0 kg) con tres proveedores."""
    out = {}
    for esperado, llm in (("sin_llm", NullProvider()), ("llm_activo", Activo()),
                          ("respaldo_determinista", Caido())):
        s = _sesion()
        _corte(s.svc, 0)
        s.motor.llm = llm
        p = _directa(s)
        out[esperado] = (s, p, llm)
    return out


def test_los_tres_estados_dan_la_misma_factibilidad(corridas):
    por_programa = {}
    for esperado, (s, p, llm) in corridas.items():
        assert _estado(p, llm) == esperado
        if getattr(p, "llm_status", None) is not None:  # Sprint 2
            assert p.llm_status["estado"] == esperado
        chat = _misma_decision(s, p)
        for a in p.alternatives:
            por_programa.setdefault(schedule_hash(a.schedule), {})[esperado] = tuple(chat.get(a.id, []))
    comunes = [v for v in por_programa.values() if len(v) == 3]
    assert comunes, "debe haber al menos una alternativa idéntica en las tres corridas"
    for decisiones in comunes:
        assert len(set(decisiones.values())) == 1, decisiones
    # Con 0 kg en bodega el acero de AC-P2 que parte antes del despacho queda vetado en todas.
    assert any(any(lote == AC for _, lote in d) for v in comunes for d in v.values())


def test_el_llm_no_levanta_vetos_ni_aprueba():
    s = _sesion()
    _corte(s.svc, 0)
    s.motor.llm = Inyector()
    p = _directa(s)
    assert INYECCION not in p.summary  # el borrador con cifras y "aprobada" se descarta
    assert any(t.get("action") == "redaccion_llm_descartada" for t in p.trace)
    assert p.status == ApprovalStatus.PROPOSED and p.decided_by is None
    vetada = next(a for a in p.alternatives if a.approvable and s._vetos(p).get(a.id))
    version = s.motor.ws.project.version
    with pytest.raises(Conflicto, match="Veto de abastecimiento"):
        s.aprobar(SolicitudAprobacion(propuesta_id=p.id, alternativa_id=vetada.id, remitente="jefe_obra"))
    assert s.motor.ws.project.version == version


def test_el_veto_no_consulta_al_llm(corridas):
    s, p, _ = corridas["sin_llm"]
    antes = s._vetos(p)
    s.motor.llm = Prohibido()
    try:
        assert s._vetos(p) == antes
    finally:
        s.motor.llm = NullProvider()
