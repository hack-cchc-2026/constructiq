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
  ``Integracion.proponer(constraints=...)`` si abastecimiento lo acepta; si no (pedido 9 del
  contrato), las condiciones se aplican a las alternativas ya calculadas y se dice así. Las
  condiciones quedan en la sesión: lo que no las cumple no se ofrece ni se aprueba.
- Hipótesis a pedido (cuadrilla, proveedor, despacho, turno): mismo recálculo, con los demás tipos
  excluidos. Si no se puede recalcular, se responde con lo que la traza dice de esa hipótesis.
- ``analisis``: el objeto del panel «Ver análisis del agente» (``analisis.construir``).
"""
from __future__ import annotations

import inspect
import logging
import re
from threading import Lock
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from backend.abastecimiento.integracion import Integracion, mensaje_veto
from constructiq.agents.feedback import HYPOTHESIS_KINDS, FeedbackConstraints
from constructiq.domain.exceptions import StaleProposalError
from constructiq.domain.integrity import schedule_hash
from constructiq.domain.models import ApprovalStatus, Proposal

from .ajuste import EJEMPLO, NOMBRES_HIPOTESIS, combinar, describir, frase, fuera_de_condiciones, interpretar
from .analisis import Analisis, Diagnostico, construir, corte_h, diagnostico, hipotesis_evaluadas, motivo_traza

from .config import ConfigTerreno
from .normalizador import EstadoNormalizacion, Resultado, procesar
from .reporte import CATEGORIAS_EVENTO, Categoria, Extractor, MensajeTerreno, extraer, normalizar

log = logging.getLogger(__name__)
MAX_OPCIONES = 3
# Rótulo con que se suma la respuesta del jefe de obra al mensaje que quedó con una pregunta.
ROTULOS = {"piso": "Piso:", "material": "Material:", "fecha": "Nueva entrega:", "inicio": "Desde:",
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
    costo_clp: int = Field(description="Costo incremental")
    cambios: Optional[int] = None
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
    novedad_registrada: bool = False
    propuesta_id: Optional[str] = None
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
        self.aprobaciones: dict[str, RespuestaAprobacion] = {}
        # remitente -> (texto analizado, dato preguntado) del último mensaje que quedó con pregunta
        self.pendientes: dict[str, tuple[str, Optional[str]]] = {}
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
            self.mensajes[mensaje.mensaje_id] = (mensaje, respuesta)
            return respuesta

    def _combinar(self, mensaje: MensajeTerreno) -> Optional[str]:
        """Si el mensaje responde la pregunta anterior, el texto combinado que se debe analizar.

        Un mensaje que por sí solo es un reporte (categoría y material reconocidos, o un imprevisto de
        equipos o clima) es un reporte nuevo.
        """
        pendiente = self.pendientes.pop(mensaje.remitente, None)
        if pendiente is None:
            return None
        solo = extraer(mensaje, self.svc.hoy, self.extractor)
        if solo.categoria != Categoria.DESCONOCIDA and (solo.material is not None
                                                        or solo.categoria in CATEGORIAS_EVENTO):
            return None
        texto, falta = pendiente
        rotulo = ROTULOS.get(falta)
        if falta in ("inicio", "fin") and re.match(r"(hasta|desde|por|durante)\b", normalizar(mensaje.texto)):
            rotulo = None  # «hasta el viernes» ya dice qué responde
        return f"{texto.rstrip(' .')}. {rotulo + ' ' if rotulo else ''}{mensaje.texto.strip()}"

    def _procesar(self, mensaje: MensajeTerreno) -> RespuestaChat:
        with self.svc.lock:
            combinado = self._combinar(mensaje)
            analizado = mensaje.model_copy(update={"texto": combinado}) if combinado else mensaje
            _, resultado = procesar(analizado, self.svc, self.extractor,
                                    self.motor.ws.project, self.motor.ws.approved)
            if resultado.estado == EstadoNormalizacion.falta_dato:
                self.pendientes[mensaje.remitente] = (analizado.texto, resultado.falta)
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
        return self._con_calculo(resultado.resumen, calculo, base)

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
        return self._con_calculo(r.resumen, calculo, base)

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

    def _recalcula(self, propuesta: Proposal) -> bool:
        """¿Se puede recalcular esta propuesta con condiciones? Material: solo si abastecimiento lo acepta."""
        if propuesta.id not in self.integracion.revisiones_propuestas:
            return True
        return "constraints" in inspect.signature(self.integracion.proponer).parameters

    def _con_calculo(self, resumen_base: str, calculo: dict, base: dict) -> RespuestaChat:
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
        diag = diagnostico(propuesta, self.motor.ws.project, self._recalcula(propuesta), condiciones,
                           [o.alternativa_id for o in alternativas], motivos, nota_calculo=nota)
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
        lineas = [resumen]
        iguales = {}
        for o in alternativas:
            iguales.setdefault((o.dias_atraso, o.costo_clp, o.cambios), []).append(o)
        for o in alternativas:
            cambios = f", {o.cambios} cambios" if o.cambios is not None else ""
            if len(iguales[(o.dias_atraso, o.costo_clp, o.cambios)]) > 1 and o.perturbacion_h is not None:
                cambios += f", perturbación {o.perturbacion_h} h (otra secuencia)"
            marca = " (recomendada)" if o.recomendada else ""
            lineas.append(f"{o.opcion}) {o.nombre}: {_texto_dias(o.dias_atraso)} de atraso, "
                          f"{_clp(o.costo_clp)}{cambios}{marca}")
        lineas += no_ofrecidas
        # Una sola línea de diagnóstico: la nota de cálculo y, si queda atraso, dónde ver el detalle
        # (motivo, cadena crítica, alternativa no ofrecida), que va en el panel «Ver análisis del agente».
        if diag is not None:
            lineas.append(diag.linea)
        elif nota:
            lineas.append(nota)
        lineas.append("Toca una opción para aprobarla.")
        return RespuestaChat(estado="propuesta", resumen=resumen, alternativas=alternativas,
                             descartadas=descartadas, nota_calculo=nota, texto="\n".join(lineas), **base)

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
            encabezado=f"Recalculé con {aplicadas}.{no_entendi}",
            sin_recalculo=(f"No pude recalcular: las propuestas de material todavía no aceptan condiciones "
                           f"(pedido a abastecimiento). Apliqué {aplicadas} a las alternativas ya "
                           f"calculadas.{no_entendi}"),
            no_entendido=ajuste.no_entendido)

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
        if not self._recalcula(propuesta):
            resumen = (f"No pude recalcular con {nombre}: las propuestas de material todavía no aceptan una "
                       f"hipótesis elegida (pedido a abastecimiento). "
                       f"{self._lo_que_dice_la_traza(propuesta, solicitud.tipo)}")
            return RespuestaChat(estado="sin_cambios", resumen=resumen, texto=resumen, **base)
        # Solo para este cálculo: los demás tipos quedan fuera. Las condiciones del jefe se mantienen.
        otros = [k for k in HYPOTHESIS_KINDS if k != solicitud.tipo]
        corrida = combinar(condiciones, FeedbackConstraints(forbid_kinds=otros, source_text=f"evaluar {nombre}"))
        respuesta = self._recalcular(propuesta, corrida, condiciones, solicitud.mensaje_id,
                                     encabezado=f"Evalué {nombre}.", sin_recalculo="")
        nueva = self.motor.proposals.get(respuesta.propuesta_id) if respuesta.propuesta_id else None
        if nueva is not None and nueva.id != propuesta.id:
            antes = f"Evalué {nombre}."
            despues = f"{antes} {self._lo_que_dice_la_traza(nueva, solicitud.tipo)}"
            respuesta = respuesta.model_copy(update={"resumen": respuesta.resumen.replace(antes, despues, 1),
                                                     "texto": respuesta.texto.replace(antes, despues, 1)})
        return respuesta

    @staticmethod
    def _lo_que_dice_la_traza(propuesta: Proposal, tipo: str) -> str:
        nombre = NOMBRES_HIPOTESIS[tipo]
        evaluadas = [h for h in hipotesis_evaluadas(propuesta) if h.tipo == tipo]
        if evaluadas:
            h = evaluadas[-1]
            falta = f"; falta {', '.join(h.falta)}" if h.falta else ""
            if (h.mejora_dias or 0) > 0:
                return f"El agente evaluó {nombre} ({h.id}): mejora el plazo {_texto_dias(h.mejora_dias)}{falta}."
            return f"El agente evaluó {nombre} ({h.id}): no mejora el plazo{falta}."
        if any(t.get("action") == "omitido" for t in propuesta.trace if t.get("type") == "decision"):
            return f"El investigador no evaluó hipótesis: {motivo_traza(propuesta)}."
        return (f"El agente no evaluó {nombre}: no está entre las hipótesis que salen de los datos de esta "
                "propuesta (pedido 6 del contrato).")

    def _recalcular(self, propuesta: Proposal, corrida: FeedbackConstraints,
                    condiciones: Optional[FeedbackConstraints], mensaje_id: str, *, encabezado: str,
                    sin_recalculo: str, no_entendido: Optional[list[str]] = None) -> RespuestaChat:
        """Recalcula con ``corrida``; la propuesta resultante hereda ``condiciones`` (las del jefe de obra).

        La propuesta nueva pasa por el mismo veto, la misma clasificación y la misma aprobación.
        """
        base = dict(mensaje_id=mensaje_id, no_entendido=no_entendido or [])
        material = propuesta.id in self.integracion.revisiones_propuestas
        try:
            if not material:
                nueva = self.motor.replan(cut_h=corte_h(propuesta), constraints=corrida,
                                          time_budget_s=self.time_budget_s)
                calculo = dict(estado=nueva.status.value, propuesta=nueva, comparacion=None)
                recalculado = True
            elif self._recalcula(propuesta):
                calculo = self.integracion.proponer(dict(self.evidencias), time_budget_s=self.time_budget_s,
                                                    constraints=corrida)
                recalculado = True
            else:
                calculo = dict(estado=propuesta.status.value, propuesta=propuesta,
                               comparacion=(self.integracion.fichas.get(propuesta.id) or {}).get("ficha"))
                recalculado = False
        except Exception as error:
            log.exception("No se pudo recalcular %s", propuesta.id)
            resumen = f"No se pudo recalcular: {error}. La propuesta anterior sigue vigente."
            return RespuestaChat(estado="sin_propuesta", resumen=resumen, texto=resumen, propuesta_id=propuesta.id,
                                 **base)
        nueva = calculo.get("propuesta")
        if nueva is not None and condiciones is not None:
            self.condiciones[nueva.id] = condiciones
        reemplaza = propuesta.id if nueva is not None and nueva.id != propuesta.id else None
        respuesta = self._con_calculo(encabezado if recalculado else sin_recalculo, calculo, base)
        return respuesta.model_copy(update={"reemplaza": reemplaza, "recalculado": recalculado})

    # ------------------------------------------------------------------ análisis
    def analisis(self, propuesta_id: str, remitente: str, costo_diario_clp: Optional[int] = None) -> Analisis:
        self._autorizar(remitente)
        propuesta = self.motor.proposals.get(propuesta_id)
        if propuesta is None:
            raise Conflicto(f"Propuesta desconocida: {propuesta_id}")
        alternativas, motivos, _, _ = self._clasificar(propuesta)
        return construir(propuesta, self.integracion, ofrecidas=[o.alternativa_id for o in alternativas],
                         motivos=motivos, condiciones=self.condiciones.get(propuesta.id),
                         recalcula=self._recalcula(propuesta), costo_diario_clp=costo_diario_clp)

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
