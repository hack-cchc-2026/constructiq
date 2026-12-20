"""Sesión del canal de terreno: mensaje -> normalizador -> Integracion -> respuesta para el chat.

- Solo remitentes autorizados (``ConfigTerreno``) reportan y aprueban.
- Cada ``mensaje_id`` se procesa una sola vez: un reintento devuelve la misma respuesta.
- Los mensajes se procesan de a uno (candado), así un reintento concurrente no duplica la novedad.
- Las novedades de material se registran en abastecimiento y la propuesta la calcula
  ``Integracion.proponer``, con el mensaje como evidencia del lote.
- Equipos y clima (grúa detenida, lluvia, viento): el normalizador arma un ``DisruptionEvent``
  validado con ``validate_event`` y la propuesta la calcula el motor (``submit_events``), sin
  registrar nada en abastecimiento.
- Veto logístico: una sola regla, ``Integracion.veto_logistico``. La usan el chat (qué se ofrece y
  por qué se descarta), ``Integracion.aprobar`` y el guardián que ``Integracion`` registra en el
  motor (``ReplanningService.approve`` lo ejecuta antes de aplicar cualquier alternativa).
- Aprobar: si la propuesta salió de ``Integracion.proponer`` se usa ``Integracion.aprobar``. Si
  salió de un evento directo al motor (grúa, clima) se revisan su estado y el veto (misma regla,
  para responder con la razón), se aprueba con ``motor.approve``, cuyo guardián revalida el veto
  con el estado vigente, y luego ``Integracion.conciliar()`` (ver README). La decisión final es
  siempre del motor: el chat no tiene una copia propia de la regla.
- Las alternativas vetadas (material antes de su llegada) no se ofrecen: van en ``descartadas``,
  con la razón verificable (fechas, lote y cobertura de bodega), y en ``vetos`` con el detalle.
- Ajustar: el jefe de obra pone condiciones a una propuesta («no puedo gastar más de 800 mil»).
  ``ajuste.interpretar`` saca el tope con reglas propias y lo demás con ``parse_feedback``; lo
  ambiguo se pregunta. Un evento directo se recalcula con ``motor.replan(constraints=...)`` y la
  propuesta nueva reemplaza a la anterior. Una propuesta de material se recalcula con
  ``Integracion.proponer(constraints=...)`` (PR #21), que también reemplaza a la anterior. Las
  condiciones quedan en la sesión: lo que no las cumple no se ofrece ni se aprueba.
- Hipótesis a pedido (cuadrilla, proveedor, despacho, turno): mismo recálculo, con los demás tipos
  excluidos; la respuesta dice lo que la traza dice de esa hipótesis.
- ``analisis``: el objeto del panel «Ver análisis del agente» (``analisis.construir``).
"""
from __future__ import annotations

import logging
import re
from decimal import Decimal
from threading import Lock
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from backend.abastecimiento.integracion import Integracion, mensaje_veto
from constructiq.agents.feedback import HYPOTHESIS_KINDS, FeedbackConstraints
from constructiq.domain.exceptions import StaleProposalError
from constructiq.domain.integrity import schedule_hash
from constructiq.domain.models import ApprovalStatus, Proposal

from .ajuste import EJEMPLO, NOMBRES_HIPOTESIS, combinar, describir, frase, fuera_de_condiciones, interpretar
from .analisis import (NO_APLICA, Analisis, Diagnostico, construir, corte_h, diagnostico, hipotesis_aplicables,
                       hipotesis_evaluadas, motivo_traza)

from .config import ConfigTerreno
from .entrada import (AYUDA, CODIGO, FUERA, LIMITE, advertencia, completa, elegir_opcion,
                      responde, revisar_intencion, seleccion_incierta)
from .normalizador import (EstadoNormalizacion, Normalizador, Resultado, describir_lote, elemento_del_lote,
                           nombre, piso_del_lote)
from .reporte import CATEGORIAS_EVENTO, Categoria, Extractor, MensajeTerreno, _tapar, extraer, normalizar
from .nombres import texto_chat
from .textos import cambios_opcion, costo_opcion

log = logging.getLogger(__name__)
MAX_OPCIONES = 3
# Largo máximo del texto del chat (un mensaje de WhatsApp legible). Las líneas opcionales que no
# caben se omiten del texto; su información sigue en los campos estructurados de RespuestaChat.
MAX_TEXTO_CHAT = 600
ID_PASIVO = "A0"  # el orquestador siempre llama A0 a «Mantener orden vigente (pasivo)»
NOMBRE_MANTENER = "Mantener el programa actual"
MARGEN_HIPOTESIS_S = 1.5  # generate_baseline y verificación de cada hipótesis, sobre los solves
# Rótulo con que se suma la respuesta del jefe de obra al mensaje que quedó con una pregunta.
ROTULOS = {"piso": "Piso:", "material": "Material:", "lote": None, "fecha": "Nueva entrega:", "inicio": "Desde:",
           "fin": "Hasta:"}


class NoAutorizado(PermissionError):
    pass


class Conflicto(ValueError):
    pass


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Opcion(_Base):
    opcion: int
    alternativa_id: str
    nombre: str
    dias_atraso: float = Field(description="Atraso del término respecto del programa vigente, en días")
    costo_clp: int = Field(description="Costo incremental (prima adicional del motor)")
    cambios: Optional[int] = None
    costo_atraso_clp: Optional[int] = Field(
        None, description="Días de atraso × costo diario evitable (el del párrafo del ahorro); None sin costo diario")
    costo_texto: str = Field("", description="Costo total para el chat: «≈ $6,0 M por atraso», «$0 extra»… "
                                             "(textos.costo_opcion)")
    cambios_texto: Optional[str] = Field(None, description="«9 cambios» o, al mantener el programa, "
                                                           "«222 partidas se atrasan»")
    recomendada: bool = False
    perturbacion_h: Optional[int] = Field(None, description="Perturbación respecto del programa vigente")
    huella: Optional[str] = Field(None, description="Inicio de la huella SHA-256 del programa")
    optimo_demostrado: bool = Field(False, description="Plazo igual a una cota inferior válida (brecha 0)")


class Veto(_Base):
    """Por qué no se ofrece una alternativa: una partida parte antes de que su material esté disponible."""
    alternativa_id: str
    nombre: str
    partida: str
    lote: str
    partida_nombre: Optional[str] = Field(None, description="Nombre amigable de la partida (solo presentación)")
    lote_nombre: Optional[str] = Field(None, description="Nombre amigable del lote (solo presentación)")
    inicio: str = Field(description="Fecha de inicio de la partida en la alternativa")
    disponible: Optional[str] = Field(None, description="Fecha de disponibilidad del lote; None si no es verificable")
    faltan_h: Optional[int] = None
    bodega_kg: Optional[int] = None
    pendiente_despacho_kg: Optional[int] = None
    motivo: str


class RespuestaChat(_Base):
    estado: Literal["propuesta", "falta_dato", "sin_cambios", "requiere_confirmacion", "sin_propuesta"]
    mensaje_id: str
    resumen: str
    preguntas: list[str] = Field(default_factory=list)
    lote_id: Optional[str] = None
    lote_nombre: Optional[str] = Field(None, description="Nombre amigable del lote (solo presentación)")
    codigos: dict[str, str] = Field(
        default_factory=dict, description="Nombre mostrado en el texto → código interno (para mostrarlo al pasar el mouse)")
    novedad_registrada: bool = False
    propuesta_id: Optional[str] = None
    estimacion_gg: Optional[dict] = None
    alternativas: list[Opcion] = Field(default_factory=list)
    descartadas: list[str] = Field(default_factory=list,
                                   description="Alternativas no ofrecidas por el veto de abastecimiento")
    vetos: list[Veto] = Field(default_factory=list, description="Detalle verificable de cada partida vetada")
    criterio_veto: Optional[str] = Field(None, description="Criterio del veto (ver Integracion.veto_logistico)")
    texto: str = Field(description="Texto listo para mostrar en el chat")
    interpretado: Optional[str] = Field(
        None, description="Si el mensaje respondía una pregunta: el texto combinado que se analizó")
    reemplaza: Optional[str] = Field(None, description="Propuesta que esta reemplaza (ajuste o hipótesis)")
    condiciones: list[str] = Field(default_factory=list, description="Condiciones del jefe de obra vigentes")
    no_entendido: list[str] = Field(default_factory=list, description="Frases del ajuste que no se interpretaron")
    recalculado: Optional[bool] = Field(None, description="Ajuste: True si el motor recalculó con las condiciones")
    diagnostico: Optional[Diagnostico] = Field(None, description="Si la mejor alternativa deja atraso")
    repetido: bool = False
    nota_calculo: Optional[str] = Field(
        None, description="Qué tan buena es la reprogramación: sin mejora en el tiempo dado, o sin óptimo demostrado")
    modo_calculo: Literal["interactivo", "exhaustivo"] = "interactivo"
    analisis_ampliado_sugerido: bool = Field(False, description="La política adaptativa sugiere el análisis ampliado")
    motivos_ampliado: list[str] = Field(default_factory=list)
    mejora_de: Optional[str] = Field(
        None, description="Análisis ampliado: propuesta interactiva de la que deriva. No la reemplaza: ambas siguen aprobables")


