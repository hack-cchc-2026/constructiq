"""Panel «Ver análisis del agente»: el objeto ``analisis`` de docs/contrato_analisis.md.

Solo se muestra lo que está calculado: la ``Proposal`` y su traza (orquestador), el veto y la
disponibilidad de los lotes (abastecimiento) y las condiciones que puso el jefe de obra. Lo que
falta queda en ``None`` y el chat dice «Sin dato». Nada se estima aquí.

- ``pasos``: herramientas y transiciones del harness ordenadas por su hora (la traza las trae con
  ``timestamp``). Las decisiones de los agentes no traen hora (pedido 3 del contrato): van aparte,
  en el orden en que se registraron.
- ``costos``: el costo del atraso usa ``CONSTRUCTIQ_COSTO_DIARIO_CLP`` o el presupuesto del
  proyecto; sin ninguno es ``None``. El riesgo logístico sale de la holgura entre el inicio de cada
  partida y la disponibilidad de su lote en esa alternativa (misma lectura que el veto); el nivel
  usa el criterio de ``CRITERIO_RIESGO``, que se muestra junto a la tabla.
- ``diagnostico``: solo cuando la mejor alternativa deja atraso. El motivo y la restricción activa
  salen de la traza (``detencion``, ``sin_mejoras``, ``omitido``, ``restricciones_activas``). En el
  chat va solo ``linea``: la nota de cálculo del canal (o el atraso que queda) y dónde ver el
  detalle, sin repetir cifras que el chat ya muestra, para que la respuesta quepa en el celular.
  ``texto`` es el detalle completo y se muestra en el panel «Ver análisis del agente».
"""
from __future__ import annotations

import json
import logging
from collections import defaultdict
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from backend.abastecimiento import reglas
from backend.abastecimiento.comparacion import _fecha, _hora
from constructiq.agents.feedback import HYPOTHESIS_KINDS, FeedbackConstraints
from constructiq.domain.models import ApprovalStatus, Proposal

log = logging.getLogger(__name__)

from .ajuste import NOMBRES_HIPOTESIS, clp, describir, tipo_hipotesis
from .textos import costo_atraso as costo_atraso_clp, detalle_ahorro, numero

# Nivel de riesgo logístico según la holgura mínima de la alternativa (criterio del equipo, a la vista).
CRITERIO_RIESGO = ("Holgura = inicio de la partida − disponibilidad del lote, en días. "
                   "Negativa: vetada (parte antes de su material). Menos de 1 día: alto. "
                   "Hasta 3 días: medio. Más de 3 días: bajo.")
FUNDAMENTOS = dict(
    modelo="Programación de proyectos con modos y calendarios (MRCPSP) resuelta con OR-Tools CP-SAT.",
    objetivo=("Lexicográfico: primero el plazo (término de la obra), luego el costo incremental y luego la "
              "perturbación D = Σ w·|inicio − inicio de referencia| (horas laborales)."),
    restricciones=[
        "Precedencias entre partidas, con desfase.",
        "Capacidad de cada recurso (cuadrillas, grúa) en cada instante; unidades adicionales con costo fijo.",
        "Calendario laboral semanal: las partidas solo avanzan en horario de trabajo.",
        "Partidas indivisibles dentro de su ventana.",
        "Inventario de material no negativo: lotes que llegan y consumos de las partidas.",
        "Ninguna partida parte antes de la llegada de su material.",
    ],
    fuente="Docstring de backend/motor/constructiq/planning/cp_sat_solver.py (pedido 7: que el motor lo exponga)",
)
_HERRAMIENTAS = {
    "get_project_state": "Leer el estado de la obra",
    "calculate_passive_impact": "Calcular el impacto sin reorganizar",
    "run_cp_sat": "Optimizar el programa (CP-SAT)",
    "verify_schedule": "Verificar el programa de forma independiente",
    "identify_affected_activities": "Identificar las partidas afectadas",
    "generate_baseline": "Programa de referencia sin la contingencia",
    "evaluate_hypothesis": "Evaluar una hipótesis",
}
_TRANSICIONES = {
    "recibir_eventos": "Recibir los eventos", "validar_eventos": "Validar los eventos",
    "eventos_validados": "Eventos validados", "impacto_pasivo": "Simular sin reorganizar",
    "optimizar": "Optimizar", "verificar": "Verificar", "investigar_hipotesis": "Investigar hipótesis",
    "verificar_alternativas": "Verificar las alternativas", "proponer": "Proponer",
    "esperar_decision_humana": "Esperar la aprobación del jefe de obra",
}
_AGENTES = {"monitoreo": "Monitoreo", "matematico": "Matemático", "verificador": "Verificador",
            "investigador": "Investigador", "pareto": "Pareto", "comunicador": "Comunicador"}
