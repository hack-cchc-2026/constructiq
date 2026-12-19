"""Ajuste conversacional: condiciones del jefe de obra sobre una propuesta.

«No puedo gastar más de 800 mil y sin horas extra» -> ``FeedbackConstraints`` con
``max_incremental_cost_clp=800000`` y ``forbid_kinds=["extended_shift"]``.

- El monto y la intención de tope los extrae este módulo con reglas propias, porque
  ``parse_feedback`` (backend/agente) lee «800 mil» como 800 pesos y no reconoce «gastar más de»
  (pedido 8 del contrato, docs/contrato_analisis.md). Lo demás (sin cuadrilla, sin horas extra,
  sin cambiar proveedor...) lo sigue interpretando ``parse_feedback``.
- Igual que el reporte de terreno: el monto sale de un fragmento del texto. Si es ambiguo
  («como 800», «$800», «1,5» sin unidad) o hay dos topes distintos, se pregunta; nunca se supone.
- Lo que no se entiende se devuelve en ``no_entendido`` para decirlo en el chat («No entendí: …»).
"""
from __future__ import annotations

import re
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from constructiq.agents.feedback import HYPOTHESIS_KINDS, FeedbackConstraints, parse_feedback

NOMBRES_HIPOTESIS = {
    "add_crew": "cuadrilla adicional",
    "supplier_change": "proveedor alternativo",
    "material_option": "material alternativo",
    "expedite_lot": "despacho anticipado",
    "extended_shift": "turno extendido",
}
assert set(NOMBRES_HIPOTESIS) == set(HYPOTHESIS_KINDS)
# Prefijo del id de hipótesis que arma el orquestador (Orchestrator.propose_hypotheses) -> tipo.
_PREFIJOS = (("H-crew", "add_crew"), ("H-supplier", "supplier_change"), ("H-material", "material_option"),
             ("H-expedite", "expedite_lot"), ("H-shift", "extended_shift"))
EJEMPLO = "por ejemplo «hasta 800 mil», «$800.000» o «sin horas extra»"

_NUM = r"(?P<num>\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:[.,]\d+)?|una?|medio)"
_MULT = r"(?P<mult>millones|mill[oó]n|mil|lucas?|palos?)"
_MONTO = re.compile(
    rf"(?<![\w.,$])(?P<signo>\$\s*)?{_NUM}(?:\s*{_MULT})?(?:\s*(?P<moneda>clp|pesos))?(?!\w)",
    re.IGNORECASE)
# Un número seguido de estas unidades no es dinero («hasta 2 días», «no más de 3 cuadrillas»).
_NO_DINERO = re.compile(r"\s*(d[ií]as?|horas?|hrs?|h\b|semanas?|meses|pisos?|cuadrillas?|personas?|"
                        r"trabajadores|maestros|%|kg|m3|metros|toneladas|ton\b)", re.IGNORECASE)
_FACTOR = {"mil": 1_000, "luca": 1_000, "lucas": 1_000, "millon": 1_000_000, "millón": 1_000_000,
           "millones": 1_000_000, "palo": 1_000_000, "palos": 1_000_000}
# Intención de tope antes del monto: «no puedo gastar más de», «hasta», «máximo», «tope de»...
_TOPE_ANTES = re.compile(
    r"(?P<intencion>presupuesto|m[aá]ximo|hasta|tope|l[ií]mite|a lo m[aá]s|menos de|no m[aá]s de|"
    r"no (?:puedo|podemos|se puede|quiero|queremos|debo|hay que|alcanza para)?\s*"
    r"(?:gastar|pagar|invertir|superar|exceder|pasar(?:me|nos)?)(?: (?:de|m[aá]s de|los|las))?)"
    r"(?P<relleno>[^.;\n\d$]{0,30})$", re.IGNORECASE)
_TOPE_DESPUES = re.compile(r"\s*(?:como\s+)?(?:m[aá]ximo|de\s+tope|tope|de\s+presupuesto|como\s+l[ií]mite)\b",
                           re.IGNORECASE)
# «como 800», «unos 800»: un número aproximado sin unidad es un monto ambiguo; se pregunta.
_APROXIMADO = re.compile(r"\b(?:como|unos|unas|alrededor de|cerca de|aprox(?:imadamente)?\.?)\s*$", re.IGNORECASE)
_SIN_COSTO = re.compile(r"\b(?:sin|cero|ning[uú]n)\s+(?:costo|gasto)s?(?:\s+(?:adicional|extra)(?:es)?)?|"
                        r"\bsin\s+gastar(?:\s+(?:nada|m[aá]s|plata))?|\bno\s+(?:puedo|podemos)\s+gastar\s+nada",
                        re.IGNORECASE)