class SolicitudAmpliado(_Base):
    propuesta_id: str
    remitente: str


class SolicitudAjuste(_Base):
    mensaje_id: str = Field(min_length=1)
    propuesta_id: str
    remitente: str
    texto: str = Field(min_length=1, max_length=1000)


class SolicitudHipotesis(_Base):
    mensaje_id: str = Field(min_length=1)
    propuesta_id: str
    remitente: str
    tipo: Literal[HYPOTHESIS_KINDS]


class SolicitudAprobacion(_Base):
    propuesta_id: str
    alternativa_id: str
    remitente: str


class RespuestaAprobacion(_Base):
    estado: Literal["aprobado"] = "aprobado"
    propuesta_id: str
    alternativa_id: str
    version: int
    texto: str
    repetido: bool = False


def _dias(horas: int) -> float:
    d = round(horas / 24, 1)
    return int(d) if d == int(d) else d


def _texto_dias(d: float) -> str:
    d = int(d) if d == int(d) else d
    return f"{d} {'día' if d == 1 else 'días'}"


def _clp(monto: int) -> str:
    return "$" + f"{monto:,}".replace(",", ".")


def _lineas_opciones(alternativas: list[Opcion], nivel: int = 0) -> list[str]:
    """Una línea por opción: «2) Mantener el programa actual: 7 días de atraso, ≈ $6,0 M por atraso,
    222 partidas se atrasan». Si el texto no cabe en ``MAX_TEXTO_CHAT``: nivel 1 quita «de atraso» tras
    los días (el costo ya dice «por atraso»); nivel 2 quita además «(otra secuencia)», que queda en
    ``huella`` y ``perturbacion_h`` de la opción y en el panel. Las tarjetas del chat no cambian."""
    iguales = {}
    for o in alternativas:
        iguales.setdefault((o.dias_atraso, o.costo_clp, o.cambios), []).append(o)
    lineas = []
    for o in alternativas:
        cambios = f", {o.cambios_texto}" if o.cambios_texto else ""
        if nivel < 2 and len(iguales[(o.dias_atraso, o.costo_clp, o.cambios)]) > 1:
            # Mismo plazo, costo y cambios, otro programa (#23). En el chat basta con señalarlo: las
            # horas de perturbación van en perturbacion_h de la opción y en el panel.
            cambios += " (otra secuencia)"
        marca = " (recomendada)" if o.recomendada else ""
        atraso = "" if nivel >= 1 else " de atraso"
        lineas.append(f"{o.opcion}) {o.nombre}: {_texto_dias(o.dias_atraso)}{atraso}, {o.costo_texto}{cambios}{marca}")
    return lineas


def _largo_chat(lineas: list[str]) -> int:
    """Largo del texto como lo verá el chat: con nombres amigables (abreviados si no caben, ver
    ``nombres.texto_chat``), no con los códigos internos."""
    return len(texto_chat("\n".join(lineas))[0])


def opciones(propuesta: Proposal, vetos: Optional[dict[str, list[dict]]] = None) -> list[Opcion]:
    """Hasta 3 alternativas aprobables, distintas y sin veto de abastecimiento: la recomendada primero.

    Distintas = programa distinto (huella SHA-256). Dos programas con el mismo plazo, costo y número
    de cambios pero otra secuencia se ofrecen los dos (se distinguen por perturbación y huella); el
    mismo programa repetido con otro nombre se ofrece una sola vez.
    """
    vetos = vetos or {}

    def orden(a):
        return (a.id != propuesta.recommended_id, a.dominated, a.makespan_h, a.cost_clp, a.n_changes or 0)

    vistas, salida = set(), []
    for a in sorted((a for a in propuesta.alternatives if a.approvable and a.id not in vetos
                     and a.same_schedule_as is None), key=orden):
        huella = schedule_hash(a.schedule)
        if huella in vistas:
            continue
        vistas.add(huella)
        gap = a.schedule.gap
        salida.append(Opcion(opcion=len(salida) + 1, alternativa_id=a.id, nombre=a.label,
                             dias_atraso=_dias(max(0, a.makespan_h - propuesta.baseline_makespan_h)),
                             costo_clp=a.cost_clp, cambios=a.n_changes,
                             recomendada=a.id == propuesta.recommended_id, perturbacion_h=a.disruption,
                             huella=huella[:12], optimo_demostrado=gap is not None and gap <= 0))
        if len(salida) == MAX_OPCIONES:
            break
    return salida


def _recupera_todo(propuesta: Proposal, alternativas: list[Opcion]) -> bool:
    """¿La reprogramación (A1) mejora a mantener el programa y alguna opción ofrecida no atrasa el término?"""
    a1 = next((a for a in propuesta.alternatives if a.id == "A1"), None)
    return (a1 is not None and a1.makespan_h < propuesta.passive_makespan_h
            and any(o.dias_atraso == 0 for o in alternativas))


def nota_calculo(propuesta: Proposal) -> Optional[str]:
    """Lo que el chat debe decir sobre la calidad de la reprogramación (A1), desde la traza del motor.

    Distingue: plazo óptimo demostrado (cota = plazo), mejor programa encontrado en el tiempo dado y
    ninguna mejora sobre mantener el orden vigente. Falta de convergencia no es imposibilidad.
    """
    d = next((t.get("detail") or {} for t in propuesta.trace
              if t.get("type") == "decision" and t.get("action") == "reprogramacion_resultado"), None)
    if d is None:
        return None
    limite = d.get("limite_s")
    tiempo = "sin tiempo para CP-SAT" if d.get("cp_sat_omitido") or not limite else f"en {limite:.0f} s de cálculo"
    rr = d.get("recuperacion_rapida") or {}
    if str(d.get("origen") or "").endswith("recuperacion_rapida"):
        usado = rr.get("usado_s")
        en = f" en {usado:.1f} s" if usado else ""
        return (f"La reprogramación es la primera solución factible y verificada de la búsqueda rápida{en}: "
                "no atrasa el término respecto del programa vigente y no agrega costo. No está demostrado que "
                "sea la de menor perturbación ni el plazo mínimo.")
    if d.get("optimo_demostrado"):
        return ("Con los recursos y restricciones del modelo no hay un programa que termine antes: "
                "el plazo de la reprogramación es óptimo demostrado.")
    if (d.get("mejora_vs_pasivo_h") or 0) <= 0:
        if propuesta.passive_makespan_h <= propuesta.baseline_makespan_h:
            return (f"Mantener el orden vigente ya cumple el término; la reprogramación no encontró un programa "
                    f"que termine antes ({tiempo}).")
        return (f"La reprogramación no encontró un programa que termine antes que mantener el orden vigente "
                f"({tiempo}). No está demostrado que el atraso sea inevitable: con más tiempo de cálculo "
                "podría aparecer una mejora.")
    return f"La reprogramación es el mejor programa encontrado {tiempo}; no está demostrado que sea el plazo mínimo."