# Causas de ``critical_chain`` (backend/motor/constructiq/planning/replanning.py).
_CAUSAS = {"PRECEDENCE": "precedencias", "RESOURCE": "capacidad de recursos", "RELEASE": "llegada de material",
           "MATERIAL": "inventario de material", "CALENDAR_WINDOW": "ventana del calendario",
           "PHYSICAL_WAIT": "espera física (curado)", "CUT": "partida en curso al corte",
           "FIXED": "partida fija", "START": "inicio de la obra", "UNKNOWN": "sin clasificar"}
# Textos de la traza (sin tildes) -> castellano para mostrar. Lo que no está aquí se muestra tal cual.
_MOTIVOS = {"tiempo de calculo agotado": "tiempo de cálculo agotado",
            "ninguna hipotesis mejora el plazo": "ninguna hipótesis mejora el plazo",
            "recuperacion suficiente": "recuperación suficiente",
            "sin atraso residual relevante": "sin atraso residual relevante"}
_PROGRAMAS = {"passive": "Sin reorganizar (A0)", "optimized": "Reprogramación (A1)"}


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Paso(_Base):
    orden: int
    tipo: Literal["herramienta", "transicion"]
    agente: Optional[str] = None
    titulo: str
    nombre: str = Field(description="Herramienta o acción tal como la registra la traza")
    estado: Optional[str] = None
    hora: Optional[str] = None
    duracion_ms: Optional[float] = None
    detalle: Optional[str] = None


class Decision(_Base):
    agente: str
    accion: str
    detalle: str


class Restriccion(_Base):
    tipo: Literal["suministro", "evento", "cadena_critica", "jefe_obra"]
    detalle: str
    fuente: str


class Verificacion(_Base):
    programa: str
    aprobado: bool
    violaciones: list[str] = Field(default_factory=list)
    chequeos: list[str] = Field(default_factory=list)


class Solver(_Base):
    metodo: Optional[str] = None
    estado: Optional[str] = None
    tiempo_s: Optional[float] = None
    brecha: Optional[float] = None
    cota_inferior_h: Optional[int] = None


class Alternativa(_Base):
    id: str
    nombre: str
    termino: str
    plazo_h: int
    dias_atraso: float = Field(description="Respecto del programa vigente")
    recupera_dias: Optional[float] = None
    costo_clp: Optional[int] = Field(None, description="None si el costo no está cotizado")
    cambios: Optional[int] = None
    perturbacion: Optional[float] = None
    aprobable: bool
    exploratoria: bool
    requiere_confirmar: list[str] = Field(default_factory=list)
    dominada: bool
    recomendada: bool
    ofrecida: bool
    motivo: Optional[str] = Field(None, description="Por qué no se ofrece en el chat")
    nota: Optional[str] = Field(None, description="Lo que el chat resume y conviene leer completo")
    frente: Literal["ejecutable", "exploratorio", "fuera"]
    riesgos: list[str] = Field(default_factory=list)
    verificacion: Optional[str] = None
    solver: Solver


class HipotesisEvaluada(_Base):
    id: str
    tipo: Optional[str] = None
    nombre: str
    mejora_dias: Optional[float] = None
    prima_clp: Optional[int] = None
    falta: list[str] = Field(default_factory=list)
    alternativa: Optional[str] = None


class Riesgo(_Base):
    nivel: Literal["vetada", "alto", "medio", "bajo", "sin_dependencias", "sin_dato"]
    holgura_dias: Optional[float] = None
    lote: Optional[str] = None
    lote_nombre: Optional[str] = None
    partida: Optional[str] = None
    partida_nombre: Optional[str] = None
    detalle: str


class Costo(_Base):
    id: str
    nombre: str
    atraso_residual_dias: float
    sobrecosto_clp: Optional[int] = None
    costo_atraso_clp: Optional[int] = None
    costo_total_clp: Optional[int] = None
    riesgo: Riesgo
    partidas_modificadas: Optional[int] = None


class Dependencia(_Base):
    lote: str
    lote_nombre: Optional[str] = None
    material: str
    proveedor: str
    disponible: Optional[str] = None
    partidas_pendientes: int
    holgura_dias: Optional[float] = Field(None, description="En la alternativa recomendada")


class Boton(_Base):
    tipo: str
    nombre: str
    recalcula: bool
    habilitado: bool = True
    nota: Optional[str] = None


class Diagnostico(_Base):
    impacto_dias: float
    recupera_dias: float
    atraso_residual_dias: float
    sin_mejora: bool
    restriccion_activa: Optional[str] = None
    motivo: Optional[str] = None
    hipotesis: list[HipotesisEvaluada] = Field(default_factory=list)
    botones: list[Boton] = Field(default_factory=list)
    linea: str = Field(description="Una línea para el chat: nota de cálculo (o atraso que queda) y dónde ver el detalle")
    texto: str = Field(description="Detalle completo para el panel: motivo, alternativa no ofrecida, cadena crítica")