_ORACIONES = re.compile(r"(?<!\d)[.;\n]|[.;\n](?!\d)")


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Monto(_Base):
    valor_clp: Optional[int] = Field(None, description="None si el monto es ambiguo")
    fragmento: str
    inicio: int
    fin: int
    tope: bool = Field(description="El texto dice que es un tope (hasta, máximo, no gastar más de…)")


class Ajuste(_Base):
    texto: str
    restricciones: FeedbackConstraints
    condiciones: list[str] = Field(default_factory=list, description="Lo que se aplicará, en castellano")
    fragmento_monto: Optional[str] = None
    no_entendido: list[str] = Field(default_factory=list)
    pregunta: Optional[str] = None

    @property
    def aplicable(self) -> bool:
        return self.pregunta is None and bool(self.condiciones)


def clp(monto: int) -> str:
    return "$" + f"{monto:,}".replace(",", ".")


def tipo_hipotesis(hypothesis_id: Optional[str]) -> Optional[str]:
    if not hypothesis_id:
        return None
    return next((tipo for prefijo, tipo in _PREFIJOS if hypothesis_id.startswith(prefijo)), None)


def _valor(m: re.Match) -> tuple[Optional[int], bool]:
    """(pesos o None si es ambiguo, explícito): explícito = con $, unidad, «pesos» o miles con punto."""
    num, mult = m.group("num").lower(), (m.group("mult") or "").lower()
    miles = re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?", num) is not None
    explicito = bool(m.group("signo") or mult or m.group("moneda") or miles
                     or re.fullmatch(r"\d{4,}", num))
    if num in ("un", "una", "medio"):
        if not mult:
            return None, False
        base = 0.5 if num == "medio" else 1.0
    elif mult:
        # «1,5 millones» y «2.5 millones»: decimal. «1.500 millones»: miles.
        base = float(num.replace(".", "").replace(",", ".")) if miles else float(num.replace(",", "."))
    elif miles:
        base = float(num.split(",")[0].replace(".", ""))
    elif re.fullmatch(r"\d+", num):
        base = float(num)
    else:
        return None, explicito  # «1,5» sin unidad
    valor = base * _FACTOR.get(mult, 1)
    if valor != int(valor) or valor < 1_000:
        return None, explicito  # «$800»: un tope menor a mil pesos no se supone; se pregunta
    return int(valor), explicito


def _montos(texto: str) -> list[Monto]:
    salida = []
    oraciones = _oraciones(texto)
    for m in _MONTO.finditer(texto):
        unidad = m.group("mult") or m.group("signo") or m.group("moneda")
        if not unidad and (m.group("num").lower() in ("un", "una", "medio") or _NO_DINERO.match(texto, m.end())):
            continue
        valor, explicito = _valor(m)
        inicio_oracion = max((a for a, _ in oraciones if a <= m.start()), default=0)
        antes = _TOPE_ANTES.search(texto[inicio_oracion:m.start()])
        if antes and not explicito and re.search(r"\b(el|la|las|los|del|al)\b", antes.group("relleno"), re.I):
            antes = None  # «hasta el 20», «hasta las 8»: fecha u hora, no dinero
        despues = _TOPE_DESPUES.match(texto, m.end())
        aproximado = _APROXIMADO.search(texto[inicio_oracion:m.start()])
        if not (explicito or antes or despues or aproximado):
            continue  # «piso 6», «2 camiones»: no es un monto
        inicio = inicio_oracion + (antes or aproximado).start() if (antes or aproximado) else m.start()
        fin = despues.end() if despues else m.end()
        salida.append(Monto(valor_clp=valor, fragmento=texto[inicio:fin].strip(), inicio=inicio, fin=fin,
                            tope=bool(antes or despues)))
    return salida


def _oraciones(texto: str) -> list[tuple[int, int]]:
    cortes, desde = [], 0
    for m in _ORACIONES.finditer(texto):
        cortes.append((desde, m.start()))
        desde = m.end()
    cortes.append((desde, len(texto)))
    return [(a, b) for a, b in cortes if texto[a:b].strip()]


def _blanquear(texto: str, tramos: list[tuple[int, int]]) -> str:
    for a, b in tramos:
        texto = texto[:a] + " " * (b - a) + texto[b:]
    return texto


