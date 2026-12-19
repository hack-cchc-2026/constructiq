"""Informe de mapeo hacia el modelo canonico (seccion 6).

Cada dato que entra al motor deja una entrada con: campo original, campo normalizado,
unidades, confianza, supuesto, fuente y estado de validacion. Nunca se reemplaza un dato
desconocido por cero: se marca MISSING_DATA / NEEDS_CONFIRMATION.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from constructiq.domain.models import DataStatus


class MappingEntry(BaseModel):
    original_field: str
    normalized_field: str
    original_value: str | None = None
    normalized_value: str | None = None
    original_unit: str | None = None
    transformed_unit: str | None = None
    confidence: float = Field(default=1.0, ge=0, le=1)
    assumption: str | None = None
    source: str | None = None
    status: DataStatus = DataStatus.READY


class MappingReport(BaseModel):
    source_name: str
    entries: list[MappingEntry] = Field(default_factory=list)
    not_used: list[MappingEntry] = Field(default_factory=list)
    hypotheses: list[dict] = Field(default_factory=list)
    validation_targets: dict = Field(default_factory=dict)

    def add(self, **kw) -> MappingEntry:
        e = MappingEntry(**{k: (str(v) if k in ("original_value", "normalized_value") and v is not None else v)
                            for k, v in kw.items()})
        self.entries.append(e)
        return e

    def skip(self, original_field: str, reason: str, status: DataStatus = DataStatus.NEEDS_CONFIRMATION,
             source: str | None = None, value=None):
        self.not_used.append(MappingEntry(original_field=original_field, normalized_field="(no usado)",
                                          original_value=None if value is None else str(value)[:200],
                                          assumption=reason, status=status, source=source, confidence=0.0))

    @property
    def status(self) -> DataStatus:
        sts = {e.status for e in self.entries}
        for s in (DataStatus.INVALID_INPUT, DataStatus.BLOCKED, DataStatus.MISSING_DATA):
            if s in sts:
                return s
        if DataStatus.NEEDS_CONFIRMATION in sts:
            return DataStatus.NEEDS_CONFIRMATION
        return DataStatus.READY

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for e in self.entries:
            out[e.status.value] = out.get(e.status.value, 0) + 1
        return out

    def to_markdown(self) -> str:
        lines = [f"# Informe de mapeo: {self.source_name}", "", f"Estado global: **{self.status.value}** {self.counts()}",
                 "", "| Campo original | Campo normalizado | Valor original | Valor normalizado | Unidades | "
                     "Confianza | Supuesto | Fuente | Estado |", "|---|---|---|---|---|---|---|---|---|"]
        for e in self.entries:
            u = f"{e.original_unit or ''} -> {e.transformed_unit or ''}" if e.original_unit or e.transformed_unit else ""
            lines.append(f"| {e.original_field} | {e.normalized_field} | {e.original_value or ''} | "
                         f"{e.normalized_value or ''} | {u} | {e.confidence:.2f} | {e.assumption or ''} | "
                         f"{(e.source or '')[:80]} | {e.status.value} |")
        if self.not_used:
            lines += ["", "## Datos no utilizados por el motor", "", "| Campo | Motivo | Estado |", "|---|---|---|"]
            for e in self.not_used:
                lines.append(f"| {e.original_field} | {e.assumption} | {e.status.value} |")
        if self.hypotheses:
            lines += ["", "## Opciones convertidas en hipotesis (mecanismo explicito, sin factores de dias)", ""]
            for h in self.hypotheses:
                lines.append(f"- `{h['source_id']}` -> `{h['kind']}`: {h['note']}")
        return "\n".join(lines)
