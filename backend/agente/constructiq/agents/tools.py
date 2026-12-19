"""Herramientas con contratos estructurados (Pydantic) para agentes deterministas o LLM.

Reglas: argumentos y resultados validados; limite de llamadas; tiempos registrados;
errores capturados y devueltos como resultado (la LLM nunca inventa resultados: solo
recibe lo que devuelve la herramienta). No existen herramientas para comprar, contratar,
enviar mensajes externos ni aprobar: ``request_human_approval`` solo deja la propuesta
pendiente de decision humana.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from constructiq.agents.logistics_port import LogisticsPort, SimulatedLogisticsAdapter
from constructiq.domain.exceptions import PermissionDeniedError
from constructiq.domain.models import Project, Schedule


# ------------------------------------------------------------------ estado compartido
@dataclass
class Workspace:
    project: Project  # ultima version aprobada (con avance)
    approved: Schedule | None = None
    scenario_projects: dict[str, Project] = field(default_factory=dict)  # alternativa -> proyecto
    schedules: dict[str, Schedule] = field(default_factory=dict)
    logistics: LogisticsPort | None = None
    notes: dict[str, Any] = field(default_factory=dict)

    def logi(self) -> LogisticsPort:
        if self.logistics is None:
            self.logistics = SimulatedLogisticsAdapter(self.project)
        return self.logistics


# ------------------------------------------------------------------ contratos de argumentos
class NoArgs(BaseModel):
    pass


class ActivityArgs(BaseModel):
    activity_id: str


class ResourceArgs(BaseModel):
    resource_id: str
    from_h: int = 0
    to_h: int | None = None


class MaterialArgs(BaseModel):
    material_id: str
    at_h: int | None = None


class SupplierArgs(BaseModel):
    supplier_id: str


class LotArgs(BaseModel):
    lot_id: str


class POArgs(BaseModel):
    material_id: str | None = None


class ScheduleRef(BaseModel):
    schedule_key: str = Field(description="clave de un programa en el espacio de trabajo")


class CompareArgs(BaseModel):
    reference_key: str
    other_key: str


@dataclass
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    fn: Callable[[Workspace, BaseModel], Any]
    permission: str = "read"  # read | compute | propose


@dataclass
class ToolCall:
    tool: str
    agent: str
    args: dict
    ok: bool
    elapsed_s: float
    summary: Any
    error: str | None = None
    error_code: str | None = None
    timestamp: str = ""
    run_id: str | None = None
    redundant: bool = False


class ToolRegistry:
    def __init__(self, ws: Workspace, max_calls: int = 200, allowed: set[str] | None = None):
        self.ws = ws
        self.max_calls = max_calls
        self.tools: dict[str, ToolSpec] = {}
        self.calls: list[ToolCall] = []
        self.run_id: str | None = None  # lo fija el orquestador en cada ejecucion
        self.allowed = allowed

    def register(self, spec: ToolSpec):
        self.tools[spec.name] = spec

    def schemas(self) -> list[dict]:
        """Esquemas en formato function-calling (OpenAI/Groq/Ollama)."""
        return [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                  "parameters": t.args_model.model_json_schema()}}
                for t in self.tools.values() if self.allowed is None or t.name in self.allowed]

    def _log(self, name, agent, args, ok, elapsed, summary, error=None, code=None):
        key = (name, json.dumps(args, sort_keys=True, default=str))
        redundant = ok and any(c.ok and c.run_id == self.run_id and (c.tool, json.dumps(c.args, sort_keys=True,
                               default=str)) == key for c in self.calls)
        self.calls.append(ToolCall(name, agent, args, ok, elapsed, summary, error, code,
                                   datetime.now(timezone.utc).isoformat(), self.run_id, redundant))

    def call(self, name: str, args: dict | None = None, agent: str = "orchestrator",
             agent_permissions: set[str] | None = None) -> Any:
        args = args or {}
        if len(self.calls) >= self.max_calls:
            raise PermissionDeniedError("limite de llamadas a herramientas alcanzado")
        spec = self.tools.get(name)
        if spec is None:
            self._log(name, agent, args, False, 0.0, None, "herramienta inexistente", "UNKNOWN_TOOL")
            raise PermissionDeniedError(f"herramienta inexistente: {name}")
        if agent_permissions is not None and spec.permission not in agent_permissions:
            self._log(name, agent, args, False, 0.0, None, "permiso denegado", "PERMISSION_DENIED")
            raise PermissionDeniedError(f"{agent} no puede usar {name}")
        t0 = time.perf_counter()
        try:
            parsed = spec.args_model.model_validate(args)
        except ValidationError as exc:
            self._log(name, agent, args, False, 0.0, None, f"argumentos invalidos: {exc.errors()[:2]}",
                      "INVALID_ARGS")
            raise
        try:
            out = spec.fn(self.ws, parsed)
        except Exception as exc:
            self._log(name, agent, args, False, time.perf_counter() - t0, None, repr(exc)[:300],
                      type(exc).__name__)
            raise
        self._log(name, agent, args, True, time.perf_counter() - t0, _summarize(out))
        return out

    def trace(self, run_id: str | None = None) -> list[dict]:
        return [{"tool": c.tool, "agent": c.agent, "args": c.args, "ok": c.ok, "elapsed_s": round(c.elapsed_s, 3),
                 "duration_ms": round(c.elapsed_s * 1000, 1), "summary": c.summary, "error": c.error,
                 "error_code": c.error_code, "status": "ok" if c.ok else "error", "timestamp": c.timestamp,
                 "run_id": c.run_id, "redundant": c.redundant}
                for c in self.calls if run_id is None or c.run_id == run_id]


def _summarize(out: Any) -> Any:
    if isinstance(out, BaseModel):
        d = out.model_dump(mode="json")
    elif isinstance(out, (dict, list)):
        d = out
    else:
        return str(out)[:300]
    if isinstance(d, dict):
        return {k: (v if not isinstance(v, (list, dict)) or len(str(v)) < 300 else f"<{type(v).__name__} {len(v)}>")
                for k, v in d.items()}
    return f"<list {len(d)}>"


# ------------------------------------------------------------------ herramientas de lectura
def _project_state(ws: Workspace, _: NoArgs) -> dict:
    p = ws.project
    from collections import Counter
    st = Counter(a.status.value for a in p.activities)
    return {"project_id": p.id, "name": p.name, "version": p.version, "status_h": p.status_h,
            "n_activities": len(p.activities), "status_counts": dict(st), "n_resources": len(p.resources),
            "n_materials": len(p.materials), "n_lots": len(p.lots),
            "approved_makespan_h": ws.approved.makespan_h if ws.approved else None,
            "budget_limit_clp": p.budget.limit_clp, "committed_clp": p.budget.committed_clp,
            "synthetic": p.metadata.get("synthetic", False)}


def _activity_details(ws: Workspace, a: ActivityArgs) -> dict:
    act = ws.project.activity(a.activity_id)
    sch = ws.approved.by_id().get(a.activity_id) if ws.approved else None
    return {"activity": act.model_dump(mode="json"),
            "scheduled": sch.model_dump(mode="json") if sch else None,
            "predecessors": [p.pred for p in ws.project.precedences if p.succ == a.activity_id],
            "successors": [p.succ for p in ws.project.precedences if p.pred == a.activity_id]}


def _resource_availability(ws: Workspace, a: ResourceArgs) -> dict:
    r = ws.project.resource(a.resource_id)
    un = [u.model_dump() for u in r.unavailability if u.end_h > a.from_h and (a.to_h is None or u.start_h < a.to_h)]
    return {"resource_id": r.id, "capacity": r.capacity, "extra_units_max": r.extra_units_max,
            "extra_unit_fixed_cost_clp": r.extra_unit_fixed_cost_clp, "unavailability": un}


def _material_stock(ws: Workspace, a: MaterialArgs):
    return ws.logi().material_stock(a.material_id, a.at_h if a.at_h is not None else ws.project.status_h)


def _supplier_status(ws: Workspace, a: SupplierArgs):
    return ws.logi().supplier_status(a.supplier_id)


def _purchase_orders(ws: Workspace, a: POArgs):
    return {"orders": [o.model_dump() for o in ws.logi().purchase_orders(a.material_id)]}


def _certificates(ws: Workspace, a: LotArgs):
    return ws.logi().quality_certificates(a.lot_id)


def _verify(ws: Workspace, a: ScheduleRef):
    from constructiq.verification.independent_validator import verify_schedule
    s = ws.schedules[a.schedule_key]
    proj = ws.scenario_projects.get(a.schedule_key, ws.project)
    return verify_schedule(proj, s, reference=ws.approved)


def _affected(ws: Workspace, a: CompareArgs):
    from constructiq.planning.replanning import affected_activities
    aff = affected_activities(ws.schedules[a.reference_key], ws.schedules[a.other_key])
    return {"n_affected": len(aff), "top": aff[:15]}


# ------------------------------------------------------------------ puerto logistico (solo lectura)
class SupplyLotArgs(BaseModel):
    supply_lot_id: str = Field(description="Lote del modulo de abastecimiento (p. ej. AC-P6), no el lot_id del motor")


def _clave_logistica(ws: Workspace, *partes) -> tuple | None:
    """Clave de cache: obra, version, programa vigente y revision del estado logistico.

    Sin ``state_version`` del puerto no hay forma de saber si el estado cambio: no se cachea.
    """
    estado = getattr(ws.logistics, "state_version", None)
    if ws.logistics is None or estado is None:
        return None
    from constructiq.domain.integrity import schedule_hash
    huella = schedule_hash(ws.approved) if ws.approved is not None else None
    return (ws.project.id, ws.project.version, huella, estado(), *partes)


def _consulta_logistica(ws: Workspace, metodo: str, *args):
    puerto = ws.logistics
    fn = getattr(puerto, metodo, None) if puerto is not None else None
    if fn is None:
        # Sin el contrato opcional no se inventa contexto: se informa que falta.
        return {"disponible": False, "motivo": f"el puerto logistico no implementa {metodo}"}
    clave = _clave_logistica(ws, metodo, *args)
    cache = ws.notes.setdefault("_cache_logistica", {})
    if clave is not None and clave in cache:
        return cache[clave]
    out = fn(*args)
    if clave is not None:
        cache[clave] = out
    return out


def _supply_context(ws: Workspace, _: NoArgs):
    return _consulta_logistica(ws, "supply_context")


def _minimum_dispatch(ws: Workspace, a: SupplyLotArgs):
    """Despacho minimo de Alexis: minimo bajo su politica de ciclos completos consecutivos, no un
    optimo global. Un lote inexistente lo rechaza el propio modulo (error de la herramienta)."""
    return _consulta_logistica(ws, "minimum_dispatch", a.supply_lot_id)


def build_registry(ws: Workspace, max_calls: int = 200) -> ToolRegistry:
    reg = ToolRegistry(ws, max_calls=max_calls)
    for spec in [
        ToolSpec("get_project_state", "Estado general del proyecto y version vigente", NoArgs, _project_state),
        ToolSpec("get_activity_details", "Detalle de una actividad, su programa y relaciones", ActivityArgs,
                 _activity_details),
        ToolSpec("get_resource_availability", "Capacidad e indisponibilidades de un recurso", ResourceArgs,
                 _resource_availability),
        ToolSpec("get_material_stock", "Stock liberado, en transito y bloqueado de un material", MaterialArgs,
                 _material_stock),
        ToolSpec("get_supplier_status", "Estado de un proveedor y sus lotes", SupplierArgs, _supplier_status),
        ToolSpec("get_purchase_orders", "Ordenes de compra (lotes) por material", POArgs, _purchase_orders),
        ToolSpec("get_quality_certificates", "Certificados de calidad de un lote", LotArgs, _certificates),
        ToolSpec("verify_schedule", "Verificacion matematica independiente de un programa", ScheduleRef, _verify,
                 "compute"),
        ToolSpec("identify_affected_activities", "Actividades cuyo inicio/termino cambia entre dos programas",
                 CompareArgs, _affected, "compute"),
        ToolSpec("get_supply_context", "Abastecimiento: lotes en riesgo, ciclos, disponibilidad certificada, "
                 "presupuesto y gestiones del dia (solo lectura)", NoArgs, _supply_context),
        ToolSpec("get_minimum_dispatch", "Abastecimiento: despacho minimo urgente de un lote (kg, ciclos, "
                 "fechas limite, deficit tras bodega, pendientes; solo lectura)", SupplyLotArgs, _minimum_dispatch),
    ]:
        reg.register(spec)
    return reg