def interpretar(texto: str) -> Ajuste:
    """Condiciones del jefe de obra. Con ``pregunta`` no se aplica nada."""
    montos = _montos(texto)
    topes = [m for m in montos if m.tope]
    sin_costo = [] if topes else list(_SIN_COSTO.finditer(texto))
    pregunta, costo, fragmento = None, None, None
    # Sin intención de tope, un monto ambiguo («como 800») también se pregunta.
    ambiguos = [m for m in (topes or montos) if m.valor_clp is None]
    # Si hay un tope, cualquier otro monto del mensaje («hasta 800 mil o 1 millón») lo vuelve ambiguo.
    distintos = sorted({m.valor_clp for m in montos if m.valor_clp is not None}) if topes else []
    if ambiguos:
        pregunta = (f"No sé de cuánto es el tope en «{ambiguos[0].fragmento}». "
                    f"Escribe el monto completo, por ejemplo «hasta 800 mil» o «$800.000».")
    elif len(distintos) > 1:
        pregunta = (f"Mencionaste varios topes ({', '.join(clp(v) for v in distintos)}). "
                    "¿Cuál es el costo adicional máximo?")
    elif distintos:
        costo, fragmento = distintos[0], next(m.fragmento for m in topes if m.valor_clp == distintos[0])
    elif sin_costo:
        costo, fragmento = 0, sin_costo[0].group(0)
    else:
        sueltos = [m for m in montos if m.valor_clp is not None]
        if sueltos:
            pregunta = (f"¿{clp(sueltos[0].valor_clp)} es el tope de costo adicional? "
                        f"Escríbelo así: «hasta {clp(sueltos[0].valor_clp)}».")
    tramos = [(m.inicio, m.fin) for m in montos] + [(m.start(), m.end()) for m in sin_costo]
    resto = _blanquear(texto, tramos)
    prohibidos = parse_feedback(resto).forbid_kinds  # sin el monto: «sin costo ... cuadrilla» no prohíbe la cuadrilla
    no_entendido = []
    for a, b in _oraciones(texto):
        tiene_monto = any(x < b and y > a for x, y in tramos)
        if not tiene_monto and not parse_feedback(resto[a:b]).forbid_kinds:
            no_entendido.append(texto[a:b].strip())
    condiciones = []
    if pregunta is None:
        if costo is not None:
            condiciones.append("sin costo adicional" if costo == 0 else f"costo adicional ≤ {clp(costo)}")
        condiciones += [f"sin {NOMBRES_HIPOTESIS[k]}" for k in prohibidos]
    restricciones = FeedbackConstraints(forbid_kinds=prohibidos if pregunta is None else [],
                                        max_incremental_cost_clp=costo if pregunta is None else None,
                                        source_text=texto, unparsed=no_entendido)
    return Ajuste(texto=texto, restricciones=restricciones, condiciones=condiciones, fragmento_monto=fragmento,
                  no_entendido=no_entendido, pregunta=pregunta)


def combinar(anterior: Optional[FeedbackConstraints], nueva: FeedbackConstraints) -> FeedbackConstraints:
    """Las condiciones se acumulan en la conversación; un tope nuevo reemplaza al anterior."""
    if anterior is None:
        return nueva
    prohibidos = list(dict.fromkeys([*anterior.forbid_kinds, *nueva.forbid_kinds]))
    costo = (nueva.max_incremental_cost_clp if nueva.max_incremental_cost_clp is not None
             else anterior.max_incremental_cost_clp)
    plazo = nueva.max_makespan_h if nueva.max_makespan_h is not None else anterior.max_makespan_h
    return FeedbackConstraints(forbid_kinds=prohibidos, max_incremental_cost_clp=costo, max_makespan_h=plazo,
                               source_text=" / ".join(t for t in (anterior.source_text, nueva.source_text) if t),
                               unparsed=nueva.unparsed)


def describir(fc: Optional[FeedbackConstraints]) -> list[str]:
    if fc is None:
        return []
    salida = []
    if fc.max_incremental_cost_clp is not None:
        salida.append("sin costo adicional" if fc.max_incremental_cost_clp == 0
                      else f"costo adicional ≤ {clp(fc.max_incremental_cost_clp)}")
    salida += [f"sin {NOMBRES_HIPOTESIS[k]}" for k in fc.forbid_kinds]
    return salida


def frase(condiciones: list[str]) -> str:
    if not condiciones:
        return ""
    return condiciones[0] if len(condiciones) == 1 else ", ".join(condiciones[:-1]) + " y " + condiciones[-1]


def fuera_de_condiciones(alternativa, fc: Optional[FeedbackConstraints]) -> list[str]:
    """Por qué una alternativa no cumple las condiciones. Misma regla que el orquestador para el costo
    (``Orchestrator._handle``) más el tipo de hipótesis; un costo no cotizado no cumple un tope."""
    if fc is None:
        return []
    razones = []
    tope = fc.max_incremental_cost_clp
    if tope is not None:
        if alternativa.economics.get("cost_known", True) is False:
            razones.append(f"su costo no está cotizado y el tope es {clp(tope)}")
        elif alternativa.cost_clp > tope:
            razones.append(f"cuesta {clp(alternativa.cost_clp)}, sobre el tope de {clp(tope)}")
    if fc.max_makespan_h is not None and alternativa.makespan_h > fc.max_makespan_h:
        razones.append("termina después del plazo pedido")
    tipo = tipo_hipotesis(alternativa.hypothesis_id)
    if tipo in fc.forbid_kinds:
        razones.append(f"usa {NOMBRES_HIPOTESIS[tipo]}")
    return razones