class Tiempos(_Base):
    estado_corrida: Optional[str] = None
    solver_s: Optional[float] = None
    total_s: Optional[float] = None
    herramientas: Optional[int] = None
    fallidas: Optional[int] = None


class Analisis(_Base):
    propuesta_id: str
    estado: str
    origen: Literal["abastecimiento", "evento_directo"]
    ruta: list[str] = Field(default_factory=list)
    pasos: list[Paso] = Field(default_factory=list)
    decisiones: list[Decision] = Field(default_factory=list)
    restricciones: list[Restriccion] = Field(default_factory=list)
    verificaciones: list[Verificacion] = Field(default_factory=list)
    alternativas: list[Alternativa] = Field(default_factory=list)
    hipotesis: list[HipotesisEvaluada] = Field(default_factory=list)
    costos: list[Costo] = Field(default_factory=list)
    costo_diario_clp: Optional[int] = None
    costo_diario_fuente: Optional[str] = None
    criterio_riesgo: str = CRITERIO_RIESGO
    dependencias: list[Dependencia] = Field(default_factory=list)
    supuestos: list[str] = Field(default_factory=list)
    evidencia_pendiente: list[str] = Field(default_factory=list)
    condiciones: list[str] = Field(default_factory=list)
    diagnostico: Optional[Diagnostico] = None
    tiempos: Tiempos
    fundamentos: dict = Field(default_factory=lambda: dict(FUNDAMENTOS))
    utilizacion: Optional[dict] = Field(None, description="Pedido 5: el motor no la entrega")
    pendientes_motor: list[str] = Field(default_factory=list,
                                        description="Lo que el panel no puede mostrar todavía (contrato)")


def dias(horas: Optional[float]) -> Optional[float]:
    if horas is None:
        return None
    d = round(horas / 24, 1)
    return int(d) if d == int(d) else d


VER_DETALLE = "Detalle en «Ver análisis del agente»."


def _n_dias(horas: float) -> str:
    d = dias(horas)
    return f"{str(d).replace('.', ',')} {'día' if d == 1 else 'días'}"


def _decisiones(propuesta: Proposal, accion: str) -> list[dict]:
    return [t["detail"] for t in propuesta.trace if t.get("type") == "decision" and t.get("action") == accion]


def _ultima(propuesta: Proposal, accion: str) -> Optional[dict]:
    d = _decisiones(propuesta, accion)
    return d[-1] if d else None


def corte_h(propuesta: Proposal) -> Optional[int]:
    """Hora de corte con que se calculó la propuesta (decisión ``corte_y_eventos``)."""
    d = _ultima(propuesta, "corte_y_eventos")
    return None if d is None else d.get("cut_h")


NO_APLICA = "No aplica a este imprevisto"


def nota_alternativa(alternativa, base_h: int) -> Optional[str]:
    """Turno extendido: el motor lo aplica a toda la obra restante, no a una ventana de días.

    Por eso puede terminar semanas antes del programa vigente. El chat dice solo lo que recupera del
    imprevisto («Recuperaría los 7 días de atraso»); el panel muestra esto completo. Pedido a Benjamín:
    que el turno se aplique solo a una ventana de días (README, Pendientes).
    """
    if tipo_hipotesis(getattr(alternativa, "hypothesis_id", None)) != "extended_shift":
        return None
    diferencia = alternativa.makespan_h - base_h
    termino = (f"el término quedaría {_n_dias(-diferencia)} antes del programa vigente" if diferencia < 0
               else "el término quedaría igual que el programa vigente" if diferencia == 0
               else f"el término quedaría {_n_dias(diferencia)} después del programa vigente")
    return (f"El motor aplica el turno extendido a toda la obra restante, no solo a los días del imprevisto: "
            f"{termino}. Con un turno acotado a una ventana de días el resultado sería otro (pedido al motor).")


def hipotesis_aplicables(propuesta: Proposal, proyecto=None, cfg=None) -> set[str]:
    """Tipos de hipótesis que el investigador deriva de la cadena crítica de esta propuesta.

    Es la regla del propio orquestador (``Orchestrator.propose_hypotheses``, sin límite) sobre la
    cadena que dejó en la traza (``restricciones_activas``): un botón de otro tipo nunca puede servir,
    porque al tocarlo el investigador no tendría ninguna hipótesis de ese tipo que evaluar. No basta
    con ``hipotesis_seleccionadas``: el investigador elige solo las ``max_hypotheses`` primeras, y en la
    grúa de 5 días el turno extendido (siempre candidato) a veces queda cuarto. Sin la cadena o sin
    ``proyecto``/``cfg``, se usan las seleccionadas. Sin investigador activado, ninguna aplica.
    """
    cadena = _ultima(propuesta, "restricciones_activas")
    if cadena is not None and proyecto is not None and cfg is not None:
        from types import SimpleNamespace
        from constructiq.agents.orchestrator import Orchestrator
        try:
            candidatas = Orchestrator.propose_hypotheses(SimpleNamespace(cfg=cfg), cadena, proyecto, limit=None)
            return {h.kind for h in candidatas}
        except (KeyError, TypeError, AttributeError):
            log.warning("No se pudieron derivar las hipótesis de %s; se usan las seleccionadas", propuesta.id)
    seleccion = _ultima(propuesta, "hipotesis_seleccionadas") or {}
    return {t for t in (tipo_hipotesis(i) for i in seleccion.get("ids") or []) if t}


