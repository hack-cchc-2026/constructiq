"""Retroalimentacion del jefe de obra convertida en restricciones explicitas (Loop 1).

Las restricciones valen para la replanificacion en curso; no se vuelven reglas permanentes.
La interpretacion de texto es determinista y conservadora: lo que no se reconoce se informa
como no interpretado, nunca se adivina.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

HYPOTHESIS_KINDS = ("add_crew", "supplier_change", "material_option", "expedite_lot", "extended_shift")


class FeedbackConstraints(BaseModel):
    forbid_kinds: list[str] = Field(default_factory=list)  # tipos de hipotesis no admitidos
    max_incremental_cost_clp: int | None = Field(default=None, ge=0)
    max_makespan_h: int | None = Field(default=None, ge=0)
    source_text: str = ""
    unparsed: list[str] = Field(default_factory=list)  # frases no interpretadas (para confirmar)

    def model_post_init(self, _ctx) -> None:
        bad = [k for k in self.forbid_kinds if k not in HYPOTHESIS_KINDS]
        if bad:
            raise ValueError(f"tipos de hipotesis desconocidos: {bad}")

    def describe(self) -> list[str]:
        out = []
        if self.forbid_kinds:
            out.append("sin " + ", ".join(self.forbid_kinds))
        if self.max_incremental_cost_clp is not None:
            out.append(f"costo incremental <= {self.max_incremental_cost_clp:,} CLP")
        if self.max_makespan_h is not None:
            out.append(f"termino <= {self.max_makespan_h} h")
        return out


_PATTERNS = [
    (r"(no|sin)\b[^.;]*\bcuadrilla", "add_crew"),
    (r"(no|sin)\b[^.;]*\bproveedor", "supplier_change"),
    (r"(no|sin)\b[^.;]*\b(hormig[oó]n|material)\b[^.;]*(distinto|alternativ|especial|alta resistencia|hri)",
     "material_option"),
    (r"(no|sin)\b[^.;]*\b(turno|horas extra|s[aá]bado)", "extended_shift"),
    (r"(no|sin)\b[^.;]*\b(adelantar|urgente|expedit)", "expedite_lot"),
]


def parse_feedback(text: str) -> FeedbackConstraints:
    """Interpreta frases tipicas del jefe de obra. Ejemplo:
    "No puedo contratar otra cuadrilla. Tengo un presupuesto adicional de 500.000 CLP"."""
    low = text.lower()
    kinds = []
    for pat, kind in _PATTERNS:
        if re.search(pat, low) and kind not in kinds:
            kinds.append(kind)
    cost = None
    m = re.search(r"(presupuesto|m[aá]ximo|hasta|tope)[^.;\d]*([\d][\d.\s]*)\s*(clp|pesos|\$)?", low)
    if m:
        digits = re.sub(r"\D", "", m.group(2))
        if digits:
            cost = int(digits)
    if re.search(r"\b(sin|cero|ning[uú]n)\s+(costo|gasto)", low):
        cost = 0
    # un punto entre digitos es separador de miles, no fin de frase
    sentences = [s.strip() for s in re.split(r"(?<!\d)[.;\n]|[.;\n](?!\d)", text) if s.strip()]
    understood = []
    for s in sentences:
        sl = s.lower()
        if any(re.search(p, sl) for p, _ in _PATTERNS) or re.search(r"presupuesto|m[aá]ximo|tope|costo|gasto", sl):
            understood.append(s)
    return FeedbackConstraints(forbid_kinds=kinds, max_incremental_cost_clp=cost, source_text=text,
                               unparsed=[s for s in sentences if s not in understood])