def politica_adaptativa(propuesta: Proposal) -> dict:
    """¿Conviene un análisis ampliado tras la respuesta interactiva? Sin umbrales de un caso.

    Lo sugiere si: no hay alternativa aprobable, la recomendada deja atraso residual respecto del
    programa vigente, o la búsqueda rápida no encontró recuperación completa (UNKNOWN o INFEASIBLE).
    Si el pasivo no atrasa el término no hay nada que recuperar. Solo sugiere: el análisis lo pide
    el jefe de obra y su resultado es una propuesta nueva.
    """
    motivos: list[str] = []
    if propuesta.passive_makespan_h - propuesta.baseline_makespan_h > 0:
        rec = next((a for a in propuesta.alternatives if a.id == propuesta.recommended_id), None)
        residual = None if rec is None else rec.makespan_h - propuesta.baseline_makespan_h
        if rec is None:
            motivos.append("no hay una alternativa aprobable")
        elif residual > 0:
            motivos.append(f"la recomendada deja {residual} h de atraso residual")
        d = next((t.get("detail") or {} for t in propuesta.trace
                  if t.get("type") == "decision" and t.get("action") == "reprogramacion_resultado"), {})
        rr = d.get("recuperacion_rapida") or {}
        if rr.get("estado") in ("UNKNOWN", "INFEASIBLE") and (residual is None or residual > 0):
            motivos.append("la búsqueda rápida no encontró una recuperación completa a costo cero"
                           + (" (con esas condiciones no existe)" if rr.get("estado") == "INFEASIBLE" else
                              " en su tiempo; no está demostrado que no exista"))
    if any(t.get("type") == "decision" and t.get("action") == "variantes_diferidas" for t in propuesta.trace):
        motivos.append("las variantes de menor perturbación se difirieron: el análisis ampliado las calcula")
    return dict(sugerir=bool(motivos), motivos=motivos)