def motivo_traza(propuesta: Proposal) -> Optional[str]:
    """Por qué el investigador se detuvo o no se activó, tal como lo registra la traza."""
    for accion, clave in (("detencion", "reason"), ("sin_mejoras", "detail"), ("omitido", "reason")):
        d = _ultima(propuesta, accion)
        if d and d.get(clave):
            return _MOTIVOS.get(d[clave], d[clave])
    seleccion = _ultima(propuesta, "hipotesis_seleccionadas")
    if seleccion is not None and not seleccion.get("ids"):
        excluidas = _ultima(propuesta, "hipotesis_excluidas_por_jefe_obra")
        if excluidas and excluidas.get("ids"):
            return "no quedó ninguna hipótesis que evaluar: tus condiciones excluyeron " + ", ".join(excluidas["ids"])
        return "no hay hipótesis que evaluar con los datos de esta propuesta"
    return None


def restriccion_activa(propuesta: Proposal, proyecto) -> Optional[str]:
    d = _ultima(propuesta, "restricciones_activas")
    if not d:
        return None
    causas = sorted((d.get("causes") or {}).items(), key=lambda kv: -kv[1])
    nombres = {r.id: (r.name or r.id) for r in proyecto.resources}
    recursos = sorted((d.get("resources") or {}).items(), key=lambda kv: -kv[1])
    partes = [f"{_CAUSAS.get(c, c)} ({n})" for c, n in causas]
    texto = f"Cadena crítica de {d.get('length', '?')} partidas: " + ", ".join(partes)
    if recursos:
        texto += "; recursos: " + ", ".join(f"{nombres.get(r, r)} ({n})" for r, n in recursos)
    if d.get("lots"):
        texto += "; lotes: " + ", ".join(f"{l} ({n})" for l, n in d["lots"].items())
    return texto + "."


def hipotesis_evaluadas(propuesta: Proposal) -> list[HipotesisEvaluada]:
    por_h = {a.hypothesis_id: a.id for a in propuesta.alternatives if a.hypothesis_id}
    salida = []
    for d in _decisiones(propuesta, "hipotesis_evaluada"):
        tipo = tipo_hipotesis(d.get("id"))
        salida.append(HipotesisEvaluada(
            id=d["id"], tipo=tipo, nombre=NOMBRES_HIPOTESIS.get(tipo, d["id"]), mejora_dias=dias(d.get("G_H")),
            prima_clp=d.get("premium"), falta=list(d.get("missing") or []), alternativa=por_h.get(d["id"])))
    return salida


def _mejor(propuesta: Proposal):
    alternativas = {a.id: a for a in propuesta.alternatives}
    if propuesta.recommended_id in alternativas:
        return alternativas[propuesta.recommended_id]
    aprobables = [a for a in propuesta.alternatives if a.approvable]
    return min(aprobables, key=lambda a: (a.makespan_h, a.cost_clp)) if aprobables else None


