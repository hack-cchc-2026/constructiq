"""Orquestador multiagente de replanificacion.

Agentes (componentes deterministas con herramientas autorizadas y registro de decisiones):
- monitoreo:     valida eventos, duplicados y contradicciones -> READY / NEEDS_EVIDENCE.
- logistico:     consulta proveedores, OC, stock y certificados (puerto de logistica).
- matematico:    congela avance, aplica eventos, impacto pasivo, heuristicas + CP-SAT.
- verificador:   comprobacion independiente con poder de VETO.
- investigador:  analiza restricciones activas y evalua hasta N hipotesis (no repetidas).
- materiales:    evalua opciones de mezcla (madurez) y su evidencia.
- pareto:        elimina alternativas dominadas.
- comunicador:   recomendacion comprensible basada SOLO en resultados verificados.
El orquestador administra presupuesto de tiempo, permisos y estado. Nunca aprueba.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass, field

from pydantic import BaseModel

from constructiq.agents.feedback import FeedbackConstraints
from constructiq.agents.harness import RunState, RunTracker
from constructiq.agents.llm import LLMError, LLMProvider, NullProvider
from constructiq.agents.tools import NoArgs, ToolRegistry, ToolSpec, Workspace, build_registry
from constructiq.domain.integrity import schedule_hash
from constructiq.domain.models import (
    Alternative,
    ApprovalStatus,
    DataStatus,
    DisruptionEvent,
    EventType,
    Proposal,
    Schedule,
    VerificationStatus,
)
from constructiq.optimization.economics import evaluate, hypothesis_effect, recovery_metrics
from constructiq.optimization.pareto import non_dominated
from constructiq.optimization.scenarios import (
    Hypothesis,
    apply_hypothesis,
    extended_shift_premium,
)
from constructiq.agents.tool_loop import parse_json_answer, run_tool_loop
from constructiq.planning.events import (
    apply_event,
    detect_contradictions,
    reconcile_activity_delays,
    freeze_progress,
    overdue_lots,
    validate_event,
)
from constructiq.planning.replanning import (
    EngineConfig,
    affected_activities,
    critical_chain,
    optimize_scenario,
    passive_impact,
    summarize_chain,
)

AGENT_PERMISSIONS = {
    "monitoreo": {"read"},
    "logistico": {"read"},
    "matematico": {"read", "compute"},
    "verificador": {"read", "compute"},
    "investigador": {"read", "compute"},
    "materiales": {"read", "compute"},
    "pareto": {"compute"},
    "comunicador": {"read"},
}


_NUM = re.compile(r"\d+(?:[.,]\d+)*")
# Cifras sueltas (no las de identificadores como A1, S1 o HO-P6, pegadas a una letra o guion).
_QTY = re.compile(r"(?<![A-Za-z\-])\d+(?:[.,]\d+)*")
_DECISION_WORDS = re.compile(r"\b(aprob(?:ad[oa]|e|o|ar)|autoriz\w*|approve\w*|descimbr\w*|liberad[oa])\b", re.I)


def _norm_num(tok: str) -> str:
    """Valor de una cifra escrita en espanol o en ingles, como texto canonico.

    Un separador seguido de exactamente 3 digitos es de miles ("1.500.000", "1,500"); otro
    final es decimal ("1,5", "0.99"). Asi "1,5" y "15" ya no se confunden.
    """
    from decimal import Decimal, InvalidOperation

    parts = re.split(r"([.,])", tok)
    digits, seps = parts[0::2], parts[1::2]
    entero, decimal = digits[0], ""
    for k, (sep, grupo) in enumerate(zip(seps, digits[1:])):
        if len(grupo) == 3 and not (k == len(seps) - 1 and sep in seps[:-1] and len(set(seps)) > 1):
            entero += grupo
        else:
            decimal = grupo
            break
    try:
        v = Decimal(entero + ("." + decimal if decimal else ""))
    except InvalidOperation:
        return tok
    return format(v.normalize(), "f")


def ungrounded_claims(draft: str, verified: str) -> list[str]:
    """Cifras del borrador del LLM ausentes del texto verificado, o lenguaje de decision
    (aprobar/autorizar) que el texto verificado no contiene."""
    known = {_norm_num(t) for t in _NUM.findall(verified)}
    bad = [t for t in _NUM.findall(draft) if _norm_num(t) not in known]
    if not _DECISION_WORDS.search(verified):
        bad += [m.group(0) for m in _DECISION_WORDS.finditer(draft)]
    return bad


def qualitative_violations(draft: str, verified: str) -> list[str]:
    """La redaccion del LLM es solo cualitativa: cualquier cifra o lenguaje de decision la descarta.

    Comprobar que una cifra aparezca en el texto verificado no basta: el modelo podria cambiar
    las horas recuperadas por el atraso residual usando solo numeros existentes. Las cifras se
    muestran siempre desde Python, en el bloque verificado.
    """
    bad = _QTY.findall(draft)
    if not _DECISION_WORDS.search(verified):
        bad += [m.group(0) for m in _DECISION_WORDS.finditer(draft)]
    return bad


@dataclass
class Decision:
    agent: str
    action: str
    detail: dict = field(default_factory=dict)
    t: float = field(default_factory=time.time)


class _Ctx:
    def __init__(self):
        self.frozen = None
        self.disrupted = None
        self.events: list[DisruptionEvent] = []
        self.cut_h = 0
        self.overdue: list[str] = []
        self.constraints = None


class HypArgs(BaseModel):
    hypothesis: dict


class Orchestrator:
    def __init__(self, ws: Workspace, cfg: EngineConfig | None = None, llm: LLMProvider | None = None,
                 processed_event_ids: set[str] | None = None):
        self.ws = ws
        self.cfg = cfg or EngineConfig()
        self._deadline = None
        self._llm_deadline = None
        self._etapas: dict[str, float] = {}
        self._t_etapa = time.perf_counter()
        self._cache: dict = {}
        self.llm = llm or NullProvider()
        self.reg: ToolRegistry = build_registry(ws)
        self.log: list[Decision] = []
        self.processed = processed_event_ids if processed_event_ids is not None else set()
        self.ctx = _Ctx()
        self.run: RunTracker | None = None
        self.runs: list[RunTracker] = []
        self._register_compute_tools()

    # ------------------------------------------------------------------ utilidades
    def _d(self, agent: str, action: str, **detail):
        self.log.append(Decision(agent, action, detail))

    def _consultar_abastecimiento(self, events) -> None:
        """Agente logistico: si un evento trae ``supply_lot_id`` (contrato de abastecimiento), consulta
        el contexto de suministro una vez y el despacho minimo una vez por lote. Solo lectura: lo que
        devuelven queda en la traza para la explicacion; no cambia restricciones ni cifras del calculo.
        Si el puerto no implementa el contrato, la herramienta lo dice (disponible=false); si falla, se
        registra y el calculo sigue."""
        lotes = list(dict.fromkeys(e.magnitude["supply_lot_id"] for e in events
                                   if e.magnitude.get("supply_lot_id")))
        if not lotes:
            return
        try:
            c = self._tool("logistico", "get_supply_context")
            self._d("logistico", "contexto_abastecimiento", disponible=c.get("disponible", True),
                    motivo=c.get("motivo"), lotes=lotes)
        except Exception as exc:
            self._d("logistico", "consulta_fallida", herramienta="get_supply_context", error=repr(exc)[:200])
        for lote in lotes:
            try:
                d = self._tool("logistico", "get_minimum_dispatch", {"supply_lot_id": lote})
            except Exception as exc:
                self._d("logistico", "consulta_fallida", herramienta="get_minimum_dispatch", lote=lote,
                        error=repr(exc)[:200])
                continue
            if d.get("disponible") is False:
                self._d("logistico", "despacho_minimo", lote=lote, disponible=False, motivo=d.get("motivo"))
                continue
            self._d("logistico", "despacho_minimo", lote=lote, estado=d.get("estado"),
                    kg_anticipados=d.get("kg_anticipados"), deficit_tras_bodega_kg=d.get("deficit_tras_bodega_kg"),
                    inventario_conocido=d.get("inventario_conocido"), verificado=d.get("verificado"),
                    pendientes=[x.get("dato") for x in d.get("pendientes") or []],
                    decision="solo consulta: la aprobacion es del jefe de obra")

    def _tool(self, agent: str, name: str, args: dict | None = None):
        return self.reg.call(name, args or {}, agent=agent, agent_permissions=AGENT_PERMISSIONS[agent])

    def _register_compute_tools(self):
        ws, ctx, cfg = self.ws, self.ctx, self.cfg

        def passive(_ws, _a):
            s, rep = passive_impact(ctx.disrupted, ws.approved, self.cfg.passive_order)
            if s is not None:
                ws.schedules["passive"] = s
                ws.scenario_projects["passive"] = ctx.disrupted
            return {"makespan_h": s.makespan_h if s else None, "verified": bool(rep and rep.passed)}

        def optimize(_ws, _a):
            r = self._solve(ctx.disrupted, ws.approved, cfg, label="reprogramacion",
                                  seeds=[ws.schedules.get("passive")],
                                  target_makespan=ws.approved.makespan_h if cfg.fast_recovery else None)
            if r.schedule is not None:
                ws.schedules["optimized"] = r.schedule
                ws.scenario_projects["optimized"] = ctx.disrupted
            ctx.last_opt = r
            return {"makespan_h": r.schedule.makespan_h if r.schedule else None, "lower_bound_h": r.lower_bound,
                    "heuristic_makespan_h": r.heuristic_makespan, "cpsat_status": r.cpsat_status,
                    "engine_trace": r.trace}

        def baseline(_ws, _a):
            r = self._solve(ctx.frozen, ws.approved, cfg, label="sin_contingencia",
                                  time_s=cfg.hypothesis_cp_time_s, seeds=[ws.approved])
            ctx.no_contingency = r
            return {"makespan_h": r.schedule.makespan_h if r.schedule else None}

        def evaluate_h(_ws, a: HypArgs):
            return self._evaluate_hypothesis(Hypothesis.model_validate(a.hypothesis))

        for spec in [
            ToolSpec("calculate_passive_impact", "Programa pasivo: mantiene el orden vigente con la contingencia",
                     NoArgs, passive, "compute"),
            ToolSpec("run_cp_sat", "Portafolio heuristico + CP-SAT lexicografico sobre la contingencia",
                     NoArgs, optimize, "compute"),
            ToolSpec("generate_baseline", "Reoptimiza el programa sin contingencia (referencia C_B0)",
                     NoArgs, baseline, "compute"),
            ToolSpec("evaluate_hypothesis", "Evalua una hipotesis (cuadrilla, proveedor, material, turno, despacho)",
                     HypArgs, evaluate_h, "compute"),
        ]:
            self.reg.register(spec)

    # ------------------------------------------------------------------ flujo principal
    def _solve(self, *args, **kwargs):
        return optimize_scenario(*args, **kwargs, deadline=self._deadline, cache=self._cache)

    def _etapa(self, nombre: str) -> None:
        """Acumula el tiempo (perf_counter) desde la marca anterior en la etapa ``nombre``."""
        ahora = time.perf_counter()
        self._etapas[nombre] = round(self._etapas.get(nombre, 0.0) + ahora - self._t_etapa, 4)
        self._t_etapa = ahora

    def _llm_timeout(self, default_s: float = 20.0, final: bool = False) -> float:
        """Tiempo para una llamada al LLM dentro del plazo de la corrida.

        ``final``: el comunicador usa el plazo total (incluye la reserva); el investigador, el de
        calculo. Sin plazo: ``default_s``. Con plazo: lo que queda, tope ``default_s``; 0 si ya se
        acabo (la llamada se omite y rige el respaldo determinista).
        """
        limite = self._llm_deadline if final else self._deadline
        if limite is None:
            return default_s
        return max(0.0, min(default_s, limite - time.perf_counter()))

    def llm_status(self) -> dict:
        """Que intervino en la corrida, para mostrarlo sin presentar reglas como IA generativa.

        - ``sin_llm``: calculo matematico y reglas, sin modelo de lenguaje configurado.
        - ``llm_activo``: el proveedor respondio y su aporte se uso (seleccion o redaccion).
        - ``respaldo_determinista``: hay proveedor, pero fallo, se agoto el tiempo o su respuesta se
          descarto; la propuesta salio de las reglas y del motor.
        """
        if isinstance(self.llm, NullProvider):
            return {"estado": "sin_llm", "proveedor": None, "modelo": None}
        acts = {d.action for d in self.log}
        usado = bool(acts & {"redaccion_llm", "llm_seleccion"})
        fallo = bool(acts & {"llm_no_disponible", "redaccion_llm_descartada", "llm_seleccion_descartada",
                             "llm_omitido_sin_tiempo"})
        med = [d.detail for d in self.log if d.action == "llm_medicion"]
        tokens = [m["tokens"] for m in med if m.get("tokens") is not None]
        return {"estado": "llm_activo" if usado else "respaldo_determinista", "proveedor": self.llm.name,
                "modelo": getattr(self.llm, "model", None),
                # lo que el proveedor informo en sus respuestas; nada estimado
                "modelos_que_respondieron": sorted({x for m in med for x in m.get("modelos") or []}),
                "llamadas": sum(m.get("llamadas") or 0 for m in med),
                "latencia_ms": round(sum(m.get("latencia_ms") or 0 for m in med), 1) if med else None,
                "tokens": sum(tokens) if tokens else None, "con_fallas": fallo}

    def handle(self, events: list[DisruptionEvent], cut_h: int | None = None,
               time_budget_s: float | None = None, constraints: FeedbackConstraints | None = None) -> Proposal:
        """Ejecuta una corrida del harness: MONITORING -> ... -> estado terminal, con transiciones auditadas."""
        self.run = RunTracker(self.ws.project.id, [e.id for e in events], self.ws.project.version)
        self.runs.append(self.run)
        self.reg.run_id = self.run.run_id
        self._go(RunState.EVENT_DETECTED, "recibir_eventos", "system", result=f"{len(events)} evento(s)")
        try:
            return self._handle(events, cut_h, time_budget_s, constraints)
        except Exception as exc:
            self._go(RunState.FAILED, "error_interno", "system", result=repr(exc)[:200])
            raise

    def _go(self, to: RunState, action: str, actor: str, condition: str = "", result: str = "",
            evidence_ids: list[str] | None = None):
        if self.run is not None and self.run.state != to:
            self.run.go(to, action, actor, condition, result, evidence_ids)

    def _handle(self, events: list[DisruptionEvent], cut_h: int | None,
                time_budget_s: float | None, constraints: FeedbackConstraints | None) -> Proposal:
        t_start = time.perf_counter()
        # Plazo total (lo usa el comunicador) y plazo de calculo: con LLM activo se reserva el final
        # del presupuesto para redactar, asi CP-SAT no consume todo el tiempo.
        self._llm_deadline = None if time_budget_s is None else t_start + time_budget_s
        if time_budget_s is not None and not isinstance(self.llm, NullProvider):
            time_budget_s = max(time_budget_s / 2, time_budget_s - self.cfg.llm_reserve_s)
            self._d("orquestador", "reserva_tiempo_llm", calculo_s=round(time_budget_s, 2),
                    total_s=round(self._llm_deadline - t_start, 2))
        self._deadline = None if time_budget_s is None else t_start + time_budget_s
        self._etapas, self._t_etapa = {}, t_start
        self._cache = {}  # compilacion y portafolio por escenario, solo dentro de esta corrida
        ws, cfg, ctx = self.ws, self.cfg, self.ctx
        ctx.constraints = constraints
        if constraints is not None:
            self._d("comunicador", "restricciones_jefe_obra", detalle=constraints.describe(),
                    no_interpretado=constraints.unparsed)
        if ws.approved is None:
            raise ValueError("no existe programa aprobado sobre el cual replanificar")
        base_version = ws.project.version
        self._tool("monitoreo", "get_project_state")

        # 1-4 monitoreo: interpretar, validar, deduplicar
        self._go(RunState.INTERPRETING, "validar_eventos", "agent:monitoreo")
        fresh = []
        for ev in events:
            if ev.id in self.processed:
                self._d("monitoreo", "evento_duplicado_ignorado", event_id=ev.id)
                continue
            fresh.append(ev)
        # orden: contradicciones sobre los eventos tal como llegaron, y solo despues conciliacion
        # (actualizaciones, duplicados, proveedores alternativos). Conciliar primero podia borrar una
        # contradiccion: dos reportes incompatibles de un lote quedaban como "alternativas" y regia el minimo.
        contradictions = detect_contradictions(fresh)
        for c in contradictions:
            self._d("monitoreo", "contradiccion", detail=c)
        tokens = {tok for c in contradictions for tok in c.split()}
        conflictivos = {e.id for e in fresh if e.id in tokens}
        conciliables, conciliacion = reconcile_activity_delays([e for e in fresh if e.id not in conflictivos])
        vigentes = {id(e) for e in conciliables}
        fresh = [e for e in fresh if id(e) in vigentes or e.id in conflictivos]
        for c in conciliacion:
            self._d("monitoreo", "conciliacion_evento", **c)
        ready, pending = [], []
        for ev in fresh:
            v = validate_event(ws.project, ev, ws.approved)
            self._d("monitoreo", "validacion", event_id=ev.id, status=v.status.value, issues=v.issues)
            (ready if v.status == DataStatus.READY else pending).append((ev, v))
        if contradictions:
            bad = conflictivos
            pending += [(e, v) for e, v in ready if e.id in bad]
            ready = [(e, v) for e, v in ready if e.id not in bad]
        if not ready:
            status = ApprovalStatus.MANUAL_REVIEW if contradictions else ApprovalStatus.NEEDS_EVIDENCE
            if contradictions:
                self._go(RunState.ESCALATED, "escalar_revision_manual", "agent:monitoreo",
                         condition="eventos contradictorios", result="; ".join(contradictions)[:300])
            else:
                self._go(RunState.NEEDS_EVIDENCE, "solicitar_evidencia", "agent:monitoreo",
                         condition="ningun evento validado",
                         result="; ".join(i for _, v in pending for i in v.issues)[:300])
            return self._empty_proposal(status, base_version, [e.id for e, _ in pending],
                                        "Sin eventos validados: se requiere evidencia o revision manual.")
        ctx.events = [e for e, _ in ready]
        self._go(RunState.READY, "eventos_validados", "agent:monitoreo",
                 result=f"{len(ready)} listo(s), {len(pending)} pendiente(s)", evidence_ids=[e.id for e in ctx.events])
        ctx.cut_h = cut_h if cut_h is not None else max(ws.project.status_h, min(e.effective_h for e in ctx.events))
        self._etapa("interpretar_s")

        # logistico: antecedentes de los eventos (una consulta por lote/recurso)
        asked: set[tuple] = set()
        for ev in ctx.events:
            lot_id = ev.magnitude.get("lot_id")
            rid = ev.magnitude.get("resource_id")
            if ("lot", lot_id) in asked:
                lot_id = None
            if ("res", rid) in asked:
                rid = None
            asked |= {("lot", lot_id), ("res", rid)}
            if lot_id:
                info = self._tool("logistico", "get_quality_certificates", {"lot_id": lot_id})
                if info.supplier_id:
                    self._tool("logistico", "get_supplier_status", {"supplier_id": info.supplier_id})
                self._tool("logistico", "get_material_stock", {"material_id": info.material_id, "at_h": ctx.cut_h})
            if rid:
                self._tool("logistico", "get_resource_availability", {"resource_id": rid, "from_h": ctx.cut_h})
        self._consultar_abastecimiento(ctx.events)

        self._etapa("logistica_s")
        # matematico: corte, eventos, impacto pasivo, optimizacion
        ctx.frozen = freeze_progress(ws.project, ws.approved, ctx.cut_h)
        delayed = {e.magnitude.get("lot_id") for e in ctx.events if e.type == EventType.SUPPLY_DELAY}
        ctx.overdue = [lid for lid in overdue_lots(ctx.frozen, ctx.cut_h) if lid not in delayed]
        if ctx.overdue:
            self._d("monitoreo", "entregas_vencidas_sin_recepcion", lots=ctx.overdue,
                    nota="se suponen disponibles en su fecha prevista; confirmar recepcion")
        dis = ctx.frozen
        for ev in ctx.events:
            dis = apply_event(dis, ev)
            self.processed.add(ev.id)
        ctx.disrupted = dis
        self._d("matematico", "corte_y_eventos", cut_h=ctx.cut_h, events=[e.id for e in ctx.events])
        self._etapa("preparar_s")
        ws.schedules["approved"] = ws.approved
        self._go(RunState.SIMULATING, "impacto_pasivo", "agent:matematico", condition=f"corte t={ctx.cut_h} h")
        pas = self._tool("matematico", "calculate_passive_impact")
        self._etapa("pasivo_s")
        passive = ws.schedules.get("passive")
        if pas["verified"] and passive is not None and passive.n_changes == 0 \
                and passive.makespan_h <= ws.approved.makespan_h:
            self._d("matematico", "sin_intervencion", reason="el programa vigente sigue factible sin cambios")
            self._go(RunState.NO_ACTION, "sin_intervencion", "agent:matematico",
                     condition="pasivo verificado, sin cambios y sin atraso", result=f"C={passive.makespan_h} h")
            return self._empty_proposal(ApprovalStatus.NO_ACTION_NEEDED, base_version, [e.id for e in ctx.events],
                                        "El evento no afecta el programa vigente: sigue factible y verificado "
                                        "sin cambios. No requiere intervencion.")
        self._go(RunState.OPTIMIZING, "optimizar", "agent:matematico")
        opt = self._tool("matematico", "run_cp_sat")
        self._etapa("optimizar_s")
        r = ctx.last_opt
        if r.schedule is None:
            self._go(RunState.INFEASIBLE, "sin_programa_factible", "agent:matematico", result=str(r.cpsat_status))
            return self._empty_proposal(ApprovalStatus.INFEASIBLE, base_version, [e.id for e in ctx.events],
                                        "No se encontro un programa factible verificado para la contingencia.")
        # verificador (veto independiente)
        self._go(RunState.VERIFYING, "verificar", "agent:verificador")
        for key in ("passive", "optimized"):
            if key in ws.schedules:
                rep = self._tool("verificador", "verify_schedule", {"schedule_key": key})
                self._d("verificador", "veredicto", schedule=key, passed=rep.passed,
                        violations=[v.code for v in rep.violations[:5]])
        aff = self._tool("matematico", "identify_affected_activities",
                         {"reference_key": "approved", "other_key": "passive"}) if "passive" in ws.schedules else None
        self._etapa("verificar_s")

        C_ref = ws.approved.makespan_h
        C_pas = pas["makespan_h"] if pas["makespan_h"] is not None else r.schedule.makespan_h
        C0 = r.schedule.makespan_h
        rec = recovery_metrics(C_ref, C_pas, C0)
        self._d("matematico", "recuperacion", **rec)
        self._d("matematico", "reprogramacion_resultado", **self._resultado_reprogramacion(r, C_pas))
        alts: list[Alternative] = []
        daily = ctx.disrupted.budget.daily_avoidable_cost_clp

        def mk_alt(aid, label, sched: Schedule, project, premium, desc="", hyp: Hypothesis | None = None,
                   effect=None) -> Alternative:
            econ = evaluate(sched.makespan_h, premium, C0, C_pas, daily, project.budget.committed_clp,
                            project.budget.limit_clp)
            missing = sorted({e for a_ in sched.activities if not a_.fixed
                              for e in project.activity(a_.activity_id).mode(a_.mode_id).missing_evidence})
            for rid, u in sched.extra_units.items():
                rr = project.resource(rid)
                missing += [e for e in rr.extra_units_evidence_required if e not in rr.extra_units_evidence_provided]
            if hyp is not None:
                missing += hyp.missing_evidence
            missing = sorted(set(missing))
            verified = sched.verification_status == VerificationStatus.PASSED
            alt = Alternative(id=aid, label=label, description=desc, schedule=sched, makespan_h=sched.makespan_h,
                              cost_clp=premium, disruption=sched.disruption, n_changes=sched.n_changes,
                              recovered_h=C_pas - sched.makespan_h, residual_delay_h=sched.makespan_h - C_ref,
                              economics={**econ.model_dump(), **({"hypothesis_effect": effect} if effect else {})},
                              missing_evidence=missing, approvable=verified and not missing,
                              exploratory=bool(missing), hypothesis_id=hyp.id if hyp else None)
            ws.scenario_projects[aid] = project
            ws.schedules[aid] = sched
            return alt

        if "passive" in ws.schedules:
            alts.append(mk_alt("A0", "Mantener orden vigente (pasivo)", ws.schedules["passive"], ctx.disrupted, 0,
                               "Desplaza el programa sin reorganizar."))
        alts.append(mk_alt("A1", "Reprogramación verificada", r.schedule, ctx.disrupted,
                           r.schedule.cost_clp, "Reordena actividades futuras respetando restricciones duras."))
        # variantes de estabilidad (epsilon sobre plazo, minimizando perturbacion)
        diferir = (cfg.defer_variants and C0 <= C_ref
                   and r.schedule.verification_status == VerificationStatus.PASSED)
        if diferir:
            self._d("pareto", "variantes_diferidas", n=len(cfg.epsilon_steps_h),
                    reason="la reprogramacion verificada recupera el termino vigente; las variantes de "
                           "menor perturbacion quedan para el analisis ampliado")
        for k, eps in enumerate(() if diferir else cfg.epsilon_steps_h):
            if self._time_left(t_start, time_budget_s) <= 0:
                break
            rr = self._solve(ctx.disrupted, ws.approved, cfg, label=f"estable_{eps}",
                                   time_s=cfg.hypothesis_cp_time_s, max_makespan=C0 + eps,
                                   objectives=("disruption", "cost", "makespan"),
                                   seeds=[ws.schedules.get("passive"), r.schedule])
            if rr.schedule is not None:
                alts.append(mk_alt(f"S{k+1}", f"Menor perturbacion (plazo <= optimo + {eps} h)", rr.schedule,
                                   ctx.disrupted, rr.schedule.cost_clp,
                                   "Minimiza cambios al programa vigente aceptando un plazo mayor."))
        self._d("pareto", "variantes_estabilidad", n=len(cfg.epsilon_steps_h))
        self._etapa("variantes_s")

        # investigador: ciclo de hipotesis si persiste atraso relevante
        residual = C0 - C_ref
        investigated = []
        if residual > cfg.residual_tolerance_h and cfg.max_hypotheses > 0:
            chain = critical_chain(ctx.disrupted, r.schedule)
            summ = summarize_chain(chain)
            self._d("investigador", "restricciones_activas", **summ,
                    sample=[c.model_dump() for c in chain[:12]])
            self._go(RunState.INVESTIGATING, "investigar_hipotesis", "agent:investigador",
                     condition=f"atraso residual {residual} h > tolerancia {cfg.residual_tolerance_h} h")
            hyps = self.select_hypotheses(summ, ctx.disrupted)
            self._d("investigador", "hipotesis_seleccionadas", ids=[h.id for h in hyps])
            base0 = self._tool("investigador", "generate_baseline")
            seen = set()
            best_so_far = C0
            for h in hyps:
                if h.signature() in seen:
                    self._d("investigador", "hipotesis_repetida", id=h.id)
                    continue
                seen.add(h.signature())
                if self._time_left(t_start, time_budget_s) <= 0:
                    self._d("investigador", "detencion", reason="tiempo de calculo agotado")
                    break
                res = self._tool("investigador", "evaluate_hypothesis", {"hypothesis": h.model_dump()})
                investigated.append(res)
                if res.get("alternative") is not None:
                    alt_obj = res.pop("_alt_obj")
                    alts.append(alt_obj)
                    best_so_far = min(best_so_far, alt_obj.makespan_h)
                if best_so_far - C_ref <= cfg.residual_tolerance_h:
                    self._d("investigador", "detencion", reason="recuperacion suficiente")
                    break
            if investigated and all((x.get("G_H") or 0) <= 0 for x in investigated):
                self._d("investigador", "sin_mejoras", detail="ninguna hipotesis mejora el plazo")
        else:
            self._d("investigador", "omitido", reason="sin atraso residual relevante")

        self._etapa("hipotesis_s")
        # restricciones del jefe de obra: las alternativas que las violan no son aprobables
        fc = ctx.constraints
        if fc is not None:
            for a in alts:
                why = []
                if fc.max_incremental_cost_clp is not None and a.cost_clp > fc.max_incremental_cost_clp:
                    why.append(f"costo {a.cost_clp:,} > tope {fc.max_incremental_cost_clp:,} CLP")
                if fc.max_makespan_h is not None and a.makespan_h > fc.max_makespan_h:
                    why.append(f"termino {a.makespan_h} h > {fc.max_makespan_h} h")
                if why:
                    a.approvable = False
                    a.risks.append("Fuera de las restricciones del jefe de obra: " + "; ".join(why))

        # programas identicos (misma huella) no son decisiones distintas: se conserva el primero
        # (A0, el pasivo, queda como referencia) y los repetidos no compiten ni se aprueban
        repetidas = self.mark_same_schedule(alts)
        if repetidas:
            self._d("pareto", "programas_repetidos", repetidas=repetidas)

        # pareto (las alternativas de hipotesis se verificaron al evaluarlas)
        self._go(RunState.VERIFYING, "verificar_alternativas", "agent:verificador", result=f"{len(alts)} alternativa(s)")
        for a in alts:
            if a.schedule.verification_status != VerificationStatus.PASSED:
                a.approvable = False
                a.risks.append("VETO del verificador independiente")
        ejecutable, exploratorio = self.mark_pareto(alts)
        self._d("pareto", "frente", n_alternatives=len(alts), non_dominated=ejecutable,
                exploratorio=exploratorio)

        rec_id = self.recommend(alts, daily)
        self._etapa("pareto_s")
        prop = Proposal(id=f"PR-{uuid.uuid4().hex[:8]}", project_id=ws.project.id, source_version=base_version,
                        event_ids=[e.id for e in ctx.events], baseline_makespan_h=C_ref, passive_makespan_h=C_pas,
                        original_schedule=ws.approved, alternatives=alts, recommended_id=rec_id,
                        status=ApprovalStatus.PROPOSED, expires_at_version=base_version)
        prop.summary = self.communicate(prop, rec, aff, [e.id for e, _ in pending])
        prop.llm_status = self.llm_status()
        self._etapa("comunicar_s")
        self._d("sistema", "perfil_etapas", **self._etapas,
                total_s=round(time.perf_counter() - t_start, 4))
        self.run.proposal_id = prop.id
        self._go(RunState.PROPOSED, "proponer", "agent:comunicador",
                 result=f"recomendada {rec_id}" if rec_id else "sin alternativa aprobable",
                 evidence_ids=[a.id for a in alts])
        prop.trace = self.trace()
        return prop

    # ------------------------------------------------------------------ investigacion
    def propose_hypotheses(self, summ: dict, project, limit: int | None = -1) -> list[Hypothesis]:
        """Selecciona hipotesis segun las restricciones observadas (no por catalogo fijo)."""
        cands: list[tuple[float, Hypothesis]] = []
        res_by_id = {r.id: r for r in project.resources}
        for rid, n in summ["resources"].items():
            r = res_by_id[rid]
            if r.type.value == "CREW":
                cands.append((n, Hypothesis(id=f"H-crew-{rid}", kind="add_crew", label=f"Cuadrilla adicional {r.name or rid}",
                                            params={"resource_id": rid, "units": 1},
                                            rationale=f"{rid} es restriccion activa en {n} eslabones de la cadena critica",
                                            evidence_required=list(r.extra_units_evidence_required),
                                            evidence_provided=list(r.extra_units_evidence_provided))))
            elif r.type.value == "SUPPLY" and any(m.id == "CONV_B" for a in project.activities for m in a.modes):
                cands.append((n + 0.5, Hypothesis(id="H-supplier-B", kind="supplier_change",
                                                  label="Cambio a proveedor de hormigon B",
                                                  params={"mode_ids": ["CONV_B"]},
                                                  rationale=f"capacidad de despacho {rid} activa ({n})",
                                                  evidence_required=["cotizacion_proveedor_B"])))
        for lot_id, n in summ["lots"].items():
            cands.append((n + 0.25, Hypothesis(id=f"H-expedite-{lot_id}", kind="expedite_lot",
                                               label=f"Adelantar despacho del lote {lot_id}",
                                               params={"lot_id": lot_id, "advance_h": self.cfg.expedite_advance_h},
                                               fixed_premium_clp=self.cfg.expedite_premium_clp,
                                               rationale=f"el lote {lot_id} condiciona {n} inicios",
                                               evidence_required=["confirmacion_proveedor_despacho_urgente",
                                                                  "cotizacion_flete"])))
        waits = summ["causes"].get("PHYSICAL_WAIT", 0)
        if waits and any(m.id == "HRI_B" for a in project.activities for m in a.modes):
            cands.append((waits * 0.8, Hypothesis(id="H-material-HRI", kind="material_option",
                                                  label="Hormigon de alta resistencia inicial",
                                                  params={"mode_ids": ["HRI_B"]},
                                                  rationale=f"{waits} esperas fisicas en la cadena critica",
                                                  evidence_required=["cotizacion_proveedor_B", "curva_madurez_calibrada",
                                                                     "aprobacion_ingeniero_calculista"])))
        if any(r.type.value == "SUPPLY" for r in project.resources) and summ.get("unavailability_hits") and \
                any(m.id == "CONV_B" for a in project.activities for m in a.modes):
            cands.append((1.0, Hypothesis(id="H-supplier-B", kind="supplier_change", label="Cambio a proveedor B",
                                          params={"mode_ids": ["CONV_B"]}, evidence_required=["cotizacion_proveedor_B"])))
        cands.append((0.1, Hypothesis(id="H-shift", kind="extended_shift", label="Turno extendido (L-V +2 h, sab 08-13)",
                                      rationale="aumenta horas laborales disponibles por semana",
                                      evidence_required=["acuerdo_trabajadores", "autorizacion_horario_municipal"])))
        out, sigs = [], set()
        for _, h in sorted(cands, key=lambda x: -x[0]):
            if h.signature() not in sigs:
                out.append(h)
                sigs.add(h.signature())
            if limit is not None and len(out) >= (self.cfg.max_hypotheses if limit == -1 else limit):
                break
        return out

    def select_hypotheses(self, summ: dict, project) -> list[Hypothesis]:
        hyps = self._select_hypotheses(summ, project)
        fc = getattr(self.ctx, "constraints", None)
        if fc is not None and fc.forbid_kinds:
            dropped = [h.id for h in hyps if h.kind in fc.forbid_kinds]
            if dropped:
                self._d("investigador", "hipotesis_excluidas_por_jefe_obra", ids=dropped)
            hyps = [h for h in hyps if h.kind not in fc.forbid_kinds]
        return hyps

    def _select_hypotheses(self, summ: dict, project) -> list[Hypothesis]:
        """Seleccion de hipotesis. Con LLM: el agente investigador consulta herramientas de lectura
        y elige/ordena SOLO entre candidatas derivadas de los datos (no inventa parametros).
        Sin LLM, o ante cualquier fallo o respuesta invalida: orden determinista."""
        fc = getattr(self.ctx, "constraints", None)
        forbid = set(fc.forbid_kinds) if fc is not None else set()
        allc = [h for h in self.propose_hypotheses(summ, project, limit=None) if h.kind not in forbid]
        default = allc[: self.cfg.max_hypotheses]
        if isinstance(self.llm, NullProvider):
            return default
        cands = allc
        by_id = {h.id: h for h in cands}
        catalog = [{"id": h.id, "tipo": h.kind, "descripcion": h.label, "fundamento": h.rationale,
                    "evidencia_requerida": h.evidence_required, "evidencia_faltante": h.missing_evidence}
                   for h in cands]
        system = ("Eres el agente investigador de un sistema de reprogramacion de obra. Puedes consultar "
                  "herramientas de solo lectura. Debes elegir hasta "
                  f"{self.cfg.max_hypotheses} hipotesis del catalogo para que el motor las optimice y verifique. "
                  "No inventes hipotesis ni cifras; no apruebas nada, solo priorizas. Responde al final SOLO con "
                  'JSON: {"seleccion": ["id", ...], "motivo": "texto breve"}.')
        user = json.dumps({"cadena_critica": summ, "catalogo": catalog}, ensure_ascii=False, default=str)
        if self._llm_timeout() <= 0:
            self._d("investigador", "llm_omitido_sin_tiempo", provider=self.llm.name)
            return default
        res = run_tool_loop(self.llm, self.reg, "investigador", {"read"}, system, user,
                            max_steps=self.cfg.llm_max_steps, timeout_s=self._llm_timeout(),
                            deadline=self._deadline)
        for c in res.tool_calls:
            self._d("investigador", "llm_herramienta", **c)
        if res.llm_calls:  # latencia y tokens medidos del proveedor real; nunca estimados
            self._d("investigador", "llm_medicion", provider=self.llm.name, llamadas=len(res.llm_calls),
                    latencia_ms=res.llm_latency_ms, tokens=res.llm_tokens,
                    modelos=sorted({c["model"] for c in res.llm_calls if c.get("model")}))
        ans = parse_json_answer(res.content) if not res.fell_back else None
        ids = ans.get("seleccion") if isinstance(ans, dict) else None
        valid = [i for i in ids if isinstance(i, str) and i in by_id] if isinstance(ids, list) else []
        chosen = [by_id[i] for i in dict.fromkeys(valid)][: self.cfg.max_hypotheses]
        if not chosen:
            self._d("investigador", "llm_seleccion_descartada", error=res.error or "respuesta invalida o vacia",
                    provider=self.llm.name)
            return default
        rejected = [str(i)[:80] for i in ids if not (isinstance(i, str) and i in by_id)]
        self._d("investigador", "llm_seleccion", provider=self.llm.name, seleccion=[h.id for h in chosen],
                ids_rechazados=rejected, motivo=str(ans.get("motivo", ""))[:300], pasos=res.steps)
        return chosen

    def _evaluate_hypothesis(self, h: Hypothesis) -> dict:
        ctx, ws, cfg = self.ctx, self.ws, self.cfg
        p1 = apply_hypothesis(ctx.disrupted, h)
        r1 = self._solve(p1, ws.approved, cfg, label=h.id, time_s=cfg.hypothesis_cp_time_s,
                               seeds=[ctx.last_opt.schedule, ws.schedules.get("passive")])
        if r1.schedule is None:
            return {"hypothesis": h.id, "feasible": False, "alternative": None}
        p0 = apply_hypothesis(ctx.frozen, h)
        nc = getattr(ctx, "no_contingency", None)
        r0 = self._solve(p0, ws.approved, cfg, label=h.id + "_sin", time_s=cfg.hypothesis_cp_time_s,
                               seeds=[nc.schedule if nc else None, ws.approved])
        premium = h.fixed_premium_clp + r1.schedule.cost_clp
        if h.kind == "extended_shift":
            premium += extended_shift_premium(p1, ctx.disrupted.calendar, r1.schedule)
        c_b1 = ctx.last_opt.schedule.makespan_h
        c_b0 = ctx.no_contingency.schedule.makespan_h if getattr(ctx, "no_contingency", None) and \
            ctx.no_contingency.schedule else c_b1
        c_h0 = r0.schedule.makespan_h if r0.schedule else r1.schedule.makespan_h
        eff = hypothesis_effect(c_b0, c_b1, c_h0, r1.schedule.makespan_h)
        sched = r1.schedule.model_copy(update={"cost_clp": r1.schedule.cost_clp})
        alt = None
        if eff["G_H"] > 0:
            alt = self._alt_from_h(h, sched, p1, premium, eff)
        self._d("investigador", "hipotesis_evaluada", id=h.id, premium=premium, **eff,
                exploratory=h.exploratory, missing=h.missing_evidence)
        out = {"hypothesis": h.id, "feasible": True, "premium_clp": premium, **eff,
               "alternative": alt.id if alt else None}
        if alt is not None:
            out["_alt_obj"] = alt
        return out

    def _alt_from_h(self, h, sched, project, premium, eff) -> Alternative:
        C_pas = self.ws.schedules["passive"].makespan_h if "passive" in self.ws.schedules else sched.makespan_h
        C0 = self.ctx.last_opt.schedule.makespan_h
        econ = evaluate(sched.makespan_h, premium, C0, C_pas, project.budget.daily_avoidable_cost_clp,
                        project.budget.committed_clp, project.budget.limit_clp)
        missing = set(h.missing_evidence)
        for a_ in sched.activities:
            if not a_.fixed:
                missing |= set(project.activity(a_.activity_id).mode(a_.mode_id).missing_evidence)
        for rid in sched.extra_units:
            rr = project.resource(rid)
            missing |= {e for e in rr.extra_units_evidence_required if e not in rr.extra_units_evidence_provided}
        verified = sched.verification_status == VerificationStatus.PASSED
        aid = f"H{len([k for k in self.ws.schedules if k.startswith('H')]) + 1}"
        alt = Alternative(id=aid, label=h.label, description=h.rationale, schedule=sched, makespan_h=sched.makespan_h,
                          cost_clp=premium, disruption=sched.disruption, n_changes=sched.n_changes,
                          recovered_h=C_pas - sched.makespan_h, residual_delay_h=sched.makespan_h - self.ws.approved.makespan_h,
                          economics={**econ.model_dump(), "hypothesis_effect": eff},
                          missing_evidence=sorted(missing), approvable=verified and not missing,
                          exploratory=bool(missing), hypothesis_id=h.id,
                          risks=(["hipotesis exploratoria: pendiente de evidencia/cotizacion"] if missing else []))
        if premium == 0 and missing:
            # una hipotesis (turno, cuadrilla, proveedor...) sin tarifa ni cotizacion tiene costo
            # desconocido: 0 CLP no es un costo real ni una ventaja
            alt.economics["cost_known"] = False
            alt.risks.append("costo no cotizado: el 0 CLP mostrado NO es un costo real")
        self.ws.scenario_projects[aid] = project
        self.ws.schedules[aid] = sched
        return alt

    # ------------------------------------------------------------------ recomendacion / comunicacion
    @staticmethod
    def mark_pareto(alts: list[Alternative]) -> tuple[list[str], list[str]]:
        """Dos frentes separados; devuelve los ids no dominados de cada uno.

        - Ejecutable: verificadas, aprobables y con costo conocido; dominancia en (plazo, costo,
          perturbacion). Solo este frente compite por la recomendacion.
        - Exploratorio: el resto de las verificadas (evidencia pendiente, costo no cotizado o fuera
          de las restricciones del jefe de obra); dominancia en (plazo, perturbacion), porque su
          costo puede no ser real. Un "0 CLP" no cotizado ya no domina a una alternativa ejecutable.
        """
        verified = [a for a in alts if a.schedule.verification_status == VerificationStatus.PASSED
                    and getattr(a, "same_schedule_as", None) is None]
        ejec = [a for a in verified if a.approvable and a.economics.get("cost_known", True) is not False]
        expl = [a for a in verified if a not in ejec]
        for a in alts:
            a.dominated = True
        nd_e = set(non_dominated([(a.makespan_h, a.cost_clp, a.disruption or 0) for a in ejec]))
        nd_x = set(non_dominated([(a.makespan_h, a.disruption or 0) for a in expl]))
        for k, a in enumerate(ejec):
            a.dominated = k not in nd_e
        for k, a in enumerate(expl):
            a.dominated = k not in nd_x
        return [ejec[k].id for k in sorted(nd_e)], [expl[k].id for k in sorted(nd_x)]

    @staticmethod
    def mark_same_schedule(alts: list[Alternative]) -> dict[str, str]:
        """Marca las alternativas cuyo programa es identico (misma huella) a uno anterior.

        Dos alternativas con el mismo programa son la misma decision: la repetida queda no aprobable,
        fuera de Pareto y con ``same_schedule_as`` apuntando a la original. Devuelve {repetida: original}.
        """
        primeras: dict[str, str] = {}
        repetidas: dict[str, str] = {}
        for a in alts:
            h = schedule_hash(a.schedule)
            if h not in primeras:
                primeras[h] = a.id
                continue
            a.same_schedule_as = primeras[h]
            a.approvable = False
            a.risks.append(f"Mismo programa que {primeras[h]}: no es una decision distinta")
            repetidas[a.id] = primeras[h]
        return repetidas

    @staticmethod
    def _resultado_reprogramacion(r, passive_makespan_h: int) -> dict:
        """Como se obtuvo A1: origen del programa, CP-SAT, tiempo disponible y si el plazo esta demostrado.

        ``optimo_demostrado`` solo si la cota inferior valida iguala el plazo (brecha 0). Un estado
        FEASIBLE es una solucion encontrada al agotar el tiempo: no prueba que no exista algo mejor.
        """
        cp = next((t for t in r.trace if t.get("tool") in ("run_cp_sat", "skip_cp_sat")), None)
        rr = next((t for t in r.trace if t.get("tool") == "recuperacion_rapida"), None)
        s = r.schedule
        return {"origen": s.method, "estado_cp_sat": r.cpsat_status,
                "cp_sat_omitido": bool(cp and cp["tool"] == "skip_cp_sat"),
                "motivo_omision": cp.get("reason") if cp and cp["tool"] == "skip_cp_sat" else None,
                "recuperacion_rapida": None if rr is None else {
                    "estado": rr.get("status"), "limite_s": rr.get("limit_s"), "usado_s": rr.get("time_s"),
                    "objetivo_h": rr.get("objetivo_h"), "conclusion": rr.get("conclusion")},
                "limite_s": cp.get("limit_s") if cp else None, "usado_s": cp.get("time_s") if cp else None,
                "cota_h": s.lower_bound_h, "brecha": s.gap,
                "optimo_demostrado": s.gap is not None and s.gap <= 0,
                "mejora_vs_pasivo_h": passive_makespan_h - s.makespan_h}

    @staticmethod
    def recommend(alts: list[Alternative], daily_cost: int | None) -> str | None:
        ok = [a for a in alts if a.approvable and not a.dominated]
        if not ok:
            ok = [a for a in alts if a.approvable]
        if not ok:
            return None
        if daily_cost is not None:
            return max(ok, key=lambda a: (a.economics.get("benefit_clp") or 0, -a.makespan_h, -(a.disruption or 0))).id
        return min(ok, key=lambda a: (a.makespan_h, a.cost_clp, a.disruption or 0)).id

    def communicate(self, prop: Proposal, rec: dict, aff, pending: list[str]) -> str:
        best = next((a for a in prop.alternatives if a.id == prop.recommended_id), None)
        lines = [
            f"Contingencias analizadas: {', '.join(prop.event_ids)}.",
            f"Programa vigente: {prop.baseline_makespan_h} h. Sin reorganizar: {prop.passive_makespan_h} h "
            f"(impacto {rec['impact_h']} h).",
        ]
        if aff:
            lines.append(f"Actividades afectadas si no se reorganiza: {aff['n_affected']}.")
        if best:
            lines.append(f"Recomendacion: {best.label} -> {best.makespan_h} h, recupera {best.recovered_h} h, "
                         f"atraso residual {best.residual_delay_h} h, costo incremental {best.cost_clp:,} CLP. "
                         f"Verificacion independiente: {best.schedule.verification_status.value}.")
        expl = [a for a in prop.alternatives if a.exploratory and not a.dominated]
        for a in expl[:3]:
            lines.append(f"Alternativa exploratoria (no aprobable aun): {a.label} -> {a.makespan_h} h, "
                         f"prima {a.cost_clp:,} CLP; falta: {', '.join(a.missing_evidence)}.")
        if pending:
            lines.append(f"Eventos pendientes de evidencia: {', '.join(pending)}.")
        overdue = getattr(self.ctx, "overdue", None)
        if overdue:
            lines.append(f"Entregas vencidas sin recepcion confirmada (se supusieron recibidas): "
                         f"{', '.join(overdue)}. Confirmar con bodega.")
        lines.append("La decision final corresponde al jefe de obra.")
        text = "\n".join(lines)
        if not isinstance(self.llm, NullProvider) and self._llm_timeout(final=True) <= 0:
            self._d("comunicador", "llm_omitido_sin_tiempo", provider=self.llm.name)
        elif not isinstance(self.llm, NullProvider):
            try:
                out = self.llm.chat([
                    {"role": "system", "content": "Explica en espanol claro, para un jefe de obra, que significa este "
                                                  "resultado y que decision le toca. Las cantidades vienen ocultas "
                                                  "como [cifra]: NO escribas numeros, fechas ni montos, las cifras "
                                                  "verificadas se muestran aparte. No apruebes ni autorices nada. "
                                                  "Maximo 5 lineas."},
                    {"role": "user", "content": _QTY.sub("[cifra]", text)}], timeout_s=self._llm_timeout(final=True))
                if out.get("latency_ms") is not None or out.get("usage"):
                    self._d("comunicador", "llm_medicion", provider=self.llm.name, llamadas=1,
                            latencia_ms=out.get("latency_ms"), tokens=(out.get("usage") or {}).get("total_tokens"),
                            modelos=[out["model"]] if out.get("model") else [])
                if out.get("content"):
                    bad = qualitative_violations(out["content"], text)
                    if bad:  # cifras o decisiones en la redaccion: se descarta y queda solo lo verificado
                        self._d("comunicador", "redaccion_llm_descartada", provider=self.llm.name, motivo=bad[:8])
                        return text
                    self._d("comunicador", "redaccion_llm", provider=self.llm.name)
                    return out["content"] + "\n\n[Cifras verificadas]\n" + text
            except LLMError as exc:
                self._d("comunicador", "llm_no_disponible", error=str(exc))
        return text

    def trace(self) -> list[dict]:
        out = ([{"type": "decision", "agent": d.agent, "action": d.action, "detail": d.detail} for d in self.log]
               + [{"type": "tool", **c} for c in self.reg.trace()])
        if self.run is not None:
            out += [{"type": "transition", **t} for t in self.run.dump()]
            out.append({"type": "run_metrics", **self.run_metrics()})
        return out

    def run_metrics(self) -> dict:
        """Metricas medidas de la corrida actual (los tokens LLM solo si el proveedor los informa)."""
        run = self.run
        calls = [c for c in self.reg.calls if c.run_id == run.run_id] if run else []
        solver = sum(c.elapsed_s for c in calls if c.tool in ("run_cp_sat", "generate_baseline",
                                                               "evaluate_hypothesis"))
        llm = [d for d in self.log if d.action in ("llm_herramienta", "llm_seleccion", "redaccion_llm")]
        return {"run_id": run.run_id if run else None, "state": run.state.value if run else None,
                "path": run.path() if run else [], "tool_calls": len(calls),
                "failed_tool_calls": sum(not c.ok for c in calls),
                "redundant_tool_calls": sum(c.redundant for c in calls), "llm_steps": len(llm),
                "solver_time_s": round(solver, 3), "llm": self.llm_status(),
                "wall_time_s": round(time.perf_counter() - run.t0, 3) if run else None}

    def _empty_proposal(self, status, version, ev_ids, summary) -> Proposal:
        a = self.ws.approved
        return Proposal(id=f"PR-{uuid.uuid4().hex[:8]}", project_id=self.ws.project.id, source_version=version,
                        event_ids=ev_ids, baseline_makespan_h=a.makespan_h, passive_makespan_h=a.makespan_h,
                        original_schedule=a, alternatives=[], status=status, expires_at_version=version,
                        summary=summary, trace=self.trace())

    @staticmethod
    def _time_left(t0: float, budget: float | None) -> float:
        return float("inf") if budget is None else budget - (time.perf_counter() - t0)