class SesionTerreno:
    def __init__(self, integracion: Integracion, config: Optional[ConfigTerreno] = None,
                 extractor: Optional[Extractor] = None, time_budget_s: float = 30):
        self.integracion = integracion
        self.config = config or ConfigTerreno.desde_entorno()
        self.extractor = extractor
        self.time_budget_s = time_budget_s
        self.lock = Lock()
        self.mensajes: dict[str, tuple[MensajeTerreno, RespuestaChat]] = {}
        self.evidencias: dict[str, list[str]] = {}
        self._resultados: dict[str, Resultado] = {}  # propuesta -> reporte normalizado (análisis ampliado)
        self.aprobaciones: dict[str, RespuestaAprobacion] = {}
        # remitente -> (texto analizado, dato preguntado) del último mensaje que quedó con pregunta
        # remitente → (texto analizado, dato que se preguntó, lotes ofrecidos en la pregunta)
        self.pendientes: dict[str, tuple[str, Optional[str], list[str]]] = {}
        self.turnos: dict[str, tuple[str, ...]] = {}
        # Condiciones del jefe de obra por propuesta (las hereda la propuesta que la reemplaza).
        self.condiciones: dict[str, FeedbackConstraints] = {}
        # Ajustes e hipótesis: mensaje_id -> (clave de la solicitud, respuesta).
        self.ajustes: dict[str, tuple[tuple, RespuestaChat]] = {}

    @property
    def svc(self):
        return self.integracion.abastecimiento

    @property
    def motor(self):
        return self.integracion.motor

    def _autorizar(self, remitente: str) -> None:
        if not self.config.autorizado(remitente):
            raise NoAutorizado(f"Remitente no autorizado: {remitente}")

    # ------------------------------------------------------------------ mensajes
    def recibir(self, mensaje: MensajeTerreno) -> RespuestaChat:
        self._autorizar(mensaje.remitente)
        with self.lock:
            if mensaje.mensaje_id in self.ajustes:
                raise Conflicto(f"El id {mensaje.mensaje_id} ya se usó con otro mensaje")
            previo = self.mensajes.get(mensaje.mensaje_id)
            if previo is not None:
                anterior, respuesta = previo
                if (anterior.remitente, anterior.texto) != (mensaje.remitente, mensaje.texto):
                    raise Conflicto(f"El id {mensaje.mensaje_id} ya se usó con otro mensaje")
                return respuesta.model_copy(update={"repetido": True})
            respuesta = self._procesar(mensaje)
            if len(mensaje.texto) <= LIMITE:
                self.mensajes[mensaje.mensaje_id] = (mensaje, respuesta)
            return respuesta

    def _combinar(self, mensaje: MensajeTerreno) -> Optional[str]:
        """Si el mensaje responde la pregunta anterior, el texto combinado que se debe analizar.

        Un mensaje que por sí solo es un reporte (categoría y material reconocidos, o un imprevisto de
        equipos o clima) es un reporte nuevo.
        """
        pendiente = self.pendientes.get(mensaje.remitente)
        if pendiente is None:
            return None
        texto, falta, ofrecidos = pendiente
        if seleccion_incierta(mensaje.texto):
            return None
        lotes = {i: self.svc.lotes[i] for i in ofrecidos if i in self.svc.lotes}
        elegido = elegir_opcion(mensaje.texto, {
            i: {"material": l.material, "piso": piso_del_lote(l), "elemento": elemento_del_lote(l)}
            for i, l in lotes.items()})
        if elegido:  # «el de muros del 6», «sí, ese»: se agrega el lote elegido, con su nombre, al texto
            descripcion = describir_lote(lotes[elegido])
            return f"{texto.rstrip(' .')}. Es el {descripcion} ({elegido}): {mensaje.texto.strip()}"
        if re.search(CODIGO, normalizar(mensaje.texto)):
            return None
        if not responde(mensaje.texto, falta):
            if completa(mensaje.texto, falta):  # frase libre con el dato: se suma tal cual
                return f"{texto.rstrip(' .')}. {mensaje.texto.strip()}"
            return None
        rotulo = ROTULOS.get(falta)
        if falta in ("inicio", "fin") and re.match(r"(hasta|desde|por|durante)\b", normalizar(mensaje.texto)):
            rotulo = None  # «hasta el viernes» ya dice qué responde
        return f"{texto.rstrip(' .')}. {rotulo + ' ' if rotulo else ''}{mensaje.texto.strip()}"

    def _extraer(self, mensaje, analizado, combinado, hoy):
        """Las reglas resuelven los reportes reconocidos. El LLM solo intenta lo desconocido."""
        if not getattr(self.extractor, "acepta_contexto", False):
            return extraer(analizado, hoy, self.extractor), False
        reglas = extraer(analizado, hoy)
        if reglas.categoria != Categoria.DESCONOCIDA or reglas.ambiguedades or combinado:
            return reglas, False
        # No entregar al modelo una pregunta anterior si la respuesta no eligió nada.
        # Un saludo o un «no» nunca heredan el atraso del turno anterior.
        return self.extractor.extraer(mensaje, hoy), True

    def _olvidar_pregunta(self, remitente):
        self.pendientes.pop(remitente, None)
        self.turnos.pop(remitente, None)

    def _procesar(self, mensaje: MensajeTerreno) -> RespuestaChat:
        def aviso(motivo):
            pendiente = self.pendientes.get(mensaje.remitente)
            guia = AYUDA if not pendiente else (
                f"Para continuar indica el dato pendiente ({pendiente[1]}) o escribe «cancelar» para descartarlo.")
            return RespuestaChat(estado="falta_dato", mensaje_id=mensaje.mensaje_id,
                                 resumen=motivo, preguntas=[guia], texto=motivo + "\n" + guia)

        if len(mensaje.texto) > LIMITE:
            return aviso(advertencia(mensaje.texto))
        if normalizar(mensaje.texto) in {"cancelar", "olvidar", "cancelar reporte"}:
            self._olvidar_pregunta(mensaje.remitente)
            return aviso("No hay preguntas pendientes. El programa y las propuestas se mantienen.")
        if mensaje.remitente in self.pendientes:
            t = normalizar(mensaje.texto)
            if seleccion_incierta(t) and (re.search(CODIGO, t) or
                                           extraer(mensaje, self.svc.hoy).categoria == Categoria.DESCONOCIDA):
                return aviso("No seleccioné una opción. Confirma una sola alternativa sin negaciones.")
        combinado = self._combinar(mensaje)
        if not combinado and mensaje.remitente in self.pendientes and re.search(CODIGO, normalizar(mensaje.texto)):
            return aviso("Indica un único código exacto de las opciones ofrecidas.")
        analizado = mensaje.model_copy(update={"texto": combinado}) if combinado else mensaje
        motivo = advertencia(analizado.texto)
        if motivo:
            return aviso(motivo)
        with self.svc.lock:
            hoy = self.svc.hoy
        reporte, consultado = self._extraer(mensaje, analizado, combinado, hoy)
        if reporte.descartes_llm:
            return aviso("Hay datos que no pude verificar en tu mensaje. No registré cambios.")
        anteriores = self.turnos.get(mensaje.remitente, ()) if combinado else ()
        if combinado:
            # El rótulo o el nombre del catálogo son interpretación, nunca una cita literal.
            fuentes = (*anteriores, mensaje.texto)
            fragmentos = {k: v if any(v in normalizar(t) for t in fuentes) else mensaje.texto
                          for k, v in reporte.fragmentos.items()}
            reporte = reporte.model_validate({**reporte.model_dump(), "texto_original": mensaje.texto,
                                               "turnos_anteriores": anteriores, "fragmentos": fragmentos})
        if reporte.evento_no_conectado and reporte.categoria == Categoria.DESCONOCIDA:
            que = reporte.evento_no_conectado.split(": ", 1)[-1]
            return aviso(f"Entendí que informas {que}. Todavía no puedo reprogramar ese tipo de novedad "
                         f"desde el chat, así que no registré cambios.")
        if reporte.ambiguedades and reporte.categoria in CATEGORIAS_EVENTO:
            return aviso("Hay datos contradictorios. Envía un solo incidente con fechas claras.")
        if reporte.categoria == Categoria.DESCONOCIDA:
            if (reporte.material is not None and (reporte.piso or reporte.elemento) and not reporte.ambiguedades
                    and not re.search(r"\d", _tapar(normalizar(analizado.texto)))  # sin fechas mal escritas
                    and re.search(r"\b(?:llega\w*|viene\w*|vendria\w*|despach\w*|entreg\w*)\b",
                                  normalizar(analizado.texto))):
                # Mensaje cortado («el hormigón del sexto piso llega con una semana…»): el lote se reconoce,
                # el hecho no. Se pregunta el dato, sin suponer que es un atraso.
                que = (f"el {nombre(reporte.material)}" + (f" de {reporte.elemento.value}" if reporte.elemento else "")
                       + (f" del piso {reporte.piso}" if reporte.piso else ""))
                self.pendientes[mensaje.remitente] = (analizado.texto, "fecha", [])
                pregunta = f"¿Qué pasa con {que}? ¿Cuántos días de atraso trae o qué día llega?"
                return RespuestaChat(estado="falta_dato", mensaje_id=mensaje.mensaje_id,
                                     resumen="Falta el atraso o la fecha de entrega.", preguntas=[pregunta],
                                     texto="Falta el atraso o la fecha de entrega.\n" + pregunta,
                                     interpretado=combinado)
            return aviso(FUERA)
        if reporte.categoria not in CATEGORIAS_EVENTO and reporte.material is None:
            if not reporte.ambiguedades and not re.search(
                    r"\b(?:despacho|material|ensayo|certificado|lote|proveedor|planta|entrega)\b",
                    normalizar(analizado.texto)):
                return aviso(FUERA)
            if not reporte.ambiguedades:
                return aviso("Indica el material y el piso en un reporte completo. No registré cambios.")
        # Nunca mantener el candado de abastecimiento durante una consulta externa.
        if not consultado and not reporte.ambiguedades:
            motivo = revisar_intencion(analizado.texto, getattr(self.motor, "llm", None))
            if motivo:
                return aviso(motivo)
        with self.svc.lock:
            if self.svc.hoy != hoy:
                return aviso("El día de obra cambió durante la consulta. Reenvía el reporte con la fecha actual.")
            resultado = Normalizador(self.svc, self.motor.ws.project, self.motor.ws.approved).normalizar(reporte)
            if resultado.estado == EstadoNormalizacion.falta_dato and resultado.falta in ROTULOS:
                previo = self.pendientes.get(mensaje.remitente)
                if not combinado or previo is None or resultado.falta != previo[1]:
                    self.turnos[mensaje.remitente] = (*anteriores, mensaje.texto)
                    self.pendientes[mensaje.remitente] = (analizado.texto, resultado.falta, resultado.opciones)
            elif resultado.estado != EstadoNormalizacion.falta_dato:
                self._olvidar_pregunta(mensaje.remitente)
            if resultado.estado != EstadoNormalizacion.listo:
                return self._sin_novedad(mensaje, resultado).model_copy(update={"interpretado": combinado})
            if resultado.evento is None:
                self.svc.registrar(resultado.novedad)
                self.evidencias.setdefault(resultado.lote_id, [])
                self.evidencias[resultado.lote_id] += [e for e in resultado.evidencia
                                                       if e not in self.evidencias[resultado.lote_id]]
        if resultado.evento is not None:  # el motor calcula fuera del candado de abastecimiento
            return self._evento(mensaje, resultado, combinado)
        base = dict(mensaje_id=mensaje.mensaje_id, lote_id=resultado.lote_id, novedad_registrada=True,
                    interpretado=combinado)
        try:
            calculo = self.integracion.proponer(dict(self.evidencias), time_budget_s=self.time_budget_s)
        except Exception as error:  # la novedad ya quedó registrada: se informa y no se reintenta
            log.exception("No se pudo calcular la propuesta de %s", mensaje.mensaje_id)
            resumen = f"{resultado.resumen} Quedó registrado, pero no se pudo calcular una propuesta: {error}"
            return RespuestaChat(estado="sin_propuesta", resumen=resumen, texto=resumen, **base)
        return self._con_calculo(resultado.resumen, calculo, base, resultado=resultado)

    def _evento(self, mensaje: MensajeTerreno, r: Resultado, combinado: Optional[str]) -> RespuestaChat:
        """Grúa o clima: el evento va directo al motor, que suma los eventos abiertos anteriores."""
        base = dict(mensaje_id=mensaje.mensaje_id, interpretado=combinado)
        try:
            propuesta = self.motor.submit_events([r.evento], cut_h=r.evento.effective_h,
                                                 time_budget_s=self.time_budget_s)
        except Exception as error:
            log.exception("No se pudo calcular la propuesta de %s", mensaje.mensaje_id)
            resumen = f"{r.resumen} No se pudo calcular una propuesta: {error}"
            return RespuestaChat(estado="sin_propuesta", resumen=resumen, texto=resumen, **base)
        calculo = dict(estado=propuesta.status.value, propuesta=propuesta, comparacion=None)
        return self._con_calculo(r.resumen, calculo, base, resultado=r)

    def _vetos(self, propuesta: Proposal) -> dict[str, list[dict]]:
        """Alternativas vetadas por abastecimiento: id -> filas con ``motivo``.

        No hay regla propia aquí: es ``Integracion.veto_logistico``, la misma que revalida el motor
        al aprobar. Así lo que el chat descarta y lo que el motor rechaza no pueden divergir.
        """
        return self.integracion.veto_logistico(propuesta)["alternativas"]

    @staticmethod
    def _sin_novedad(mensaje: MensajeTerreno, r: Resultado) -> RespuestaChat:
        texto = "\n".join([r.resumen, *r.preguntas])
        return RespuestaChat(estado=r.estado.value, mensaje_id=mensaje.mensaje_id, resumen=r.resumen,
                             preguntas=r.preguntas, lote_id=r.lote_id, texto=texto)

    def _clasificar(self, propuesta: Proposal) -> tuple[list[Opcion], dict[str, str], dict, dict]:
        """Qué se ofrece y por qué no lo demás: (opciones, motivo por alternativa, veto, filas vetadas).

        Una sola clasificación para el chat, el panel y la aprobación: veto logístico (regla única de
        ``Integracion``), ficha de abastecimiento y condiciones del jefe de obra.
        """
        veto = self.integracion.veto_logistico(propuesta)
        vetos = veto["alternativas"]
        ficha = (self.integracion.fichas.get(propuesta.id) or {}).get("ficha")
        if ficha is None:  # evento directo al motor: no hay ficha de abastecimiento
            no_ejecutables = []
        else:
            validas = {a["id"] for a in ficha["alternativas"] if a["ejecucion"] == "ejecutable"}
            no_ejecutables = [a.id for a in propuesta.alternatives
                              if a.approvable and a.id not in validas and a.id not in vetos]
        fc = self.condiciones.get(propuesta.id)
        fuera = {a.id: razones for a in propuesta.alternatives
                 if a.id not in vetos and (razones := fuera_de_condiciones(a, fc))}
        alternativas = opciones(propuesta, {**vetos, **{aid: [] for aid in [*no_ejecutables, *fuera]}})
        motivos: dict[str, str] = {}
        for aid, filas in vetos.items():
            motivos[aid] = filas[0]["motivo"] + (f" (y {len(filas) - 1} partidas más)" if len(filas) > 1 else "")
        for aid in no_ejecutables:
            motivos[aid] = "no es ejecutable según la ficha de abastecimiento"
        for aid, razones in fuera.items():
            motivos.setdefault(aid, "no cumple tus condiciones: " + "; ".join(razones))
        alternativas = self._con_costos(propuesta, self._sin_repetir_el_pasivo(alternativas, motivos))
        ofrecidas = {o.alternativa_id for o in alternativas}
        # Misma regla que opciones(): duplicada = mismo programa (huella), no mismo plazo, costo y cambios.
        huellas = {schedule_hash(a.schedule): a.id for a in propuesta.alternatives if a.id in ofrecidas}
        for a in propuesta.alternatives:
            if a.id in ofrecidas or a.id in motivos:
                continue
            if not a.approvable:
                motivos[a.id] = ("requiere confirmar: " + ", ".join(a.missing_evidence) if a.missing_evidence
                                 else "; ".join(a.risks) or "no es aprobable")
            elif a.same_schedule_as is not None:
                motivos[a.id] = f"mismo programa que {a.same_schedule_as}"
            elif schedule_hash(a.schedule) in huellas:
                motivos[a.id] = f"mismo programa que {huellas[schedule_hash(a.schedule)]}"
            else:
                motivos[a.id] = f"fuera de las {MAX_OPCIONES} mejores"
        return alternativas, motivos, veto, vetos

    @staticmethod
    def _sin_repetir_el_pasivo(alternativas: list[Opcion], motivos: dict[str, str]) -> list[Opcion]:
        """Si la recomendada no termina antes que mantener el orden vigente, una sola opción: el pasivo.

        Dos opciones con los mismos días no son una decisión. El pasivo se ofrece como «Mantener el
        programa actual», sin marca de recomendada, y las que no ganan días no se ofrecen (el motivo
        queda en el panel). Una opción que sí termina antes que el pasivo se sigue ofreciendo.
        """
        pasivo = next((o for o in alternativas if o.alternativa_id == ID_PASIVO), None)
        recomendada = next((o for o in alternativas if o.recomendada), None)
        if pasivo is None or recomendada is None or recomendada is pasivo \
                or recomendada.dias_atraso < pasivo.dias_atraso:
            return alternativas
        mejores = [o for o in alternativas if o is not pasivo and o.dias_atraso < pasivo.dias_atraso]
        for o in alternativas:
            if o is not pasivo and o not in mejores:
                motivos[o.alternativa_id] = "mismo atraso que mantener el programa actual"
        mantener = pasivo.model_copy(update={"nombre": NOMBRE_MANTENER, "recomendada": False})
        return [o.model_copy(update={"opcion": i}) for i, o in enumerate([*mejores, mantener], start=1)]

    def costo_diario(self) -> Optional[Decimal]:
        """El costo diario evitable que usa el párrafo del ahorro (``EscenarioAhorro`` de abastecimiento):
        el configurado (``CONSTRUCTIQ_COSTO_DIARIO_CLP`` o el proyecto) o, sin él, el 50 % de los gastos
        generales de referencia. None si la sesión no tiene escenario."""
        escenario = getattr(self.integracion.abastecimiento, "escenario_ahorro", None)
        return None if escenario is None else escenario.diario_en_pesos()

    def _con_costos(self, propuesta: Proposal, alternativas: list[Opcion]) -> list[Opcion]:
        """Textos de cada opción: costo total (prima + atraso valorizado) y cambios. Solo presentación."""
        diario = self.costo_diario()
        alts = {a.id: a for a in propuesta.alternatives}
        salida = []
        for o in alternativas:
            a = alts.get(o.alternativa_id)
            if a is not None:
                atraso, texto = self.costo_alternativa(propuesta, a, diario)
            else:
                atraso, texto = costo_opcion(o.costo_clp, o.dias_atraso * 24, diario)
            salida.append(o.model_copy(update={
                "costo_atraso_clp": atraso, "costo_texto": texto,
                "cambios_texto": cambios_opcion(o.cambios, o.alternativa_id == ID_PASIVO)}))
        return salida

    _SIN_CALCULAR = object()

    def costo_alternativa(self, propuesta: Proposal, alternativa, diario=_SIN_CALCULAR) -> tuple[Optional[int], str]:
        """(costo del atraso, texto) de una alternativa: el mismo costo total que el chat y la gerencia
        (``textos.costo_opcion``): prima (o «costo extra sin dato») + días de atraso × costo diario."""
        if diario is SesionTerreno._SIN_CALCULAR:
            diario = self.costo_diario()
        prima = None if self.prima_desconocida(alternativa) else alternativa.cost_clp
        return costo_opcion(prima, max(0, alternativa.makespan_h - propuesta.baseline_makespan_h), diario)

    def prima_desconocida(self, alternativa) -> bool:
        """El motor la marcó sin cotizar (``cost_known``), o es una hipótesis en $0 sin costo horario de las
        cuadrillas (mismo criterio que la respuesta de las hipótesis: «costo sin dato»)."""
        if (getattr(alternativa, "economics", None) or {}).get("cost_known", True) is False:
            return True
        return (bool(getattr(alternativa, "hypothesis_id", None)) and not alternativa.cost_clp
                and not self._hay_tarifas())

    def _aplicables(self, propuesta: Proposal) -> set[str]:
        return hipotesis_aplicables(propuesta, self.motor.ws.project, self.motor.cfg)

    def _tiempo_hipotesis(self) -> float:
        """Plazo de la corrida de un botón: el normal más lo que necesitan las variantes y las hipótesis.

        Con el plazo normal, A1 (acotado por cp_time_s) se lleva casi todo y el investigador se detiene
        sin evaluar nada («tiempo de cálculo agotado»). Cada hipótesis resuelve dos veces con
        hypothesis_cp_time_s (con y sin el imprevisto) y antes corren las variantes de estabilidad.
        """
        cfg = self.motor.cfg
        extra = (len(cfg.epsilon_steps_h) + 2 * cfg.max_hypotheses) * cfg.hypothesis_cp_time_s
        return self.time_budget_s + extra + MARGEN_HIPOTESIS_S

    def _con_calculo(self, resumen_base: str, calculo: dict, base: dict, *, resultado: Optional[Resultado] = None,
                     modo: str = "interactivo", mejora_de: Optional[str] = None) -> RespuestaChat:
        """``resultado``: el reporte normalizado que originó la propuesta (análisis ampliado: conserva el
        evento de grúa o clima); ``modo``/``mejora_de``: interactivo o análisis ampliado de otra propuesta."""
        estado = calculo["estado"]
        if estado == "requiere_confirmacion":
            preguntas = [f"{p['lote_id']}: {p['motivo']}." for p in calculo["pendientes"]]
            resumen = f"{resumen_base} Antes de proponer falta confirmar otros datos."
            return RespuestaChat(estado="requiere_confirmacion", resumen=resumen, preguntas=preguntas,
                                 texto="\n".join([resumen, *preguntas]), **base)
        if estado in ("sin_cambios", ApprovalStatus.NO_ACTION_NEEDED.value):
            resumen = f"{resumen_base} El programa vigente se mantiene: no hay partidas afectadas."
            return RespuestaChat(estado="sin_cambios", resumen=resumen, texto=resumen, **base)
        propuesta: Proposal = calculo["propuesta"]
        base = dict(base, propuesta_id=propuesta.id)
        if propuesta.status != ApprovalStatus.PROPOSED:
            detalle = next((l for l in propuesta.summary.splitlines()
                            if l.strip() and not l.startswith("Contingencias")), "")
            resumen = f"{resumen_base} No hay una propuesta aprobable ({propuesta.status.value}). {detalle}".strip()
            return RespuestaChat(estado="sin_propuesta", resumen=resumen, texto=resumen, **base)
        # Veto por material: la regla única de Integracion (la misma que aplica el motor al aprobar).
        # Además, la ficha descarta lo que no es ejecutable por otras causas (p.ej. falta cotización)
        # y no se ofrece lo que no cumple las condiciones del jefe de obra.
        alternativas, motivos, veto, vetos = self._clasificar(propuesta)
        nombres = {a.id: a.label for a in propuesta.alternatives}
        no_ofrecer = [aid for aid, m in motivos.items()
                      if aid in vetos or m.startswith(("no es ejecutable", "no cumple tus condiciones"))]
        descartadas = [f"{nombres[aid]}: {motivos[aid]}" for aid in no_ofrecer if aid in nombres]
        detalle = [Veto(alternativa_id=aid, nombre=nombres[aid], partida=f["partida"], lote=f["lote"],
                        inicio=str(f["inicio"]), disponible=None if f["disponible"] is None else str(f["disponible"]),
                        faltan_h=f["faltan_h"], bodega_kg=f.get("bodega_kg"),
                        pendiente_despacho_kg=f.get("pendiente_despacho_kg"), motivo=f["motivo"])
                   for aid, filas in vetos.items() if aid in nombres for f in filas]
        condiciones = self.condiciones.get(propuesta.id)
        nota = nota_calculo(propuesta)
        diag = diagnostico(propuesta, self.motor.ws.project, condiciones,
                           [o.alternativa_id for o in alternativas], motivos, nota_calculo=nota,
                           aplicables=self._aplicables(propuesta))
        base = dict(base, vetos=detalle, criterio_veto=veto["criterio"], diagnostico=diag)
        base["condiciones"] = describir(condiciones)
        impacto = _dias(max(0, propuesta.passive_makespan_h - propuesta.baseline_makespan_h))
        resumen = (f"{resumen_base} Sin reorganizar, el término se atrasa {_texto_dias(impacto)}."
                   if impacto else f"{resumen_base} El término no se atrasa.")
        no_ofrecidas = [f"No se ofrece {d}." for d in descartadas]
        if vetos and veto["criterio"].startswith("prudente"):
            no_ofrecidas.append(veto["detalle"])
        if not alternativas:
            solo_veto = all(aid in vetos for aid in no_ofrecer) and bool(vetos)
            resumen += (" Ninguna alternativa respeta la llegada del material." if solo_veto
                        else " Ninguna alternativa cumple las condiciones.")
            return RespuestaChat(estado="sin_propuesta", resumen=resumen, descartadas=descartadas,
                                 texto="\n".join([resumen, *no_ofrecidas]), **base)
        resto = list(no_ofrecidas)
        # Una sola línea de diagnóstico: la nota de cálculo y, si queda atraso, dónde ver el detalle
        # (motivo, cadena crítica, alternativa no ofrecida), que va en el panel «Ver análisis del agente».
        if diag is not None:
            resto.append(diag.linea)
        elif nota and not _recupera_todo(propuesta, alternativas):
            # Si la reprogramación recupera todo el atraso, la nota técnica del cálculo queda solo en
            # ``nota_calculo`` y en el panel: en el chat no aporta. Sin mejora, se sigue explicando.
            resto.append(nota)
        politica = politica_adaptativa(propuesta)
        sugerir = politica["sugerir"] and modo == "interactivo"
        if mejora_de:
            resto.append(f"Análisis ampliado de la propuesta {mejora_de}: no la reemplaza; aprueba la que prefieras.")
        cierre = "Toca una opción para aprobarla."
        # Las líneas de las opciones se compactan solo si el texto, ya con los nombres del chat, no cabe.
        for nivel in range(3):
            lineas = [resumen, *_lineas_opciones(alternativas, nivel), *resto]
            if _largo_chat([*lineas, cierre]) < MAX_TEXTO_CHAT:
                break
        sugerencia = "Puedes pedir un análisis ampliado (más tiempo de cálculo); no reemplaza esta propuesta."
        # la sugerencia va en el texto solo si cabe; siempre va en analisis_ampliado_sugerido y motivos_ampliado
        if sugerir and len("\n".join([*lineas, sugerencia, cierre])) < MAX_TEXTO_CHAT:
            lineas.append(sugerencia)
        lineas.append(cierre)
        if resultado is not None:
            self._resultados[propuesta.id] = resultado
        return RespuestaChat(estado="propuesta", resumen=resumen,
                             alternativas=alternativas, descartadas=descartadas, nota_calculo=nota,
                             modo_calculo=modo, analisis_ampliado_sugerido=sugerir,
                             motivos_ampliado=politica["motivos"], mejora_de=mejora_de,
                             texto="\n".join(lineas), **base)

    # ------------------------------------------------------------------ ajustar e hipótesis
    def _vigente(self, propuesta_id: str) -> Proposal:
        propuesta = self.motor.proposals.get(propuesta_id)
        if propuesta is None:
            raise Conflicto(f"Propuesta desconocida: {propuesta_id}")
        if propuesta.status != ApprovalStatus.PROPOSED:
            raise Conflicto(f"La propuesta ya no está vigente ({propuesta.status.value}). "
                            "Envía de nuevo el reporte para recalcular.")
        return propuesta

    def _una_vez(self, mensaje_id: str, clave: tuple, calcular) -> RespuestaChat:
        """Mismo trato que ``recibir``: cada mensaje_id se procesa una vez; un reintento repite la respuesta."""
        with self.lock:
            if mensaje_id in self.mensajes:
                raise Conflicto(f"El id {mensaje_id} ya se usó con otro mensaje")
            previo = self.ajustes.get(mensaje_id)
            if previo is not None:
                if previo[0] != clave:
                    raise Conflicto(f"El id {mensaje_id} ya se usó con otro mensaje")
                return previo[1].model_copy(update={"repetido": True})
            respuesta = calcular()
            self.ajustes[mensaje_id] = (clave, respuesta)
            return respuesta

    def ajustar(self, solicitud: SolicitudAjuste) -> RespuestaChat:
        self._autorizar(solicitud.remitente)
        clave = ("ajuste", solicitud.remitente, solicitud.propuesta_id, solicitud.texto)
        return self._una_vez(solicitud.mensaje_id, clave, lambda: self._ajustar(solicitud))

    def _ajustar(self, solicitud: SolicitudAjuste) -> RespuestaChat:
        propuesta = self._vigente(solicitud.propuesta_id)
        if advertencia(solicitud.texto) and not re.fullmatch(r"[\d$., ]+", solicitud.texto):
            resumen = "No cambié la propuesta. Indica una condición concreta para recalcular."
            return RespuestaChat(estado="falta_dato", mensaje_id=solicitud.mensaje_id,
                                 propuesta_id=propuesta.id, resumen=resumen, preguntas=["Indica una restricción, " + EJEMPLO + "."],
                                 condiciones=describir(self.condiciones.get(propuesta.id)),
                                 texto=resumen + "\nIndica una restricción, " + EJEMPLO + ".")
        ajuste = interpretar(solicitud.texto)
        no_entendi = (" No entendí: " + "; ".join(f"«{t}»" for t in ajuste.no_entendido) + "."
                      if ajuste.no_entendido else "")
        if not ajuste.aplicable:
            pregunta = ajuste.pregunta or f"Dime la condición, {EJEMPLO}."
            resumen = f"No cambié la propuesta.{no_entendi}"
            return RespuestaChat(estado="falta_dato", mensaje_id=solicitud.mensaje_id, propuesta_id=propuesta.id,
                                 resumen=resumen, preguntas=[pregunta], no_entendido=ajuste.no_entendido,
                                 condiciones=describir(self.condiciones.get(propuesta.id)),
                                 texto="\n".join([resumen, pregunta]))
        condiciones = combinar(self.condiciones.get(propuesta.id), ajuste.restricciones)
        aplicadas = frase(describir(condiciones))
        return self._recalcular(
            propuesta, condiciones, condiciones, solicitud.mensaje_id,
            encabezado=f"Recalculé con {aplicadas}.{no_entendi}", no_entendido=ajuste.no_entendido)

    def hipotesis(self, solicitud: SolicitudHipotesis) -> RespuestaChat:
        self._autorizar(solicitud.remitente)
        clave = ("hipotesis", solicitud.remitente, solicitud.propuesta_id, solicitud.tipo)
        return self._una_vez(solicitud.mensaje_id, clave, lambda: self._hipotesis(solicitud))

    def _hipotesis(self, solicitud: SolicitudHipotesis) -> RespuestaChat:
        propuesta = self._vigente(solicitud.propuesta_id)
        nombre = NOMBRES_HIPOTESIS[solicitud.tipo]
        condiciones = self.condiciones.get(propuesta.id)
        base = dict(mensaje_id=solicitud.mensaje_id, propuesta_id=propuesta.id, condiciones=describir(condiciones))
        if condiciones is not None and solicitud.tipo in condiciones.forbid_kinds:
            resumen = f"No evalué {nombre}: lo descartaste en tus condiciones ({frase(describir(condiciones))})."
            return RespuestaChat(estado="sin_cambios", resumen=resumen, texto=resumen, **base)
        aplicables = self._aplicables(propuesta)
        if solicitud.tipo not in aplicables:
            resumen = (f"No evalué {nombre}: {NO_APLICA.lower()}. El agente no la derivó de la cadena "
                       f"crítica de esta propuesta.")
            return RespuestaChat(estado="sin_cambios", resumen=resumen, texto=resumen, **base)
        # Solo para este cálculo: los demás tipos quedan fuera y hay tiempo para evaluar este. Las
        # condiciones del jefe se mantienen. El encabezado se completa con lo que dice la traza.
        otros = [k for k in HYPOTHESIS_KINDS if k != solicitud.tipo]
        corrida = combinar(condiciones, FeedbackConstraints(forbid_kinds=otros, source_text=f"evaluar {nombre}"))
        marca = f"«{nombre}»"
        respuesta = self._recalcular(propuesta, corrida, condiciones, solicitud.mensaje_id, encabezado=marca,
                                     time_budget_s=self._tiempo_hipotesis())
        nueva = self.motor.proposals.get(respuesta.propuesta_id) if respuesta.propuesta_id else None
        despues = (self._lo_que_dice_la_traza(nueva, solicitud.tipo) if nueva is not None and nueva.id != propuesta.id
                   else f"No pude evaluar {nombre}.")
        return respuesta.model_copy(update={"resumen": respuesta.resumen.replace(marca, despues, 1),
                                            "texto": respuesta.texto.replace(marca, despues, 1)})

    def _variante(self, hipotesis_id: str) -> str:
        """Nombre legible de una variante: H-crew-hor → «Cuadrilla hormigonado»; las demás, su id."""
        if hipotesis_id.startswith("H-crew-"):
            rid = hipotesis_id[len("H-crew-"):]
            recurso = next((r for r in self.motor.ws.project.resources if r.id == rid), None)
            if recurso is not None and recurso.name:
                return recurso.name
        return hipotesis_id

    def _hay_tarifas(self) -> bool:
        """¿El proyecto trae costo horario de alguna cuadrilla? Sin él, un costo de horas extra 0 no es dato."""
        return any(r.type.value == "CREW" and r.cost_per_hour_clp for r in self.motor.ws.project.resources)

    def _lo_que_dice_la_traza(self, propuesta: Proposal, tipo: str) -> str:
        """Lo que pasó con la hipótesis en la corrida del botón, según la traza. «Evalué» solo si se evaluó."""
        nombre = NOMBRES_HIPOTESIS[tipo]
        evaluadas = [h for h in hipotesis_evaluadas(propuesta) if h.tipo == tipo]
        if evaluadas:
            legibles = [self._variante(h.id) for h in evaluadas]
            # Las variantes van entre paréntesis solo si tienen nombre (cuadrillas): «H-shift» no dice nada.
            variantes = (f" ({', '.join(legibles)})" if any(v != h.id for v, h in zip(legibles, evaluadas)) else "")
            mejores = [h for h in evaluadas if (h.mejora_dias or 0) > 0]
            if not mejores:
                ninguna = "ninguna acorta" if len(evaluadas) > 1 else "no acorta"
                return f"Evalué {nombre}{variantes}: {ninguna} el término respecto de la reprogramación."
            h = max(mejores, key=lambda x: x.mejora_dias)
            alt = next((a for a in propuesta.alternatives if a.id == h.alternativa), None)
            con = f" con {self._variante(h.id)}" if len(evaluadas) > 1 else ""
            if alt is None:
                return (f"Evalué {nombre}{variantes}:{con} el término mejora {_texto_dias(h.mejora_dias)} "
                        "respecto de la reprogramación.")
            # Lo que recupera del imprevisto, no cuánto antes termina: el motor aplica el turno extendido
            # a toda la obra restante y puede terminar semanas antes del programa vigente. Ese detalle va
            # en el panel (analisis.nota_alternativa).
            impacto_h = propuesta.passive_makespan_h - propuesta.baseline_makespan_h
            recupera_h = min(impacto_h, propuesta.passive_makespan_h - alt.makespan_h)
            if recupera_h >= impacto_h:
                queda = f"recuperaría los {_texto_dias(_dias(impacto_h))} de atraso"
            else:
                queda = (f"recuperaría {_texto_dias(_dias(recupera_h))} de los {_texto_dias(_dias(impacto_h))} "
                         f"de atraso")
            if alt.makespan_h < propuesta.baseline_makespan_h:
                queda += " (detalle en «Ver análisis del agente»)"
            if alt.cost_clp > 0:
                costo = f", con un costo adicional de {_clp(alt.cost_clp)}"
            elif not self._hay_tarifas():
                costo = "; costo sin dato: el caso no trae el costo horario de las cuadrillas"
            else:
                costo = ", sin costo adicional"
            faltan = [e.replace("_", " ") for e in (alt.missing_evidence or h.falta)] if not alt.approvable else []
            vetada = alt.id in self._vetos(propuesta)
            if vetada:  # el detalle (partida, lote, fechas) va en la línea «No se ofrece …» del chat
                aprobar = (" No se ofrece como opción: usaría material antes de su llegada (detalle abajo)"
                           + (f" y falta confirmar {', '.join(faltan)}" if faltan else "") + ".")
            elif faltan:
                aprobar = f" No se ofrece como opción hasta confirmar: {', '.join(faltan)}."
            else:
                aprobar = ""
            return f"Evalué {nombre}{variantes}:{con} {queda}{costo}.{aprobar}"
        decisiones = {t.get("action"): t.get("detail") or {} for t in propuesta.trace if t.get("type") == "decision"}
        razon = decisiones.get("detencion", {}).get("reason")
        if razon == "tiempo de calculo agotado":
            return f"No evalué {nombre}: se acabó el tiempo de cálculo antes de evaluarla."
        if razon == "recuperacion suficiente":
            return f"No evalué {nombre}: la reprogramación ya recupera el atraso."
        if "omitido" in decisiones:
            return f"No evalué {nombre}: el investigador no se activó ({motivo_traza(propuesta)})."
        return f"No evalué {nombre}: {NO_APLICA.lower()}."

    def _recalcular(self, propuesta: Proposal, corrida: FeedbackConstraints,
                    condiciones: Optional[FeedbackConstraints], mensaje_id: str, *, encabezado: str,
                    no_entendido: Optional[list[str]] = None, time_budget_s: Optional[float] = None) -> RespuestaChat:
        """Recalcula con ``corrida``; la propuesta resultante hereda ``condiciones`` (las del jefe de obra).

        Evento directo: ``motor.replan``. Material: ``Integracion.proponer(constraints=...)`` (PR #21),
        con las evidencias de la sesión, sin registrar otra novedad. En los dos casos la propuesta nueva
        reemplaza a la anterior y pasa por el mismo veto, la misma clasificación y la misma aprobación.
        """
        base = dict(mensaje_id=mensaje_id, no_entendido=no_entendido or [])
        material = propuesta.id in self.integracion.revisiones_propuestas
        plazo = self.time_budget_s if time_budget_s is None else time_budget_s
        try:
            if not material:
                nueva = self.motor.replan(cut_h=corte_h(propuesta), constraints=corrida, time_budget_s=plazo)
                calculo = dict(estado=nueva.status.value, propuesta=nueva, comparacion=None)
            else:
                calculo = self.integracion.proponer(dict(self.evidencias), time_budget_s=plazo, constraints=corrida)
        except Exception as error:
            log.exception("No se pudo recalcular %s", propuesta.id)
            resumen = f"No se pudo recalcular: {error}. La propuesta anterior sigue vigente."
            return RespuestaChat(estado="sin_propuesta", resumen=resumen, texto=resumen, propuesta_id=propuesta.id,
                                 **base)
        nueva = calculo.get("propuesta")
        if nueva is not None and condiciones is not None:
            self.condiciones[nueva.id] = condiciones
        reemplaza = propuesta.id if nueva is not None and nueva.id != propuesta.id else None
        # la recalculada hereda el reporte de origen: también admite análisis ampliado
        respuesta = self._con_calculo(encabezado, calculo, base, resultado=self._resultados.get(propuesta.id))
        return respuesta.model_copy(update={"reemplaza": reemplaza, "recalculado": True})

    # ------------------------------------------------------------------ análisis
    def analisis(self, propuesta_id: str, remitente: str, costo_diario_clp: Optional[int] = None) -> Analisis:
        self._autorizar(remitente)
        propuesta = self.motor.proposals.get(propuesta_id)
        if propuesta is None:
            raise Conflicto(f"Propuesta desconocida: {propuesta_id}")
        alternativas, motivos, _, _ = self._clasificar(propuesta)
        return construir(propuesta, self.integracion, ofrecidas=[o.alternativa_id for o in alternativas],
                         motivos=motivos, condiciones=self.condiciones.get(propuesta.id),
                         aplicables=self._aplicables(propuesta), costo_diario_clp=costo_diario_clp,
                         ahorro=self.integracion.estimacion_vigente(propuesta.id, propuesta.recommended_id))

    # ------------------------------------------------------------------ análisis ampliado
    def analisis_ampliado(self, solicitud: SolicitudAmpliado) -> RespuestaChat:
        """Modo exhaustivo a pedido: más tiempo de búsqueda general, hipótesis y Pareto.

        Devuelve una propuesta NUEVA (id, versión base y huella propias) con ``mejora_de``. La
        interactiva sigue PROPOSED y aprobable; aprobar cualquiera deja vencida a la otra por versión.
        Nada se sustituye en segundo plano.
        """
        from .config import ConfigCalculo
        self._autorizar(solicitud.remitente)
        with self.lock:
            original = self.motor.proposals.get(solicitud.propuesta_id)
            r = self._resultados.get(solicitud.propuesta_id)
            if original is None or r is None:
                raise Conflicto(f"Propuesta desconocida en este chat: {solicitud.propuesta_id}")
            if original.status != ApprovalStatus.PROPOSED:
                raise Conflicto(f"La propuesta {original.id} está {original.status.value}: envía de nuevo el reporte")
            tb, cfg = ConfigCalculo.desde_entorno().exhaustivo()
            base = dict(mensaje_id=f"ampliado-{original.id}", lote_id=r.lote_id, novedad_registrada=False)
            motor_cfg = self.motor.cfg.model_copy(update=cfg)
            # las restricciones del jefe de obra con que se calculó la original siguen vigentes
            fc = self.motor.proposal_constraints.get(original.id)
            if r.evento is not None:  # grúa o clima: se recalcula el mismo evento en el motor
                propuesta = self.motor.submit_events([r.evento], cut_h=r.evento.effective_h, time_budget_s=tb,
                                                     constraints=fc, cfg=motor_cfg, supersede_previous=False,
                                                     recompute=True)
                calculo = dict(estado=propuesta.status.value, propuesta=propuesta, comparacion=None)
            else:
                calculo = self.integracion.proponer(dict(self.evidencias), time_budget_s=tb, cfg=motor_cfg,
                                                    reemplazar=False, constraints=fc)
            nueva = calculo.get("propuesta")
            if nueva is not None and original.id in self.condiciones:
                self.condiciones[nueva.id] = self.condiciones[original.id]  # mismo filtro de opciones (#27)
            return self._con_calculo(r.resumen, calculo, base, resultado=r, modo="exhaustivo", mejora_de=original.id)

    # ------------------------------------------------------------------ aprobación
    def aprobar(self, solicitud: SolicitudAprobacion) -> RespuestaAprobacion:
        self._autorizar(solicitud.remitente)
        with self.lock:
            previa = self.aprobaciones.get(solicitud.propuesta_id)
            if previa is not None:
                if previa.alternativa_id != solicitud.alternativa_id:
                    raise Conflicto(f"La propuesta ya se aprobó con la alternativa {previa.alternativa_id}")
                return previa.model_copy(update={"repetido": True})
            propuesta = self.motor.proposals.get(solicitud.propuesta_id)
            if propuesta is None:
                raise Conflicto(f"Propuesta desconocida: {solicitud.propuesta_id}")
            alternativa = next((a for a in propuesta.alternatives if a.id == solicitud.alternativa_id), None)
            if alternativa is None:
                raise Conflicto(f"Alternativa desconocida: {solicitud.alternativa_id}")
            if not alternativa.approvable:
                motivo = ("requiere confirmar: " + ", ".join(alternativa.missing_evidence)
                          if alternativa.missing_evidence else "; ".join(alternativa.risks) or "no es aprobable")
                raise Conflicto(f"No se puede aprobar {alternativa.label}: {motivo}.")
            razones = fuera_de_condiciones(alternativa, self.condiciones.get(propuesta.id))
            if razones:
                raise Conflicto(f"No se puede aprobar {alternativa.label}: no cumple tus condiciones "
                                f"({'; '.join(razones)}).")
            responsable = self.config.remitentes[solicitud.remitente]
            try:
                if solicitud.propuesta_id in self.integracion.revisiones_propuestas:
                    self.integracion.aprobar(solicitud.propuesta_id, solicitud.alternativa_id, responsable)
                else:
                    # Evento directo al motor (grúa, clima). Primero el estado y el veto con la regla
                    # única, para responder con la razón verificable; después el motor revalida todo
                    # (huella, versión, estado externo y el mismo veto en su guardián) con los
                    # candados tomados antes de aplicar. Sin ese guardián no se aprueba.
                    if propuesta.status != ApprovalStatus.PROPOSED:
                        raise ValueError(f"propuesta en estado {propuesta.status.value}")
                    veto = self._vetos(propuesta).get(alternativa.id)
                    if veto:
                        raise ValueError(mensaje_veto(veto))
                    if not self.integracion.guardia_activa:
                        raise ValueError("el motor no tiene registrado el veto de abastecimiento")
                    self.motor.approve(solicitud.propuesta_id, solicitud.alternativa_id, responsable)
                    with self.svc.lock:
                        self.integracion.conciliar()
            except (ValueError, KeyError, StaleProposalError) as error:
                raise Conflicto(f"No se pudo aprobar: {error}. Envía de nuevo el reporte para recalcular.") from error
            version = self.motor.ws.project.version
            respuesta = RespuestaAprobacion(
                propuesta_id=solicitud.propuesta_id, alternativa_id=solicitud.alternativa_id, version=version,
                texto=f"Aprobado por {responsable}: {alternativa.label}. Programa vigente: versión {version}.")
            self.aprobaciones[solicitud.propuesta_id] = respuesta
            return respuesta
