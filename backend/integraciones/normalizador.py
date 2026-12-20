"""Normalizador: de un ReporteTerreno a una novedad de abastecimiento (o un DisruptionEvent).

Devuelve un ``Resultado`` con uno de tres estados:

- ``listo``: la novedad está completa y validada con los modelos de abastecimiento.
- ``falta_dato``: sigue faltando algo después de consultar abastecimiento; ``preguntas``
  trae lo que hay que preguntarle al jefe de obra.
- ``sin_cambios``: el mensaje no cambia nada (abastecimiento ya lo tiene, o no hay atraso).

Reglas:
- No se inventan datos. Primero se consulta el estado de abastecimiento (lote, fecha
  comprometida, novedades ya registradas) y solo después se pregunta.
- La fecha de referencia del reporte debe ser el reloj de abastecimiento (``svc.hoy``): con
  ella se resolvieron "mañana" o "en 2 días". ``procesar`` extrae y normaliza con ese reloj.
- Atraso de despacho: días = nueva fecha de entrega − fecha comprometida del lote en
  abastecimiento. Si el mensaje da los días directamente, se usan esos.
- Si el lote ya tiene un AtrasoDespacho registrado el mismo día, se pregunta si es el mismo
  atraso: abastecimiento suma los días de cada aviso.
- Las materias de material siempre pasan por abastecimiento (el ``Project`` del caso base no
  tiene lotes): la conversión a horas y actividades la hace ``Integracion.preparar``.
- Equipos y clima van directo al motor: ``evento`` trae un ``DisruptionEvent``
  (``RESOURCE_UNAVAILABLE`` para la grúa, ``WEATHER`` para lluvia o viento) con inicio y fin en
  horas del proyecto, validado con ``validate_event``. Si el mensaje no dice desde o hasta cuándo,
  se pregunta. Las horas usan la misma convención que abastecimiento (``comparacion._hora``: las
  00:00 del día, nunca antes del corte).

El normalizador no registra nada: solo lee. Registrar la novedad y pedir la propuesta es
trabajo de la API.
"""
from __future__ import annotations

from datetime import date, timedelta
from enum import Enum
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from backend.abastecimiento import reglas
from backend.abastecimiento.comparacion import _hora
from backend.abastecimiento.modelos import (AtrasoDespacho, CertificadoEmitido, DemoraCertificado,
                                            EnsayoRechazado, EstadoLote, Llegada, Lote, Novedad,
                                            ReposicionConfirmada, TipoMaterial)
from backend.abastecimiento.servicio import ServicioAbastecimiento
from constructiq.domain.models import DataStatus, DisruptionEvent, EventType, Project, Schedule
from constructiq.planning.events import validate_event

from .reporte import (CATEGORIAS_EVENTO, Categoria, Elemento, Extractor, Fenomeno, MensajeTerreno,
                      ReporteTerreno, extraer)

MESES = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
NOMBRE_MATERIAL = {TipoMaterial.acero: "acero", TipoMaterial.hormigon: "hormigón"}
# Recursos del motor que detiene cada fenómeno, si el mensaje no nombra uno. Es un criterio del
# equipo, no un dato del mensaje: con lluvia no se hormigona y con viento la grúa no opera.
# Por validar con los mentores.
EXPUESTOS_CLIMA = {Fenomeno.lluvia: ("hor",), Fenomeno.viento: ("grua",)}
NOMBRE_RECURSO = {"grua": "la grúa", "hor": "el hormigonado"}
NOMBRE_FENOMENO = {Fenomeno.lluvia: "Lluvia", Fenomeno.viento: "Viento"}


class EstadoNormalizacion(str, Enum):
    listo = "listo"
    falta_dato = "falta_dato"
    sin_cambios = "sin_cambios"


class Resultado(BaseModel):
    model_config = ConfigDict(extra="forbid")

    estado: EstadoNormalizacion
    reporte_id: str
    resumen: str
    lote_id: Optional[str] = None
    novedad: Optional[Annotated[Novedad, Field(discriminator="tipo")]] = None
    evento: Optional[DisruptionEvent] = None
    preguntas: list[str] = Field(default_factory=list)
    falta: Optional[Literal["piso", "material", "lote", "fecha", "inicio", "fin"]] = Field(
        None, description="Dato que se preguntó, para combinar la respuesta del jefe de obra")
    opciones: list[str] = Field(default_factory=list,
                                description="Lotes ofrecidos en la pregunta, para aceptar «el de muros» o «sí, ese»")
    evidencia: list[str] = Field(default_factory=list,
                                 description="Fuente de cada dato: el mensaje y lo consultado")