def diagnostico(propuesta: Proposal, proyecto,
                condiciones: Optional[FeedbackConstraints] = None, ofrecidas: Optional[list[str]] = None,
                motivos: Optional[dict[str, str]] = None, nota_calculo: Optional[str] = None,
                aplicables: Optional[set[str]] = None) -> Optional[Diagnostico]:
    """Solo si la mejor alternativa ofrecida deja atraso: impacto, por qué no hay más y qué probar.

    ``nota_calculo`` es la nota del canal (``canal.nota_calculo``): si viene, encabeza la línea del chat.
    ``aplicables``: tipos de hipótesis con botón habilitado (por defecto, los que seleccionó el
    investigador para esta propuesta); los demás van atenuados con «No aplica a este imprevisto».

    ``ofrecidas`` y ``motivos`` vienen de la clasificación del canal (veto, ficha, condiciones). Si el
    agente encontró algo mejor que no se ofrece, se dice cuál y por qué.
    """
    if propuesta.status != ApprovalStatus.PROPOSED:
        return None
    mejor = _mejor(propuesta)
    if ofrecidas is not None:
        candidatas = [a for a in propuesta.alternatives if a.id in ofrecidas]
        mejor = min(candidatas, key=lambda a: (a.makespan_h, a.cost_clp)) if candidatas else None
    if mejor is None:
        return None
    residual = mejor.makespan_h - propuesta.baseline_makespan_h
    if residual <= 0:
        return None
    impacto = propuesta.passive_makespan_h - propuesta.baseline_makespan_h
    recupera = max(0, propuesta.passive_makespan_h - mejor.makespan_h)
    evaluadas = hipotesis_evaluadas(propuesta)
    motivo = motivo_traza(propuesta)
    activa = restriccion_activa(propuesta, proyecto)
    aplicables = hipotesis_aplicables(propuesta) if aplicables is None else aplicables
    botones = []
    for tipo in HYPOTHESIS_KINDS:
        previas = [h for h in evaluadas if h.tipo == tipo]
        nota = None
        if previas:
            h = previas[-1]
            nota = (f"ya evaluada: mejora {h.mejora_dias} días" if (h.mejora_dias or 0) > 0
                    else "ya evaluada: no mejora el plazo") + (f"; falta {', '.join(h.falta)}" if h.falta else "")
        prohibida = condiciones is not None and tipo in condiciones.forbid_kinds
        if prohibida:
            nota = "la descartaste en tus condiciones"
        elif tipo not in aplicables:
            nota = NO_APLICA
        habilitado = not prohibida and tipo in aplicables
        botones.append(Boton(tipo=tipo, nombre=NOMBRES_HIPOTESIS[tipo], recalcula=habilitado,
                             habilitado=habilitado, nota=nota))
    linea = f"{nota_calculo or f'Quedan {_n_dias(residual)} de atraso.'} {VER_DETALLE}"
    texto = f"Impacto estimado: {dias(impacto)} días."
    if recupera <= 0:
        texto += " Ninguna alternativa recupera plazo."
    else:
        texto += f" La mejor alternativa recupera {dias(recupera)} días y quedan {dias(residual)} de atraso."
    texto += f" Por qué no hay más: {motivo}." if motivo else " Por qué no hay más: Sin dato."
    mejores = sorted((a for a in propuesta.alternatives if a.makespan_h < mejor.makespan_h
                      and a.id not in (ofrecidas or [mejor.id]) and (motivos or {}).get(a.id)),
                     key=lambda a: a.makespan_h)
    if mejores:
        a = mejores[0]
        texto += (f" {a.label} ({a.id}) terminaría con {dias(max(0, a.makespan_h - propuesta.baseline_makespan_h))} "
                  f"días de atraso, pero no se ofrece: {motivos[a.id]}.")
    if condiciones is not None and condiciones.forbid_kinds:
        texto += " Tus condiciones excluyen: " + ", ".join(NOMBRES_HIPOTESIS[k] for k in condiciones.forbid_kinds) + "."
    if activa:
        texto += f" Restricción activa: {activa}"
    return Diagnostico(impacto_dias=dias(impacto), recupera_dias=dias(recupera), atraso_residual_dias=dias(residual),
                       sin_mejora=recupera <= 0, restriccion_activa=activa, motivo=motivo, hipotesis=evaluadas,
                       botones=botones, linea=linea, texto=texto)


# ---------------------------------------------------------------------- logística
def _holguras(integracion, propuesta: Proposal, alternativa) -> list[dict]:
    """Holgura de cada partida pendiente con material no utilizable: inicio − disponibilidad del lote.

    Misma lectura que el veto (``material_fuera_de_plazo``): lotes no utilizables hoy, partidas no
    fijas, ciclos de acero cubiertos por bodega fuera. Un lote disponible antes del corte no limita
    nada hacia adelante (si su entrega está vencida, lo dice la evidencia pendiente). Con svc.lock tomado.
    """
    corte = corte_h(propuesta) or 0
    svc = integracion.abastecimiento
    proyecto, asignacion, _ = integracion._criterio(propuesta)
    ciclos = {f["partida"]: f for f in (asignacion or {}).get("ciclos", [])}
    tramos = alternativa.schedule.by_id()
    salida = []
    for lote in svc.lotes.values():
        proveedor = svc.proveedores[lote.proveedor_id]
        if reglas.utilizable(lote, proveedor, svc.hoy):
            continue
        disponible = reglas.fecha_disponible(lote, proveedor, svc.hoy)
        limite = None if disponible is None else _hora(proyecto, disponible)
        if limite is not None and limite <= corte:
            continue
        for partida in lote.partidas:
            tramo = tramos.get(partida)
            if tramo is None or tramo.fixed:
                continue
            fila = ciclos.get(partida)
            if fila and fila["pendiente_despacho_kg"] == 0:
                continue
            salida.append(dict(lote=lote, proveedor=proveedor, partida=partida, disponible=disponible,
                               holgura_h=None if limite is None else tramo.start_h - limite))
    return salida


