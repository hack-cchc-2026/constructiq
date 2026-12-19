"""Sesión del canal de terreno: mensaje -> normalizador -> Integracion -> respuesta para el chat.

- Solo remitentes autorizados (``ConfigTerreno``) reportan y aprueban.
- Cada ``mensaje_id`` se procesa una sola vez: un reintento devuelve la misma respuesta.
- Los mensajes se procesan de a uno (candado), así un reintento concurrente no duplica la novedad.
- Las novedades de material se registran en abastecimiento y la propuesta la calcula
  ``Integracion.proponer``, con el mensaje como evidencia del lote.
- Aprobar: si la propuesta salió de ``Integracion.proponer`` se usa ``Integracion.aprobar``, que
  aplica el veto de abastecimiento. Si salió de un evento directo al motor (grúa, clima: aún por
  hacer), se revisa el mismo veto, se aprueba con ``motor.approve`` y luego
  ``Integracion.conciliar()`` (ver README).
- Las alternativas vetadas (material antes de su llegada) no se ofrecen: van en ``descartadas``.
"""
from __future__ import annotations

import logging
from threading import Lock
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from backend.abastecimiento.comparacion import material_fuera_de_plazo
from backend.abastecimiento.integracion import Integracion
from constructiq.domain.exceptions import StaleProposalError
from constructiq.domain.models import ApprovalStatus, Proposal

from .config import ConfigTerreno
from .normalizador import EstadoNormalizacion, Resultado, procesar
from .reporte import Categoria, Extractor, MensajeTerreno, extraer

