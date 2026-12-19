"""Modelo canonico de datos de ConstructIQ.

Convenciones (ver docs/SPEC.md):
- El tiempo se expresa en HORAS CALENDARIO ENTERAS contadas desde ``Project.start``
  (resolucion Delta t = 1 h). Nunca se fijan pisos, sectores, recursos ni horizontes
  en el motor: todo proviene de estas estructuras.
- Actividades ``LABOR`` consumen horas laborales del calendario (su ``duration_h`` es
  productiva). Actividades ``PHYSICAL`` (curado, esperas tecnicas) transcurren en tiempo
  continuo (``e = s + d``) y no consumen recursos.
- Costos en CLP enteros. Cantidades de material en la unidad declarada del material.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=False)


# --------------------------------------------------------------------------- enums
class TimeBasis(str, Enum):
    LABOR = "LABOR"
    PHYSICAL = "PHYSICAL"


class PrecedenceType(str, Enum):
    FS = "FS"
    SS = "SS"
    FF = "FF"
    SF = "SF"


class LagBasis(str, Enum):
    WORKING = "WORKING"  # desfase medido en horas laborales
    CALENDAR = "CALENDAR"  # desfase medido en horas continuas (fisico)


class ConstraintNature(str, Enum):
    PHYSICAL = "PHYSICAL"
    CONTRACTUAL = "CONTRACTUAL"
    RESOURCE = "RESOURCE"
    LOGISTIC = "LOGISTIC"
    SAFETY = "SAFETY"
    PREFERENCE = "PREFERENCE"


class ActivityStatus(str, Enum):
    PLANNED = "PLANNED"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"


class ResourceType(str, Enum):
    CREW = "CREW"
    EQUIPMENT = "EQUIPMENT"
    SUPPLY = "SUPPLY"  # capacidad de despacho de un proveedor
    SPACE = "SPACE"
    OTHER = "OTHER"


class LotStatus(str, Enum):
    IN_TRANSIT = "IN_TRANSIT"
    RECEIVED = "RECEIVED"  # fisico en bodega, puede requerir certificado
    RELEASED = "RELEASED"  # liberado para uso
    HELD = "HELD"  # retenido (calidad)
    REJECTED = "REJECTED"
    PENDING_CERTIFICATION = "PENDING_CERTIFICATION"


class DataStatus(str, Enum):
    MISSING_DATA = "MISSING_DATA"
    NEEDS_CONFIRMATION = "NEEDS_CONFIRMATION"
    INVALID_INPUT = "INVALID_INPUT"
    BLOCKED = "BLOCKED"
    READY = "READY"


class SolverStatus(str, Enum):
    OPTIMAL = "OPTIMAL"
    FEASIBLE = "FEASIBLE"
    INFEASIBLE = "INFEASIBLE"
    UNKNOWN = "UNKNOWN"
    HEURISTIC = "HEURISTIC"
    MODEL_INVALID = "MODEL_INVALID"


class VerificationStatus(str, Enum):
    NOT_VERIFIED = "NOT_VERIFIED"
    PASSED = "PASSED"
    FAILED = "FAILED"


# --------------------------------------------------------------------------- calendar
class WorkWindow(_Base):
    """Ventana laboral [start_hour, end_hour) dentro de un dia (0..24)."""

    start_hour: int = Field(ge=0, le=24)
    end_hour: int = Field(ge=0, le=24)

    @model_validator(mode="after")
    def _check(self) -> "WorkWindow":
        if self.end_hour <= self.start_hour:
            raise ValueError("end_hour debe ser mayor que start_hour")
        return self


class CalendarSpec(_Base):
    """Calendario laboral semanal periodico. weekday: 0=lunes ... 6=domingo."""

    id: str = "default"
    name: str = "Lunes a viernes 08:00-16:00"
    weekly_windows: dict[int, list[WorkWindow]] = Field(
        default_factory=lambda: {d: [WorkWindow(start_hour=8, end_hour=16)] for d in range(5)}
    )

    @classmethod
    def always(cls) -> "CalendarSpec":
        """Calendario 24/7 (util para oraculos y procesos continuos)."""
        return cls(id="24x7", name="Continuo 24/7",
                   weekly_windows={d: [WorkWindow(start_hour=0, end_hour=24)] for d in range(7)})

    @field_validator("weekly_windows")
    @classmethod
    def _check_days(cls, v: dict[int, list[WorkWindow]]) -> dict[int, list[WorkWindow]]:
        for d, wins in v.items():
            if d < 0 or d > 6:
                raise ValueError(f"weekday invalido: {d}")
            ws = sorted(wins, key=lambda w: w.start_hour)
            for a, b in zip(ws, ws[1:]):
                if b.start_hour < a.end_hour:
                    raise ValueError(f"ventanas solapadas el dia {d}")
        if not any(v.values()):
            raise ValueError("el calendario no tiene horas laborales")
        return v


# --------------------------------------------------------------------------- activities
class ResourceUsage(_Base):
    """Uso de un recurso renovable por una actividad.

    ``offset_h``/``duration_h`` permiten modelar usos parciales (p.ej. izaje con grua
    durante 2 h al inicio de un moldaje) sin bloquear el recurso toda la actividad.
    Se miden en horas PRODUCTIVAS desde el inicio de la actividad.
    """

    resource_id: str
    quantity: int = Field(default=1, ge=1)
    offset_h: int = Field(default=0, ge=0)
    duration_h: int | None = Field(default=None, ge=1)


class MaterialUsage(_Base):
    """Consumo de material, que ocurre al INICIO de la actividad."""

    material_id: str
    quantity: float = Field(gt=0)


class ModeCoupling(_Base):
    """Este modo se activa si y solo si ``activity_id`` usa alguno de ``mode_ids``.

    Mecanismo para propagar propiedades de materiales: p.ej. la espera de curado de una
    losa depende de la mezcla elegida en su hormigonado.
    """

    activity_id: str
    mode_ids: list[str] = Field(min_length=1)


class ExecutionMode(_Base):
    id: str
    name: str = ""
    duration_h: int = Field(ge=0)
    resources: list[ResourceUsage] = Field(default_factory=list)
    materials: list[MaterialUsage] = Field(default_factory=list)
    incremental_cost_clp: int = Field(default=0, ge=0)
    enabled: bool = True  # elegibilidad E_im (tecnica / disponibilidad)
    conditions: list[str] = Field(default_factory=list)
    evidence_required: list[str] = Field(default_factory=list)
    evidence_provided: list[str] = Field(default_factory=list)
    coupled_to: ModeCoupling | None = None
    # calibracion productiva opcional d = ceil(Q / (r k eta dt))
    productivity_per_h: float | None = Field(default=None, gt=0)
    parallel_units: int | None = Field(default=None, ge=1)
    efficiency: float | None = Field(default=None, gt=0, le=1.5)
    notes: str = ""

    @property
    def missing_evidence(self) -> list[str]:
        return [e for e in self.evidence_required if e not in self.evidence_provided]


class Activity(_Base):
    id: str
    name: str = ""
    location: str | None = None
    floor: int | None = None
    sector: str | None = None
    building: str | None = None
    specialty: str | None = None
    quantity: float | None = None
    unit: str | None = None
    time_basis: TimeBasis = TimeBasis.LABOR
    divisible: bool = True  # False => debe caber en una ventana laboral continua
    modes: list[ExecutionMode] = Field(min_length=1)
    release_h: int | None = Field(default=None, ge=0)  # inicio minimo (calendario)
    deadline_h: int | None = Field(default=None, ge=0)  # termino maximo (calendario)
    deadline_nature: ConstraintNature = ConstraintNature.CONTRACTUAL
    status: ActivityStatus = ActivityStatus.PLANNED
    actual_start_h: int | None = None
    actual_end_h: int | None = None
    actual_mode_id: str | None = None
    progress: float = Field(default=0.0, ge=0.0, le=1.0)
    interruptible: bool = True
    technical_constraints: list[str] = Field(default_factory=list)
    contractual_commitment: str | None = None
    stability_weight: int = Field(default=1, ge=0)
    tags: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check(self) -> "Activity":
        ids = [m.id for m in self.modes]
        if len(ids) != len(set(ids)):
            raise ValueError(f"modos duplicados en actividad {self.id}")
        if self.time_basis == TimeBasis.PHYSICAL:
            for m in self.modes:
                if m.resources:
                    raise ValueError(f"actividad fisica {self.id} no puede consumir recursos")
        if self.status == ActivityStatus.COMPLETED and (self.actual_start_h is None or self.actual_end_h is None):
            raise ValueError(f"actividad completada {self.id} requiere fechas reales")
        if self.status == ActivityStatus.IN_PROGRESS and self.actual_start_h is None:
            raise ValueError(f"actividad iniciada {self.id} requiere inicio real")
        return self

    def mode(self, mode_id: str) -> ExecutionMode:
        for m in self.modes:
            if m.id == mode_id:
                return m
        raise KeyError(f"modo {mode_id} no existe en {self.id}")


class Precedence(_Base):
    pred: str
    succ: str
    type: PrecedenceType = PrecedenceType.FS
    lag_h: int = 0
    lag_basis: LagBasis = LagBasis.WORKING
    # desfase dependiente del modo de la predecesora (p.ej. curado segun mezcla)
    mode_lags_h: dict[str, int] = Field(default_factory=dict)
    nature: ConstraintNature = ConstraintNature.PHYSICAL
    allow_negative: bool = False
    justification: str = ""

    @model_validator(mode="after")
    def _check(self) -> "Precedence":
        lags = [self.lag_h, *self.mode_lags_h.values()]
        if any(l < 0 for l in lags) and not self.allow_negative:
            raise ValueError(f"desfase negativo {self.pred}->{self.succ} sin autorizacion")
        if self.pred == self.succ:
            raise ValueError("autoprecedencia")
        return self

    def lag_for_mode(self, pred_mode_id: str | None) -> int:
        if pred_mode_id is not None and pred_mode_id in self.mode_lags_h:
            return self.mode_lags_h[pred_mode_id]
        return self.lag_h


# --------------------------------------------------------------------------- resources
class Unavailability(_Base):
    start_h: int = Field(ge=0)
    end_h: int = Field(ge=0)
    units: int = Field(ge=1)
    reason: str = ""
    event_id: str | None = None

    @model_validator(mode="after")
    def _check(self) -> "Unavailability":
        if self.end_h <= self.start_h:
            raise ValueError("indisponibilidad con end_h <= start_h")
        return self


class Resource(_Base):
    id: str
    name: str = ""
    type: ResourceType = ResourceType.CREW
    capacity: int = Field(ge=0)
    cost_per_hour_clp: int = Field(default=0, ge=0)
    location: str | None = None
    unavailability: list[Unavailability] = Field(default_factory=list)
    # unidades adicionales contratables (decision y_k con costo fijo, cobrado una vez)
    extra_units_max: int = Field(default=0, ge=0)
    extra_unit_fixed_cost_clp: int = Field(default=0, ge=0)
    extra_units_evidence_required: list[str] = Field(default_factory=list)
    extra_units_evidence_provided: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- materials
class Material(_Base):
    id: str
    name: str = ""
    unit: str = "u"
    specification: dict[str, Any] = Field(default_factory=dict)
    properties: dict[str, Any] = Field(default_factory=dict)
    supplier_ids: list[str] = Field(default_factory=list)
    price_per_unit_clp: int = Field(default=0, ge=0)
    certificates_required: list[str] = Field(default_factory=list)
    compatible_with: list[str] = Field(default_factory=list)
    usage_restrictions: list[str] = Field(default_factory=list)
    track_inventory: bool = True
    quantity_scale: int = Field(default=100, ge=1)  # escalado entero para CP-SAT


class MaterialLot(_Base):
    id: str
    material_id: str
    quantity: float = Field(ge=0)
    supplier_id: str | None = None
    status: LotStatus = LotStatus.IN_TRANSIT
    expected_arrival_h: int = Field(default=0, ge=0)
    certificates_provided: list[str] = Field(default_factory=list)
    certificate_expected_h: int | None = None
    purchase_order_id: str | None = None
    notes: str = ""


class Supplier(_Base):
    id: str
    name: str = ""
    lead_time_h: int | None = None
    reliability: float | None = Field(default=None, ge=0, le=1)
    notes: str = ""


# --------------------------------------------------------------------------- project
class Budget(_Base):
    limit_clp: int | None = Field(default=None, ge=0)  # P_max (None = sin tope informado)
    committed_clp: int = Field(default=0, ge=0)
    daily_avoidable_cost_clp: int | None = Field(default=None, ge=0)  # C_d
    currency: str = "CLP"


class Milestone(_Base):
    id: str
    name: str = ""
    activity_ids: list[str]
    deadline_h: int | None = None
    nature: ConstraintNature = ConstraintNature.CONTRACTUAL


class Project(_Base):
    id: str
    name: str
    start: datetime
    status_h: int = Field(default=0, ge=0)  # instante de corte (fecha de estado)
    calendar: CalendarSpec = Field(default_factory=CalendarSpec)
    locations: list[str] = Field(default_factory=list)
    activities: list[Activity]
    precedences: list[Precedence] = Field(default_factory=list)
    resources: list[Resource] = Field(default_factory=list)
    materials: list[Material] = Field(default_factory=list)
    lots: list[MaterialLot] = Field(default_factory=list)
    suppliers: list[Supplier] = Field(default_factory=list)
    budget: Budget = Field(default_factory=Budget)
    milestones: list[Milestone] = Field(default_factory=list)
    version: int = 1
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_refs(self) -> "Project":
        ids = [a.id for a in self.activities]
        if len(ids) != len(set(ids)):
            dup = {i for i in ids if ids.count(i) > 1}
            raise ValueError(f"identificadores de actividad duplicados: {sorted(dup)[:5]}")
        aset = set(ids)
        rset = {r.id for r in self.resources}
        mset = {m.id for m in self.materials}
        for p in self.precedences:
            if p.pred not in aset or p.succ not in aset:
                raise ValueError(f"precedencia con actividad inexistente: {p.pred}->{p.succ}")
        for a in self.activities:
            for m in a.modes:
                for ru in m.resources:
                    if ru.resource_id not in rset:
                        raise ValueError(f"{a.id}/{m.id}: recurso inexistente {ru.resource_id}")
                for mu in m.materials:
                    if mu.material_id not in mset:
                        raise ValueError(f"{a.id}/{m.id}: material inexistente {mu.material_id}")
                if m.coupled_to and m.coupled_to.activity_id not in aset:
                    raise ValueError(f"{a.id}/{m.id}: acoplamiento a actividad inexistente")
        for lot in self.lots:
            if lot.material_id not in mset:
                raise ValueError(f"lote {lot.id} con material inexistente")
        return self

    # helpers
    def activity(self, aid: str) -> Activity:
        for a in self.activities:
            if a.id == aid:
                return a
        raise KeyError(aid)

    def resource(self, rid: str) -> Resource:
        for r in self.resources:
            if r.id == rid:
                return r
        raise KeyError(rid)

    def material(self, mid: str) -> Material:
        for m in self.materials:
            if m.id == mid:
                return m
        raise KeyError(mid)


# --------------------------------------------------------------------------- schedule
class ScheduledActivity(_Base):
    activity_id: str
    mode_id: str
    start_h: int
    end_h: int
    fixed: bool = False  # congelada por replanificacion (completada / iniciada)
    resume_h: int | None = None  # iniciadas: instante en que se reanuda el trabajo restante


class Schedule(_Base):
    project_id: str
    project_version: int
    method: str
    activities: list[ScheduledActivity]
    extra_units: dict[str, int] = Field(default_factory=dict)
    makespan_h: int
    cost_clp: int = 0
    disruption: int | None = None  # D = sum w |s - s_ref| (horas laborales)
    n_changes: int | None = None
    solver_status: SolverStatus = SolverStatus.UNKNOWN
    lower_bound_h: int | None = None
    gap: float | None = None
    solve_time_s: float | None = None
    verification_status: VerificationStatus = VerificationStatus.NOT_VERIFIED
    verification_issues: list[str] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)
    seed: int | None = None

    def by_id(self) -> dict[str, ScheduledActivity]:
        return {s.activity_id: s for s in self.activities}


# --------------------------------------------------------------------------- events
class EventType(str, Enum):
    SUPPLY_DELAY = "SUPPLY_DELAY"  # lote llega mas tarde
    RESOURCE_UNAVAILABLE = "RESOURCE_UNAVAILABLE"  # falla de grua, ausencia cuadrilla
    ACTIVITY_DELAY = "ACTIVITY_DELAY"  # actividad no puede iniciar antes de t
    DURATION_CHANGE = "DURATION_CHANGE"  # cambio de rendimiento
    CERTIFICATE_MISSING = "CERTIFICATE_MISSING"
    CERTIFICATE_RECEIVED = "CERTIFICATE_RECEIVED"
    BUDGET_CHANGE = "BUDGET_CHANGE"
    PROGRESS_UPDATE = "PROGRESS_UPDATE"
    WEATHER = "WEATHER"  # se traduce a indisponibilidad de recursos expuestos


class DisruptionEvent(_Base):
    id: str
    type: EventType
    effective_h: int = Field(ge=0)
    received_at: datetime | None = None
    source: str = "manual"
    affected_ids: list[str] = Field(default_factory=list)
    magnitude: dict[str, Any] = Field(default_factory=dict)
    evidence: list[str] = Field(default_factory=list)
    confidence: float = Field(default=1.0, ge=0, le=1)
    base_version: int | None = None
    description: str = ""


# --------------------------------------------------------------------------- proposals
class ApprovalStatus(str, Enum):
    RECEIVED = "RECEIVED"
    VALIDATING = "VALIDATING"
    NEEDS_EVIDENCE = "NEEDS_EVIDENCE"
    CALCULATING = "CALCULATING"
    VERIFYING = "VERIFYING"
    INVESTIGATING = "INVESTIGATING"
    PROPOSED = "PROPOSED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    SUPERSEDED = "SUPERSEDED"
    EXPIRED = "EXPIRED"
    INFEASIBLE = "INFEASIBLE"
    MANUAL_REVIEW = "MANUAL_REVIEW"
    NO_ACTION_NEEDED = "NO_ACTION_NEEDED"  # el evento no requiere intervencion (o ya estaba aplicado)


class Alternative(_Base):
    id: str
    label: str
    description: str = ""
    schedule: Schedule
    makespan_h: int
    cost_clp: int
    disruption: int | None = None
    n_changes: int | None = None
    recovered_h: int | None = None
    residual_delay_h: int | None = None
    economics: dict[str, Any] = Field(default_factory=dict)
    risks: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    approvable: bool = False
    exploratory: bool = False
    hypothesis_id: str | None = None
    dominated: bool = False
    # id de una alternativa anterior con exactamente el mismo programa (misma huella): no es una
    # decision distinta, no compite en Pareto ni se aprueba (se aprueba la original)
    same_schedule_as: str | None = None


class Proposal(_Base):
    id: str
    project_id: str
    source_version: int
    event_ids: list[str]
    baseline_makespan_h: int
    passive_makespan_h: int
    original_schedule: Schedule
    alternatives: list[Alternative]
    recommended_id: str | None = None
    status: ApprovalStatus = ApprovalStatus.PROPOSED
    expires_at_version: int | None = None
    # versiones del estado con que se calculo (programa, inventario, logistica...): la aprobacion
    # exige que sigan iguales
    state_snapshot: dict[str, str] = Field(default_factory=dict)
    # SHA-256 del contenido de la decision (constructiq.domain.integrity.proposal_hash): la
    # aprobacion lo recalcula y se rechaza si el contenido cambio
    content_hash: str | None = None
    # que intervino: {"estado": sin_llm | llm_activo | respaldo_determinista, "proveedor", "modelo"}
    llm_status: dict[str, Any] | None = None
    trace: list[dict[str, Any]] = Field(default_factory=list)
    summary: str = ""
    decided_by: str | None = None
