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
"""
from __future__ import annotations

import logging
import re
from threading import Lock
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from backend.abastecimiento.integracion import Integracion, mensaje_veto
from constructiq.domain.exceptions import StaleProposalError
from constructiq.domain.integrity import schedule_hash
from constructiq.domain.models import ApprovalStatus, Proposal

from .config import ConfigTerreno
from .normalizador import EstadoNormalizacion, Resultado, procesar
from .reporte import CATEGORIAS_EVENTO, Categoria, Extractor, MensajeTerreno, extraer, normalizar

log = logging.getLogger(__name__)
MAX_OPCIONES = 3
# Largo máximo del texto del chat (un mensaje de WhatsApp legible). Las líneas opcionales que no
# caben se omiten del texto; su información sigue en los campos estructurados de RespuestaChat.
MAX_TEXTO_CHAT = 600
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
    estimacion_gg: Optional[dict] = None
    alternativas: list[Opcion] = Field(default_factory=list)
    descartadas: list[str] = Field(default_factory=list,
                                   description="Alternativas no ofrecidas por el veto de abastecimiento")
    vetos: list[Veto] = Field(default_factory=list, description="Detalle verificable de cada partida vetada")
    criterio_veto: Optional[str] = Field(None, description="Criterio del veto (ver Integracion.veto_logistico)")
    texto: str = Field(description="Texto listo para mostrar en el chat")
    interpretado: Optional[str] = Field(
        None, description="Si el mensaje respondía una pregunta: el texto combinado que se analizó")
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
        self.pendientes: dict[str, tuple[str, Optional[str]]] = {}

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
        return self._con_calculo(resultado, calculo, base)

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
        return self._con_calculo(r, calculo, base)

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

    def _con_calculo(self, r: Resultado, calculo: dict, base: dict, modo: str = "interactivo",
                     mejora_de: Optional[str] = None) -> RespuestaChat:
        estado = calculo["estado"]
        if estado == "requiere_confirmacion":
            preguntas = [f"{p['lote_id']}: {p['motivo']}." for p in calculo["pendientes"]]
            resumen = f"{r.resumen} Antes de proponer falta confirmar otros datos."
            return RespuestaChat(estado="requiere_confirmacion", resumen=resumen, preguntas=preguntas,
                                 texto="\n".join([resumen, *preguntas]), **base)
        if estado in ("sin_cambios", ApprovalStatus.NO_ACTION_NEEDED.value):
            resumen = f"{r.resumen} El programa vigente se mantiene: no hay partidas afectadas."
            return RespuestaChat(estado="sin_cambios", resumen=resumen, texto=resumen, **base)
        propuesta: Proposal = calculo["propuesta"]
        if propuesta.status != ApprovalStatus.PROPOSED:
            detalle = next((l for l in propuesta.summary.splitlines()
                            if l.strip() and not l.startswith("Contingencias")), "")
            resumen = f"{r.resumen} No hay una propuesta aprobable ({propuesta.status.value}). {detalle}".strip()
            return RespuestaChat(estado="sin_propuesta", resumen=resumen, propuesta_id=propuesta.id,
                                 texto=resumen, **base)
        # Veto por material: la regla única de Integracion (la misma que aplica el motor al aprobar).
        # Además, la ficha descarta lo que no es ejecutable por otras causas (p.ej. falta cotización).
        veto = self.integracion.veto_logistico(propuesta)
        vetos = veto["alternativas"]
        nombres = {a.id: a.label for a in propuesta.alternatives}
        if calculo["comparacion"] is None:  # evento directo al motor: no hay ficha de abastecimiento
            no_ejecutables = []
        else:
            validas = {a["id"] for a in calculo["comparacion"]["alternativas"] if a["ejecucion"] == "ejecutable"}
            no_ejecutables = [a.id for a in propuesta.alternatives
                              if a.approvable and a.id not in validas and a.id not in vetos]
        alternativas = opciones(propuesta, {**vetos, **{aid: [] for aid in no_ejecutables}})
        descartadas = [f"{nombres[aid]}: {f[0]['motivo']}"
                       + (f" (y {len(f) - 1} partidas más)" if len(f) > 1 else "")
                       for aid, f in vetos.items() if aid in nombres]
        descartadas += [f"{nombres[aid]}: no es ejecutable según la ficha de abastecimiento"
                        for aid in no_ejecutables]
        detalle = [Veto(alternativa_id=aid, nombre=nombres[aid], partida=f["partida"], lote=f["lote"],
                        inicio=str(f["inicio"]), disponible=None if f["disponible"] is None else str(f["disponible"]),
                        faltan_h=f["faltan_h"], bodega_kg=f.get("bodega_kg"),
                        pendiente_despacho_kg=f.get("pendiente_despacho_kg"), motivo=f["motivo"])
                   for aid, filas in vetos.items() if aid in nombres for f in filas]
        base = dict(base, vetos=detalle, criterio_veto=veto["criterio"])
        impacto = _dias(max(0, propuesta.passive_makespan_h - propuesta.baseline_makespan_h))
        resumen = (f"{r.resumen} Sin reorganizar, el término se atrasa {_texto_dias(impacto)}."
                   if impacto else f"{r.resumen} El término no se atrasa.")
        no_ofrecidas = [f"No se ofrece {d}." for d in descartadas]
        if vetos and veto["criterio"].startswith("prudente"):
            no_ofrecidas.append(veto["detalle"])
        if not alternativas:
            resumen += " Ninguna alternativa respeta la llegada del material."
            return RespuestaChat(estado="sin_propuesta", resumen=resumen, propuesta_id=propuesta.id,
                                 descartadas=descartadas, texto="\n".join([resumen, *no_ofrecidas]), **base)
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
        nota = nota_calculo(propuesta)
        if nota:
            lineas.append(nota)
        politica = politica_adaptativa(propuesta)
        sugerir = politica["sugerir"] and modo == "interactivo"
        if mejora_de:
            lineas.append(f"Análisis ampliado de la propuesta {mejora_de}: no la reemplaza; aprueba la que prefieras.")
        cierre = "Toca una opción para aprobarla."
        sugerencia = "Puedes pedir un análisis ampliado (más tiempo de cálculo); no reemplaza esta propuesta."
        # la sugerencia va en el texto solo si cabe; siempre va en analisis_ampliado_sugerido y motivos_ampliado
        if sugerir and len("\n".join([*lineas, sugerencia, cierre])) < MAX_TEXTO_CHAT:
            lineas.append(sugerencia)
        lineas.append(cierre)
        self._resultados[propuesta.id] = r
        return RespuestaChat(estado="propuesta", resumen=resumen, propuesta_id=propuesta.id,
                             alternativas=alternativas, descartadas=descartadas, nota_calculo=nota,
                             modo_calculo=modo, analisis_ampliado_sugerido=sugerir,
                             motivos_ampliado=politica["motivos"], mejora_de=mejora_de,
                             texto="\n".join(lineas), **base)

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
            return self._con_calculo(r, calculo, base, modo="exhaustivo", mejora_de=original.id)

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