def _riesgo(filas: list[dict]) -> Riesgo:
    if not filas:
        return Riesgo(nivel="sin_dependencias", detalle="No depende de material pendiente.")
    sin_fecha = [f for f in filas if f["holgura_h"] is None]
    if sin_fecha:
        f = sin_fecha[0]
        return Riesgo(nivel="sin_dato", lote=f["lote"].id, partida=f["partida"],
                      detalle=f"{f['lote'].id} sin fecha de disponibilidad verificable.")
    f = min(filas, key=lambda x: x["holgura_h"])
    h = dias(f["holgura_h"])
    nivel = "vetada" if f["holgura_h"] < 0 else "alto" if f["holgura_h"] < 24 else \
        "medio" if f["holgura_h"] <= 72 else "bajo"
    return Riesgo(nivel=nivel, holgura_dias=h, lote=f["lote"].id, partida=f["partida"],
                  detalle=f"Holgura mínima {h} días: {f['partida']} y el lote {f['lote'].id} "
                          f"(disponible el {f['disponible'].isoformat()}).")


# ---------------------------------------------------------------------- traza
def _detalle_decision(accion: str, d: dict) -> str:
    if accion == "corte_y_eventos":
        return f"Corte en t={d.get('cut_h')} h con {len(d.get('events') or [])} evento(s)."
    if accion == "entregas_vencidas_sin_recepcion":
        lotes = d.get("lots") or []
        return f"{len(lotes)} entrega(s) vencida(s) sin recepción registrada."
    if accion == "veredicto":
        prog = _PROGRAMAS.get(d.get("schedule"), d.get("schedule"))
        return f"{prog}: {'aprobado' if d.get('passed') else 'rechazado'}" + (
            f", {len(d['violations'])} violación(es)" if d.get("violations") else "") + "."
    if accion == "recuperacion":
        return (f"Impacto {dias(d.get('impact_h'))} días; la reprogramación recupera {dias(d.get('recovered_h'))} "
                f"días ({d.get('recovered_pct')} %); atraso residual {dias(d.get('residual_delay_h'))} días.")
    if accion == "variantes_estabilidad":
        return f"{d.get('n')} variante(s) de menor perturbación."
    if accion == "hipotesis_seleccionadas":
        return "Hipótesis a evaluar: " + ", ".join(d.get("ids") or []) + "."
    if accion == "hipotesis_evaluada":
        falta = f"; falta {', '.join(d['missing'])}" if d.get("missing") else ""
        return f"{d.get('id')}: mejora {dias(d.get('G_H'))} días, prima {clp(d.get('premium') or 0)}{falta}."
    if accion in ("sin_mejoras", "detencion", "omitido"):
        texto = d.get("detail") or d.get("reason") or ""
        return _MOTIVOS.get(texto, texto).capitalize() + "."
    if accion == "frente":
        return (f"Frente ejecutable: {', '.join(d.get('non_dominated') or []) or 'ninguna'}; "
                f"exploratorio: {', '.join(d.get('exploratorio') or []) or 'ninguna'}.")
    if accion == "restricciones_jefe_obra":
        no = d.get("no_interpretado") or []
        return "Condiciones: " + "; ".join(d.get("detalle") or []) + (f". No interpretado: {no}" if no else "") + "."
    if accion == "hipotesis_excluidas_por_jefe_obra":
        return "Excluidas por el jefe de obra: " + ", ".join(d.get("ids") or []) + "."
    if accion == "restricciones_activas":
        causas = ", ".join(f"{_CAUSAS.get(c, c)} {n}" for c, n in (d.get("causes") or {}).items())
        return f"Cadena crítica de {d.get('length')} partidas: {causas}."
    return json.dumps(d, ensure_ascii=False, default=str)[:240]


def _decisiones_agrupadas(propuesta: Proposal) -> list[Decision]:
    salida: list[Decision] = []
    validadas = defaultdict(int)
    for t in propuesta.trace:
        if t.get("type") != "decision":
            continue
        accion, d = t["action"], t.get("detail") or {}
        if accion == "validacion":
            validadas[d.get("status")] += 1
            continue
        salida.append(Decision(agente=_AGENTES.get(t["agent"], t["agent"]), accion=accion,
                               detalle=_detalle_decision(accion, d)))
    if validadas:
        texto = ", ".join(f"{n} {estado}" for estado, n in validadas.items())
        salida.insert(0, Decision(agente="Monitoreo", accion="validacion", detalle=f"Eventos validados: {texto}."))
    return salida


def _pasos(propuesta: Proposal) -> list[Paso]:
    filas = []
    for k, t in enumerate(propuesta.trace):
        if t.get("type") == "tool":
            filas.append((t.get("timestamp") or "", k, Paso(
                orden=0, tipo="herramienta", agente=_AGENTES.get(t.get("agent"), t.get("agent")),
                titulo=_HERRAMIENTAS.get(t["tool"], t["tool"]), nombre=t["tool"], estado=t.get("status"),
                hora=t.get("timestamp"), duracion_ms=t.get("duration_ms"),
                detalle=t.get("error") or None)))
        elif t.get("type") == "transition":
            detalle = " · ".join(x for x in (t.get("condition"), t.get("result")) if x) or None
            filas.append((t.get("timestamp") or "", k, Paso(
                orden=0, tipo="transicion", agente=(t.get("actor") or "").replace("agent:", "") or None,
                titulo=_TRANSICIONES.get(t.get("action"), (t.get("action") or "").replace("_", " ")),
                nombre=f"{t.get('from_state')} → {t.get('to_state')}", estado=t.get("to_state"),
                hora=t.get("timestamp"), detalle=detalle)))
    filas.sort(key=lambda x: (x[0], x[1]))
    return [p.model_copy(update={"orden": i + 1}) for i, (_, _, p) in enumerate(filas)]