log = logging.getLogger(__name__)
MAX_OPCIONES = 3
# Rótulo con que se suma la respuesta del jefe de obra al mensaje que quedó con una pregunta.
ROTULOS = {"piso": "Piso:", "material": "Material:", "fecha": "Nueva entrega:"}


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
    texto: str = Field(description="Texto listo para mostrar en el chat")
    interpretado: Optional[str] = Field(
        None, description="Si el mensaje respondía una pregunta: el texto combinado que se analizó")
    repetido: bool = False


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
    """Hasta 3 alternativas aprobables, distintas y sin veto de abastecimiento: la recomendada primero."""
    vetos = vetos or {}

    def orden(a):
        return (a.id != propuesta.recommended_id, a.dominated, a.makespan_h, a.cost_clp, a.n_changes or 0)

    vistas, salida = set(), []
    for a in sorted((a for a in propuesta.alternatives if a.approvable and a.id not in vetos), key=orden):
        firma = (a.makespan_h, a.cost_clp, a.n_changes)
        if firma in vistas:
            continue
        vistas.add(firma)
        salida.append(Opcion(opcion=len(salida) + 1, alternativa_id=a.id, nombre=a.label,
                             dias_atraso=_dias(max(0, a.makespan_h - propuesta.baseline_makespan_h)),
                             costo_clp=a.cost_clp, cambios=a.n_changes,
                             recomendada=a.id == propuesta.recommended_id))
        if len(salida) == MAX_OPCIONES:
            break
    return salida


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

        Un mensaje que por sí solo es un reporte (categoría y material reconocidos) es un reporte nuevo.
        """
        pendiente = self.pendientes.pop(mensaje.remitente, None)
        if pendiente is None:
            return None
        solo = extraer(mensaje, self.svc.hoy, self.extractor)
        if solo.categoria != Categoria.DESCONOCIDA and solo.material is not None:
            return None
        texto, falta = pendiente
        rotulo = ROTULOS.get(falta)
        return f"{texto.rstrip(' .')}. {rotulo + ' ' if rotulo else ''}{mensaje.texto.strip()}"

    def _procesar(self, mensaje: MensajeTerreno) -> RespuestaChat:
        with self.svc.lock:
            combinado = self._combinar(mensaje)
            analizado = mensaje.model_copy(update={"texto": combinado}) if combinado else mensaje
            _, resultado = procesar(analizado, self.svc, self.extractor)
            if resultado.estado == EstadoNormalizacion.falta_dato:
                self.pendientes[mensaje.remitente] = (analizado.texto, resultado.falta)
            if resultado.estado != EstadoNormalizacion.listo:
                return self._sin_novedad(mensaje, resultado).model_copy(update={"interpretado": combinado})
            self.svc.registrar(resultado.novedad)
            self.evidencias.setdefault(resultado.lote_id, [])
            self.evidencias[resultado.lote_id] += [e for e in resultado.evidencia
                                                   if e not in self.evidencias[resultado.lote_id]]
        base = dict(mensaje_id=mensaje.mensaje_id, lote_id=resultado.lote_id, novedad_registrada=True,
                    interpretado=combinado)
        try:
            calculo = self.integracion.proponer(dict(self.evidencias), time_budget_s=self.time_budget_s)
        except Exception as error:  # la novedad ya quedó registrada: se informa y no se reintenta
            log.exception("No se pudo calcular la propuesta de %s", mensaje.mensaje_id)
            resumen = f"{resultado.resumen} Quedó registrado, pero no se pudo calcular una propuesta: {error}"
            return RespuestaChat(estado="sin_propuesta", resumen=resumen, texto=resumen, **base)
        return self._con_calculo(resultado, calculo, base)

    def _vetos(self, propuesta: Proposal) -> dict[str, list[dict]]:
        """Alternativas que usan material antes de su llegada, según el veto de abastecimiento.

        Integracion.proponer ya restringe cada partida a la disponibilidad de su lote y
        Integracion.aprobar rechaza estas alternativas: aquí solo se evita ofrecerlas en el chat.
        """
        guardada = self.integracion.fichas.get(propuesta.id)
        proyectos = getattr(self.motor, "_proposal_projects", {}).get(propuesta.id, {})
        salida = {}
        with self.svc.lock:
            for a in propuesta.alternatives:
                proyecto = guardada["proyecto"] if guardada else proyectos.get(a.id)
                if proyecto is None:
                    continue
                fuera = material_fuera_de_plazo(self.svc, proyecto, a.schedule,
                                                guardada["asignacion"] if guardada else None)
                if fuera:
                    salida[a.id] = fuera
        return salida

    @staticmethod
    def _sin_novedad(mensaje: MensajeTerreno, r: Resultado) -> RespuestaChat:
        texto = "\n".join([r.resumen, *r.preguntas])
        return RespuestaChat(estado=r.estado.value, mensaje_id=mensaje.mensaje_id, resumen=r.resumen,
                             preguntas=r.preguntas, lote_id=r.lote_id, texto=texto)

    def _con_calculo(self, r: Resultado, calculo: dict, base: dict) -> RespuestaChat:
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
        # Filtro por la ficha de abastecimiento (considera todos los lotes y las reservas por ciclo)
        # y, para explicar en el chat lo que no se ofrece, el detalle del veto por material.
        vetos = self._vetos(propuesta)
        validas = {a["id"] for a in calculo["comparacion"]["alternativas"]
                   if a["ejecucion"] == "ejecutable" and not a["material_fuera_de_plazo"]}
        nombres = {a.id: a.label for a in propuesta.alternatives}
        no_ejecutables = [a.id for a in propuesta.alternatives
                          if a.approvable and a.id not in validas and a.id not in vetos]
        alternativas = opciones(propuesta, {**vetos, **{aid: [] for aid in no_ejecutables}})
        descartadas = [f"{nombres[aid]}: {f[0]['partida']} parte antes de que llegue {f[0]['lote']}"
                       + (f" (y {len(f) - 1} partidas más)" if len(f) > 1 else "")
                       for aid, f in vetos.items() if aid in nombres]
        descartadas += [f"{nombres[aid]}: no es ejecutable según la ficha de abastecimiento"
                        for aid in no_ejecutables]
        impacto = _dias(max(0, propuesta.passive_makespan_h - propuesta.baseline_makespan_h))
        resumen = (f"{r.resumen} Sin reorganizar, el término se atrasa {_texto_dias(impacto)}."
                   if impacto else f"{r.resumen} El término no se atrasa.")
        no_ofrecidas = [f"No se ofrece {d}." for d in descartadas]
        if not alternativas:
            resumen += " Ninguna alternativa respeta la llegada del material."
            return RespuestaChat(estado="sin_propuesta", resumen=resumen, propuesta_id=propuesta.id,
                                 descartadas=descartadas, texto="\n".join([resumen, *no_ofrecidas]), **base)
        lineas = [resumen]
        for o in alternativas:
            cambios = f", {o.cambios} cambios" if o.cambios is not None else ""
            marca = " (recomendada)" if o.recomendada else ""
            lineas.append(f"{o.opcion}) {o.nombre}: {_texto_dias(o.dias_atraso)} de atraso, "
                          f"{_clp(o.costo_clp)}{cambios}{marca}")
        lineas += no_ofrecidas
        lineas.append("Toca una opción para aprobarla.")
        return RespuestaChat(estado="propuesta", resumen=resumen, propuesta_id=propuesta.id,
                             alternativas=alternativas, descartadas=descartadas,
                             texto="\n".join(lineas), **base)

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
                    # Evento directo al motor: ReplanningService.approve no consulta el veto de
                    # abastecimiento, así que se revisa aquí antes de aprobar y luego se concilia.
                    veto = self._vetos(propuesta).get(alternativa.id)
                    if veto:
                        raise ValueError("Veto de abastecimiento: " + ", ".join(
                            f"{f['partida']} parte antes de que llegue {f['lote']}" for f in veto[:3]))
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
