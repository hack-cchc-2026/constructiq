"""Harness: maquina de estados explicita de cada ejecucion (run) del agente.

El backend controla las transiciones; un agente (determinista o LLM) solo puede pedir las que
el estado actual admite. Las decisiones humanas (APPROVED, REJECTED) exigen un actor humano:
ningun agente puede convertir una recomendacion en una aprobacion.

Cada transicion queda registrada con origen, destino, accion, actor, condicion, evidencia,
timestamp e identificadores de ejecucion, para auditoria y para el panel del agente.
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from enum import Enum

from pydantic import BaseModel, Field


class RunState(str, Enum):
    MONITORING = "MONITORING"
    EVENT_DETECTED = "EVENT_DETECTED"
    INTERPRETING = "INTERPRETING"
    INVESTIGATING = "INVESTIGATING"
    NEEDS_EVIDENCE = "NEEDS_EVIDENCE"
    NEEDS_CONFIRMATION = "NEEDS_CONFIRMATION"
    READY = "READY"
    SIMULATING = "SIMULATING"
    OPTIMIZING = "OPTIMIZING"
    VERIFYING = "VERIFYING"
    INFEASIBLE = "INFEASIBLE"
    PROPOSED = "PROPOSED"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    SUPERSEDED = "SUPERSEDED"
    EXPIRED = "EXPIRED"
    APPLIED = "APPLIED"
    SYNC_PENDING = "SYNC_PENDING"
    ESCALATED = "ESCALATED"
    FAILED = "FAILED"
    NO_ACTION = "NO_ACTION"  # concluido sin intervencion (con evidencia)


S = RunState
ALLOWED: dict[RunState, set[RunState]] = {
    S.MONITORING: {S.EVENT_DETECTED},
    S.EVENT_DETECTED: {S.INTERPRETING, S.NO_ACTION},
    S.INTERPRETING: {S.READY, S.NEEDS_EVIDENCE, S.NEEDS_CONFIRMATION, S.ESCALATED},
    S.READY: {S.SIMULATING},
    S.SIMULATING: {S.OPTIMIZING, S.NO_ACTION},
    S.OPTIMIZING: {S.VERIFYING, S.INFEASIBLE},
    S.VERIFYING: {S.INVESTIGATING, S.PROPOSED, S.INFEASIBLE},
    S.INVESTIGATING: {S.VERIFYING, S.PROPOSED},
    S.PROPOSED: {S.PENDING_APPROVAL, S.SUPERSEDED},
    S.PENDING_APPROVAL: {S.APPROVED, S.REJECTED, S.SUPERSEDED, S.EXPIRED},
    S.APPROVED: {S.APPLIED},
    S.APPLIED: {S.SYNC_PENDING, S.MONITORING},
    S.SYNC_PENDING: {S.MONITORING},
    # terminales de la ejecucion (un nuevo evento abre otra ejecucion)
    S.NEEDS_EVIDENCE: set(), S.NEEDS_CONFIRMATION: set(), S.ESCALATED: set(), S.INFEASIBLE: set(),
    S.REJECTED: set(), S.SUPERSEDED: set(), S.EXPIRED: set(), S.FAILED: set(), S.NO_ACTION: set(),
}
HUMAN_ONLY = {S.APPROVED, S.REJECTED}
TERMINAL = {s for s, nxt in ALLOWED.items() if not nxt} | {S.MONITORING}


class IllegalTransition(RuntimeError):
    pass


class TransitionRecord(BaseModel):
    run_id: str
    trace_id: str
    project_id: str
    from_state: RunState
    to_state: RunState
    action: str
    actor: str  # "system", "agent:<rol>" o "human:<usuario>"
    condition: str = ""
    result: str = ""
    evidence_ids: list[str] = Field(default_factory=list)
    event_ids: list[str] = Field(default_factory=list)
    proposal_id: str | None = None
    project_version: int | None = None
    timestamp: str


class RunTracker:
    """Estado y bitacora de transiciones de una ejecucion."""

    def __init__(self, project_id: str, event_ids: list[str] | None = None, project_version: int | None = None,
                 run_id: str | None = None, trace_id: str | None = None):
        self.run_id = run_id or f"run-{uuid.uuid4().hex[:10]}"
        self.trace_id = trace_id or f"tr-{uuid.uuid4().hex[:10]}"
        self.project_id = project_id
        self.event_ids = list(event_ids or [])
        self.project_version = project_version
        self.state = RunState.MONITORING
        self.proposal_id: str | None = None
        self.transitions: list[TransitionRecord] = []
        self.t0 = time.perf_counter()

    @classmethod
    def from_trace(cls, project_id: str, trace: list[dict]) -> RunTracker | None:
        """Reconstruye la corrida desde la traza persistida de una propuesta (p.ej. calculada por
        otro servicio, como el puente de abastecimiento, o tras reiniciar)."""
        tr = [t for t in trace if t.get("type") == "transition"]
        if not tr:
            return None
        last = tr[-1]
        run = cls(project_id, last.get("event_ids"), last.get("project_version"), last["run_id"], last["trace_id"])
        run.transitions = [TransitionRecord.model_validate({k: v for k, v in t.items() if k != "type"}) for t in tr]
        run.state = RunState(last["to_state"])
        run.proposal_id = last.get("proposal_id")
        return run

    def can(self, to: RunState) -> bool:
        return to in ALLOWED[self.state] or to == RunState.FAILED

    def go(self, to: RunState, action: str, actor: str = "system", condition: str = "", result: str = "",
           evidence_ids: list[str] | None = None) -> TransitionRecord:
        if to in HUMAN_ONLY and not actor.startswith("human:"):
            raise IllegalTransition(f"{to.value} requiere un actor humano (actor={actor})")
        if not self.can(to):
            raise IllegalTransition(f"transicion no permitida {self.state.value} -> {to.value} ({action})")
        rec = TransitionRecord(run_id=self.run_id, trace_id=self.trace_id, project_id=self.project_id,
                               from_state=self.state, to_state=to, action=action, actor=actor,
                               condition=condition, result=result, evidence_ids=list(evidence_ids or []),
                               event_ids=self.event_ids, proposal_id=self.proposal_id,
                               project_version=self.project_version,
                               timestamp=datetime.now(timezone.utc).isoformat())
        self.transitions.append(rec)
        self.state = to
        return rec

    def path(self) -> list[str]:
        return [self.transitions[0].from_state.value] + [t.to_state.value for t in self.transitions] \
            if self.transitions else [self.state.value]

    def dump(self) -> list[dict]:
        return [t.model_dump(mode="json") for t in self.transitions]