def _verificaciones(propuesta: Proposal) -> list[Verificacion]:
    veredictos = _decisiones(propuesta, "veredicto")
    herramientas = [t.get("summary") or {} for t in propuesta.trace
                    if t.get("type") == "tool" and t.get("tool") == "verify_schedule"]
    salida = []
    for k, v in enumerate(veredictos):
        resumen = herramientas[k] if len(herramientas) == len(veredictos) else {}
        chequeos = resumen.get("checks") or []
        salida.append(Verificacion(programa=_PROGRAMAS.get(v.get("schedule"), str(v.get("schedule"))),
                                   aprobado=bool(v.get("passed")),
                                   violaciones=[str(x) for x in v.get("violations") or []],
                                   chequeos=[str(c) for c in (chequeos if isinstance(chequeos, list) else chequeos)]))
    return salida


# ---------------------------------------------------------------------- objeto completo
def construir(propuesta: Proposal, integracion, *, ofrecidas: list[str], motivos: dict[str, str],
              condiciones: Optional[FeedbackConstraints], aplicables: Optional[set[str]] = None,
              costo_diario_clp: Optional[int], ahorro: Optional[dict] = None) -> Analisis:
    """``ofrecidas`` y ``motivos`` los decide el canal (veto, ficha, condiciones): aquí solo se muestran."""
    svc = integracion.abastecimiento
    proyecto = integracion.motor.ws.project
    material = propuesta.id in integracion.revisiones_propuestas
    metricas = next((t for t in propuesta.trace if t.get("type") == "run_metrics"), {})
    frente = _ultima(propuesta, "frente") or {}
    ejecutable, exploratorio = set(frente.get("non_dominated") or []), set(frente.get("exploratorio") or [])
    base_h = propuesta.baseline_makespan_h

    alternativas, costos, holguras = [], [], {}
    escenario = getattr(svc, "escenario_ahorro", None)
    if costo_diario_clp is not None:
        diario, fuente = costo_diario_clp, "CONSTRUCTIQ_COSTO_DIARIO_CLP (supuesto del equipo)"
    elif proyecto.budget.daily_avoidable_cost_clp is not None:
        diario, fuente = proyecto.budget.daily_avoidable_cost_clp, "presupuesto del proyecto"
    elif escenario is not None:
        # El mismo costo diario evitable que usan el chat y el párrafo del ahorro (abastecimiento).
        diario = escenario.diario_en_pesos()
        fuente = (f"simulación: {numero(escenario.evitable_pct)} % evitable de los gastos generales de referencia, "
                  f"{numero(escenario.gastos_uf, 2)} UF en {escenario.plazo_dias} días a "
                  f"${numero(escenario.uf_base_clp, 2)} por UF")
    else:
        diario, fuente = None, None
    with svc.lock:
        for a in propuesta.alternatives:
            holguras[a.id] = _holguras(integracion, propuesta, a)
    for a in propuesta.alternatives:
        conocido = a.economics.get("cost_known", True) is not False
        s = a.schedule
        alternativas.append(Alternativa(
            id=a.id, nombre=a.label, termino=_fecha(proyecto, a.makespan_h).isoformat(), plazo_h=a.makespan_h,
            dias_atraso=dias(max(0, a.makespan_h - base_h)), recupera_dias=dias(a.recovered_h),
            costo_clp=a.cost_clp if conocido else None, cambios=a.n_changes, perturbacion=a.disruption,
            aprobable=a.approvable, exploratoria=a.exploratory, requiere_confirmar=list(a.missing_evidence),
            dominada=a.dominated, recomendada=a.id == propuesta.recommended_id, ofrecida=a.id in ofrecidas,
            motivo=motivos.get(a.id), nota=nota_alternativa(a, base_h), riesgos=list(a.risks),
            frente="ejecutable" if a.id in ejecutable else "exploratorio" if a.id in exploratorio else "fuera",
            verificacion=s.verification_status.value if s.verification_status else None,
            solver=Solver(metodo=s.method, estado=s.solver_status.value if s.solver_status else None,
                          tiempo_s=s.solve_time_s, brecha=s.gap, cota_inferior_h=s.lower_bound_h)))
        atraso = dias(max(0, a.makespan_h - base_h))
        costo_atraso = costo_atraso_clp(max(0, a.makespan_h - base_h), diario)
        sobrecosto = a.cost_clp if conocido else None
        costos.append(Costo(
            id=a.id, nombre=a.label, atraso_residual_dias=atraso, sobrecosto_clp=sobrecosto,
            costo_atraso_clp=costo_atraso,
            costo_total_clp=None if sobrecosto is None or costo_atraso is None else sobrecosto + costo_atraso,
            riesgo=_riesgo(holguras[a.id]), partidas_modificadas=a.n_changes))

    mejor = _mejor(propuesta)
    restricciones, dependencias = [], []
    por_lote = defaultdict(list)
    for f in holguras.get(mejor.id if mejor else "", []) or next(iter(holguras.values()), []):
        por_lote[f["lote"].id].append(f)
    for lote_id, filas in por_lote.items():
        f0 = filas[0]
        disponible = f0["disponible"]
        hs = [f["holgura_h"] for f in filas if f["holgura_h"] is not None]
        dependencias.append(Dependencia(
            lote=lote_id, material=f0["lote"].material.value, proveedor=f0["proveedor"].nombre,
            disponible=disponible.isoformat() if disponible else None, partidas_pendientes=len(filas),
            holgura_dias=dias(min(hs)) if hs else None))
        restricciones.append(Restriccion(
            tipo="suministro", fuente="abastecimiento",
            detalle=(f"{lote_id}: sus {len(filas)} partida(s) pendiente(s) no parten antes del "
                     f"{disponible.isoformat()}." if disponible else f"{lote_id}: sin fecha de disponibilidad.")))
    for eid in propuesta.event_ids:
        registro = integracion.motor.events.get(eid)
        if registro is not None and registro.event.source != "abastecimiento":
            restricciones.append(Restriccion(tipo="evento", fuente=registro.event.source,
                                             detalle=registro.event.description or eid))
    activa = restriccion_activa(propuesta, proyecto)
    if activa:
        restricciones.append(Restriccion(tipo="cadena_critica", detalle=activa, fuente="investigador"))
    for c in describir(condiciones):
        restricciones.append(Restriccion(tipo="jefe_obra", detalle=c, fuente="ajuste del chat"))

    supuestos = []
    if fuente:
        supuestos.append(f"Costo diario del atraso: {clp(round(diario))} ({fuente}).")
        supuestos.append("Costo de cada opción en el chat: prima adicional del motor + días de atraso × costo "
                         "diario del atraso (tabla de arriba). Una prima sin cotizar se muestra como «costo extra "
                         "sin dato», nunca como $0.")
        if ahorro:
            supuestos.append(detalle_ahorro(ahorro))
    else:
        supuestos.append("Sin costo diario del atraso (CONSTRUCTIQ_COSTO_DIARIO_CLP): el costo del atraso queda Sin dato.")
    if any(a.economics.get("cost_known", True) is False for a in propuesta.alternatives):
        supuestos.append("Alternativas con costo no cotizado: su 0 CLP no es un costo real.")
    for r in restricciones:
        if r.tipo == "evento":
            registro = next((integracion.motor.events[e] for e in propuesta.event_ids if e in integracion.motor.events), None)
            criterios = [e for e in (registro.event.evidence if registro else []) if e.startswith("criterio:")]
            supuestos += [c.removeprefix("criterio:").strip() for c in criterios]
            break
    pendiente = sorted({e for a in propuesta.alternatives for e in a.missing_evidence})
    ficha = (integracion.fichas.get(propuesta.id) or {}).get("ficha") or {}
    pendiente += [m for m in (ficha.get("decision") or {}).get("motivos_provisional", []) if m not in pendiente]

    return Analisis(
        propuesta_id=propuesta.id, estado=propuesta.status.value,
        origen="abastecimiento" if material else "evento_directo", ruta=list(metricas.get("path") or []),
        pasos=_pasos(propuesta), decisiones=_decisiones_agrupadas(propuesta), restricciones=restricciones,
        verificaciones=_verificaciones(propuesta), alternativas=alternativas,
        hipotesis=hipotesis_evaluadas(propuesta), costos=costos, costo_diario_clp=None if diario is None else round(diario),
        costo_diario_fuente=fuente, dependencias=dependencias, supuestos=supuestos, evidencia_pendiente=pendiente,
        condiciones=describir(condiciones),
        diagnostico=diagnostico(propuesta, proyecto, condiciones, ofrecidas, motivos, aplicables=aplicables),
        tiempos=Tiempos(estado_corrida=metricas.get("state"), solver_s=metricas.get("solver_time_s"),
                        total_s=metricas.get("wall_time_s"), herramientas=metricas.get("tool_calls"),
                        fallidas=metricas.get("failed_tool_calls")),
        pendientes_motor=[
            "Progreso en vivo durante el cálculo (pedido 1): la actividad se muestra al terminar.",
            "Detalle del CP-SAT por fase (pedido 2).",
            "Hora de cada decisión (pedido 3).",
            "Uso de cuadrillas y grúa (pedido 5).",
        ])