def fecha_corta(f: date) -> str:
    return f"{f.day} {MESES[f.month - 1]}"


def nombre(material: TipoMaterial) -> str:
    return NOMBRE_MATERIAL.get(material, material.value)


def piso_del_lote(lote: Lote) -> int:
    # Misma convención que abastecimiento.integracion.desde_programa: AC-P6, HO-P6.
    return int(lote.id.split("P")[-1])


# Prefijo del lote → elemento que abastece (HO-P6: muros; HL-P6: losa). El acero no distingue elemento.
ELEMENTO_DEL_LOTE = {"HO": Elemento.muros, "HL": Elemento.losa}


def elemento_del_lote(lote: Lote) -> Optional[Elemento]:
    return ELEMENTO_DEL_LOTE.get(lote.id.split("-")[0])


def describir_lote(lote: Lote) -> str:
    """«hormigón de muros del piso 6»: el nombre con que el jefe de obra elige una opción."""
    elemento = elemento_del_lote(lote)
    de = f" de {elemento.value}" if elemento else ""
    return f"{nombre(lote.material)}{de} del piso {piso_del_lote(lote)}"


def _texto_dias(n: int) -> str:
    return f"{n} {'día' if n == 1 else 'días'}"


class Normalizador:
    def __init__(self, svc: ServicioAbastecimiento, proyecto: Optional[Project] = None,
                 programa: Optional[Schedule] = None):
        """``proyecto`` y ``programa``: los vigentes del motor, para los eventos de equipos y clima."""
        self.svc = svc
        self.proyecto = proyecto
        self.programa = programa

    # ------------------------------------------------------------------ entrada
    def normalizar(self, reporte: ReporteTerreno) -> Resultado:
        with self.svc.lock:
            if reporte.fecha_referencia != self.svc.hoy:
                raise ValueError(f"El reporte usa {reporte.fecha_referencia} como referencia y el reloj "
                                 f"de abastecimiento va en {self.svc.hoy}: volver a extraer")
            return self._normalizar(reporte)

    def _normalizar(self, r: ReporteTerreno) -> Resultado:
        base = [f"terreno:{r.reporte_id}"] + ([r.audio_ref] if r.audio_ref else [])
        if r.categoria == Categoria.DESCONOCIDA:
            return self._falta(r, base, "No reconocí un imprevisto de materiales.",
                               "¿Qué pasó y con qué material? Por ejemplo: «no llegó el hormigón "
                               "del piso 6, llega el 19».")
        if r.categoria in CATEGORIAS_EVENTO:
            return self._evento(r, base)
        if r.ambiguedades:
            return self._falta(r, base, "El mensaje tiene datos contradictorios.",
                               *[f"Aclara: {a}." for a in r.ambiguedades])
        if r.material == TipoMaterial.hormigon and r.elemento is not None and not any(
                elemento_del_lote(l) == r.elemento for l in self.svc.lotes.values()):
            return self._falta(r, base, f"Abastecimiento no tiene lote de hormigón para {r.elemento.value}.",
                               f"Hoy solo se controla el hormigón de muros. ¿Es el hormigón de muros "
                               f"del piso {r.piso or '?'}?")
        lote, consulta, pregunta, ofrecidos = self._lote(r)
        if lote is None:
            if r.material is not None and r.piso is not None and len(ofrecidos) > 1:
                falta = "lote"
            else:
                falta = "material" if r.material is None and r.piso is not None else "piso"
            res = self._falta(r, base, "Falta identificar el lote.", pregunta, falta=falta)
            return res.model_copy(update={"opciones": [l.id for l in ofrecidos]})
        evidencia = base + consulta
        return self._por_categoria(r, lote, evidencia)

    # ------------------------------------------------------------------ lote
    def _lote(self, r: ReporteTerreno) -> tuple[Optional[Lote], list[str], Optional[str], list[Lote]]:
        """(lote, consultas que lo respaldan, pregunta si no se pudo identificar, lotes ofrecidos)."""
        svc = self.svc
        lotes = [l for l in svc.lotes.values()
                 if (r.material is None or l.material == r.material)
                 and (r.piso is None or piso_del_lote(l) == r.piso)
                 and (r.elemento is None or elemento_del_lote(l) in (None, r.elemento))]
        if r.material is not None and r.piso is not None:
            if not lotes:
                return None, [], (f"No encontré {nombre(r.material)} "
                                  f"para el piso {r.piso} en abastecimiento. ¿Qué piso es?"), []
            muros = [l for l in lotes if elemento_del_lote(l) == Elemento.muros]
            if len(lotes) > 1 and r.elemento is None and len(muros) == 1:
                # Convención del canal desde el inicio: «el hormigón del piso 6» es el de muros (HO-P6).
                # Queda escrito en la evidencia; para la losa hay que decir «losa».
                return muros[0], [f"abastecimiento:{muros[0].id}",
                                  f"«hormigón» sin elemento: hormigón de muros ({muros[0].id})"], None, []
            if len(lotes) > 1:  # dos lotes posibles y nada en el mensaje que elija: se pregunta
                lotes = sorted(lotes, key=lambda l: l.id, reverse=True)
                lista = " o ".join(f"el {describir_lote(l)} ({l.id})" for l in lotes)
                return None, [], f"¿Cuál entrega es: {lista}?", lotes
            return lotes[0], [f"abastecimiento:{lotes[0].id}"], None, []
        # Falta material o piso: buscar entre los lotes que aún no se liberan.
        pendientes = [l for l in lotes if reglas.estado(l, svc.hoy) != EstadoLote.liberado]
        if r.piso is None:
            # Solo cuenta como evidencia una entrega en tránsito (comprometida en los próximos días).
            cercanas = [l for l in pendientes if l.fecha_llegada is None and
                        (l.fecha_entrega - svc.hoy).days <= reglas.DIAS_EN_TRANSITO]
            if len(cercanas) == 1:
                l = cercanas[0]
                return l, [f"abastecimiento:{l.id} es la única entrega de "
                           f"{nombre(l.material)} en tránsito"], None, []
            opciones = sorted(cercanas or pendientes, key=lambda l: (l.fecha_entrega, l.id))[:3]
            if opciones:
                lista = ", ".join(f"piso {piso_del_lote(l)} ({l.id}, entrega {fecha_corta(l.fecha_entrega)})"
                                  for l in opciones)
                return None, [], f"¿De qué piso es? Las próximas entregas son: {lista}.", opciones
            return None, [], "¿De qué piso es?", []
        if len(pendientes) == 1:
            l = pendientes[0]
            return l, [f"abastecimiento:{l.id} es el único lote pendiente del piso {r.piso}"], None, []
        ofrecidos = pendientes or lotes
        opciones = " o ".join(f"{nombre(l.material)} ({l.id})" for l in ofrecidos)
        return (None, [], f"¿Qué material del piso {r.piso}: {opciones}?" if opciones else "¿Qué material es?",
                ofrecidos)

    # ------------------------------------------------------------------ categorías
    def _por_categoria(self, r: ReporteTerreno, lote: Lote, evidencia: list[str]) -> Resultado:
        svc, c = self.svc, r.categoria
        hoy = svc.hoy
        llegado = lote.fecha_llegada is not None and lote.fecha_llegada <= hoy

        if c in (Categoria.ENTREGA_NO_RECIBIDA, Categoria.ATRASO_DESPACHO, Categoria.NUEVA_FECHA_ENTREGA):
            if llegado:
                return self._falta(r, evidencia, f"Abastecimiento registra {lote.id} recibido.",
                                   f"Abastecimiento tiene {lote.id} recibido el {fecha_corta(lote.fecha_llegada)}. "
                                   f"¿Confirmas que no llegó?", lote=lote)
            return self._atraso(r, lote, evidencia)

        if c == Categoria.LLEGADA:
            if llegado:
                return self._sin_cambios(r, evidencia, f"{lote.id} ya figura recibido el "
                                         f"{fecha_corta(lote.fecha_llegada)}.", lote)
            return self._listo(r, evidencia, Llegada(lote_id=lote.id, fecha=hoy, nota=self._nota(r)),
                               f"{lote.id} recibido hoy {fecha_corta(hoy)}.")

        if c in (Categoria.ENSAYO_RECHAZADO, Categoria.CERTIFICADO_PENDIENTE, Categoria.CERTIFICADO_EMITIDO):
            if not lote.requiere_certificado:
                return self._falta(r, evidencia, f"{lote.id} no lleva certificado en abastecimiento.",
                                   "Abastecimiento solo controla certificados del acero. ¿Es el acero?",
                                   lote=lote)
            if not llegado:
                return self._falta(r, evidencia, f"Abastecimiento no registra la llegada de {lote.id}.",
                                   f"¿Llegó el {nombre(lote.material)} del piso "
                                   f"{piso_del_lote(lote)} ({lote.id})? ¿Qué día?", lote=lote)
            if c == Categoria.ENSAYO_RECHAZADO:
                if lote.rechazado:
                    return self._sin_cambios(r, evidencia, f"{lote.id} ya figura rechazado.", lote)
                return self._listo(r, evidencia, EnsayoRechazado(lote_id=lote.id, fecha=hoy, nota=self._nota(r)),
                                   f"Ensayo rechazado de {lote.id}: no se puede usar y la reposición no "
                                   f"tiene fecha.")
            if c == Categoria.CERTIFICADO_EMITIDO:
                if reglas.estado(lote, hoy) == EstadoLote.liberado:
                    return self._sin_cambios(r, evidencia, f"{lote.id} ya está liberado.", lote)
                return self._listo(r, evidencia, CertificadoEmitido(lote_id=lote.id, fecha=hoy, nota=self._nota(r)),
                                   f"Certificado de {lote.id} emitido hoy: queda liberado.")
            return self._demora_certificado(r, lote, evidencia)

        if c == Categoria.REPOSICION_CONFIRMADA:
            if not lote.rechazado:
                return self._falta(r, evidencia, f"{lote.id} no figura rechazado.",
                                   f"Abastecimiento no tiene un rechazo de {lote.id}. ¿De qué lote es la "
                                   f"reposición?", lote=lote)
            if r.nueva_fecha_entrega is None:
                return self._falta(r, evidencia, "Falta la fecha de la reposición.",
                                   f"¿Para qué día confirmó el proveedor la reposición de {lote.id}?", lote=lote)
            return self._listo(r, evidencia, ReposicionConfirmada(lote_id=lote.id, fecha=hoy,
                               nueva_fecha_entrega=r.nueva_fecha_entrega, nota=self._nota(r)),
                               f"Reposición de {lote.id} para el {fecha_corta(r.nueva_fecha_entrega)}.")
        raise AssertionError(f"Categoría sin tratar: {c}")  # pragma: no cover

    def _atraso(self, r: ReporteTerreno, lote: Lote, evidencia: list[str]) -> Resultado:
        hoy, comprometida = self.svc.hoy, lote.fecha_entrega
        evidencia = evidencia + [f"abastecimiento:{lote.id} entrega comprometida {comprometida.isoformat()}"]
        mismo_dia = [n for n in self.svc.novedades
                     if isinstance(n, AtrasoDespacho) and n.lote_id == lote.id and n.fecha == hoy]

        if r.categoria == Categoria.ENTREGA_NO_RECIBIDA and comprometida > hoy:
            return self._falta(r, evidencia, f"La entrega de {lote.id} todavía no vence.",
                               f"Abastecimiento tiene {lote.id} comprometido para el {fecha_corta(comprometida)}. "
                               f"¿A qué entrega te refieres?", lote=lote)

        dias = None
        if r.nueva_fecha_entrega is not None:
            dias = (r.nueva_fecha_entrega - comprometida).days
            if r.dias_atraso is not None and r.dias_atraso != dias:
                return self._falta(r, evidencia, "La fecha y los días de atraso no coinciden.",
                                   f"Dices {r.dias_atraso} días de atraso, pero llegar el "
                                   f"{fecha_corta(r.nueva_fecha_entrega)} son {dias} días respecto del "
                                   f"{fecha_corta(comprometida)}. ¿Cuál es la fecha correcta?", lote=lote)
            if r.nueva_fecha_entrega < hoy:
                return self._falta(r, evidencia, "La nueva fecha ya pasó.",
                                   f"El {fecha_corta(r.nueva_fecha_entrega)} ya pasó. ¿Cuál es la nueva fecha de "
                                   f"entrega de {lote.id}?", lote=lote, falta="fecha")
            if dias <= 0 and r.categoria in (Categoria.ATRASO_DESPACHO, Categoria.ENTREGA_NO_RECIBIDA):
                # El mensaje dice atraso y la fecha dice lo contrario: se pregunta, nunca «no hay atraso».
                relacion = "igual a" if dias == 0 else "antes de"
                return self._falta(r, evidencia, "La fecha y el atraso no cuadran.",
                                   f"Dices que viene con atraso, pero el {fecha_corta(r.nueva_fecha_entrega)} es "
                                   f"{relacion} la entrega comprometida del {fecha_corta(comprometida)}. "
                                   f"¿Cuál es la nueva fecha?", lote=lote, falta="fecha")
            if dias <= 0:
                motivo = ("la fecha que ya tiene abastecimiento" if dias == 0
                          else f"antes de lo comprometido ({fecha_corta(comprometida)})")
                return self._sin_cambios(r, evidencia, f"{lote.id} llega el {fecha_corta(r.nueva_fecha_entrega)}, "
                                         f"{motivo}: no hay atraso nuevo.", lote)
        elif r.dias_atraso is not None:
            dias = r.dias_atraso
        else:
            return self._falta(r, evidencia, "Falta la nueva fecha de entrega.",
                               f"¿El proveedor confirmó una nueva fecha de entrega para {lote.id}? "
                               f"Estaba comprometido para el {fecha_corta(comprometida)}.", lote=lote,
                               falta="fecha")

        if mismo_dia:
            previo = mismo_dia[-1]
            return self._falta(r, evidencia, f"Abastecimiento ya registró hoy un atraso de {lote.id}.",
                               f"Hoy ya se registró un atraso de {previo.dias} días para {lote.id} (entrega el "
                               f"{fecha_corta(comprometida)}). ¿Es el mismo atraso o uno adicional?", lote=lote)

        nueva = r.nueva_fecha_entrega or comprometida + timedelta(days=dias)
        return self._listo(r, evidencia, AtrasoDespacho(lote_id=lote.id, fecha=hoy, dias=dias, nota=self._nota(r)),
                           f"{lote.id}: entrega del {fecha_corta(comprometida)} pasa al {fecha_corta(nueva)} "
                           f"({dias} {'día' if dias == 1 else 'días'} de atraso).")

    def _demora_certificado(self, r: ReporteTerreno, lote: Lote, evidencia: list[str]) -> Resultado:
        estimada = reglas.fecha_certificado_estimada(lote, self.svc.proveedores[lote.proveedor_id])
        evidencia = evidencia + [f"abastecimiento:{lote.id} certificado estimado {estimada.isoformat()}"]
        if r.nueva_fecha_entrega is not None:
            dias = (r.nueva_fecha_entrega - estimada).days
        elif r.dias_atraso is not None:
            dias = r.dias_atraso
        else:
            return self._falta(r, evidencia, "Falta cuándo sale el certificado.",
                               f"¿Cuándo estima calidad el certificado de {lote.id}? Abastecimiento lo "
                               f"esperaba para el {fecha_corta(estimada)}.", lote=lote)
        if dias <= 0:
            return self._sin_cambios(r, evidencia, f"El certificado de {lote.id} sigue dentro de lo "
                                     f"estimado ({fecha_corta(estimada)}).", lote)
        return self._listo(r, evidencia, DemoraCertificado(lote_id=lote.id, fecha=self.svc.hoy, dias=dias,
                                                           nota=self._nota(r)),
                           f"Certificado de {lote.id} con {dias} días de demora.")

    # ------------------------------------------------------------------ equipos y clima
    def _evento(self, r: ReporteTerreno, base: list[str]) -> Resultado:
        proyecto, hoy = self.proyecto, self.svc.hoy
        if proyecto is None:
            raise ValueError("Para equipos y clima hace falta el proyecto vigente del motor")
        grua = r.categoria == Categoria.EQUIPO_DETENIDO
        que = "está detenida la grúa" if grua else f"se espera {'la lluvia' if r.fenomeno == Fenomeno.lluvia else 'el viento'}"
        if r.inicio is None:
            return self._falta(r, base, "Falta desde cuándo.", f"¿Desde cuándo {que}? Por ejemplo: «desde hoy» "
                               f"o «desde mañana».", falta="inicio")
        fin = r.fin
        if r.duracion_dias is not None:
            por_duracion = r.inicio + timedelta(days=r.duracion_dias)
            if fin is not None and fin != por_duracion:
                return self._falta(r, base, "El término y la duración no coinciden.",
                                   f"Dices hasta el {fecha_corta(fin)} y {_texto_dias(r.duracion_dias)} desde el "
                                   f"{fecha_corta(r.inicio)}. ¿Cuál es el correcto?", falta="fin")
            fin = por_duracion
        if fin is None:
            hasta = "estará detenida la grúa" if grua else que
            return self._falta(r, base, "Falta hasta cuándo.", f"¿Hasta cuándo {hasta}? Por ejemplo: "
                               f"«hasta mañana» o «por 2 días».", falta="fin")
        if fin <= r.inicio:
            return self._falta(r, base, "El término queda antes del inicio.",
                               f"Entendí desde el {fecha_corta(r.inicio)} hasta el {fecha_corta(fin)}. "
                               f"¿Hasta cuándo es?", falta="fin")
        corte = max(proyecto.status_h, _hora(proyecto, hoy))
        inicio_h, fin_h = max(corte, _hora(proyecto, r.inicio)), _hora(proyecto, fin)
        if fin_h <= inicio_h:  # termina antes de que parta la obra o del corte del programa vigente
            return Resultado(estado=EstadoNormalizacion.sin_cambios, reporte_id=r.reporte_id, evidencia=base,
                             resumen=f"La detención termina el {fecha_corta(fin)}, antes del programa vigente "
                                     f"(parte el {fecha_corta((proyecto.start + timedelta(hours=corte)).date())}): "
                                     f"no lo cambia.")

        evidencia = list(base)
        if r.recurso is not None:
            recursos = [r.recurso]
        else:
            recursos = list(EXPUESTOS_CLIMA[r.fenomeno])
            evidencia.append(f"criterio:{r.fenomeno.value} detiene {', '.join(recursos)} (EXPUESTOS_CLIMA)")
        detenidos = " y ".join(NOMBRE_RECURSO.get(x, x) for x in recursos)
        dias = (fin - r.inicio).days
        desde = "hoy" if r.inicio == hoy else f"el {fecha_corta(r.inicio)}"
        if grua:
            tipo, magnitud = EventType.RESOURCE_UNAVAILABLE, {"resource_id": recursos[0]}
            resumen = f"Grúa detenida desde {desde}; vuelve a operar el {fecha_corta(fin)} ({_texto_dias(dias)})."
        else:
            tipo, magnitud = EventType.WEATHER, {"resource_ids": recursos}
            resumen = (f"{NOMBRE_FENOMENO[r.fenomeno]} desde {desde} hasta el {fecha_corta(fin)} "
                       f"({_texto_dias(dias)}): se detiene {detenidos}.")
        evento = DisruptionEvent(
            id=f"EV-{r.reporte_id}", type=tipo, effective_h=corte, received_at=r.recibido_en, source="terreno",
            affected_ids=recursos, magnitude={**magnitud, "start_h": inicio_h, "end_h": fin_h},
            evidence=evidencia, base_version=proyecto.version, description=resumen)
        validacion = validate_event(proyecto, evento, self.programa)
        if validacion.status != DataStatus.READY:
            return self._falta(r, evidencia, f"El motor no acepta el evento ({validacion.status.value}).",
                               *[f"{i}." for i in validacion.issues])
        return Resultado(estado=EstadoNormalizacion.listo, reporte_id=r.reporte_id, resumen=resumen,
                         evento=evento, evidencia=evidencia)

    # ------------------------------------------------------------------ salidas
    @staticmethod
    def _nota(r: ReporteTerreno) -> str:
        literal = " | ".join((*r.turnos_anteriores, r.texto_original))
        return f"terreno {r.reporte_id} ({r.reportado_por}): {literal}"

    @staticmethod
    def _listo(r, evidencia, novedad, resumen) -> Resultado:
        return Resultado(estado=EstadoNormalizacion.listo, reporte_id=r.reporte_id, resumen=resumen,
                         lote_id=novedad.lote_id, novedad=novedad, evidencia=evidencia)

    @staticmethod
    def _sin_cambios(r, evidencia, resumen, lote) -> Resultado:
        return Resultado(estado=EstadoNormalizacion.sin_cambios, reporte_id=r.reporte_id, resumen=resumen,
                         lote_id=lote.id, evidencia=evidencia)

    @staticmethod
    def _falta(r, evidencia, resumen, *preguntas, lote=None, falta=None) -> Resultado:
        return Resultado(estado=EstadoNormalizacion.falta_dato, reporte_id=r.reporte_id, resumen=resumen,
                         lote_id=lote.id if lote else None, preguntas=[p for p in preguntas if p],
                         falta=falta, evidencia=evidencia)


def procesar(mensaje: MensajeTerreno, svc: ServicioAbastecimiento, extractor: Optional[Extractor] = None,
             proyecto: Optional[Project] = None, programa: Optional[Schedule] = None
             ) -> tuple[ReporteTerreno, Resultado]:
    """Extrae con el reloj de abastecimiento y normaliza, en un mismo corte.

    ``proyecto`` y ``programa`` (los vigentes del motor) solo hacen falta para equipos y clima.
    """
    with svc.lock:
        reporte = extraer(mensaje, svc.hoy, extractor)
        return reporte, Normalizador(svc, proyecto, programa).normalizar(reporte)
