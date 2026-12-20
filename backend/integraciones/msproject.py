"""Plan aprobado en XML de MS Project (MSPDI), para abrirlo en la herramienta de la constructora.

    exportar(proyecto, programa, anterior=None, motivo="")  -> bytes del XML
    leer(xml)                                               -> PlanMSP (para verificar la ida y vuelta)
    cambios(proyecto, programa, anterior)                   -> tareas que se movieron
    crear_router_msproject(sesion)                          -> GET /terreno/plan.xml y /terreno/plan/cambios

Qué lleva el archivo:
- Una tarea por actividad, agrupadas por piso en tareas resumen. El id de ConstructIQ va en
  Texto1 ("ID ConstructIQ"), el modo de ejecución en Texto2 y el cambio respecto de la versión
  anterior en Texto3, con el motivo en las notas.
- Inicio, fin y duración del programa aprobado. Las actividades por horas laborales usan el
  calendario del proyecto; las físicas (fraguado, curado) van en días transcurridos.
- Dependencias con su tipo (FS, SS, FF, SF) y desfase. Si el desfase depende del modo de la
  predecesora (curado según la mezcla), se usa el del modo elegido.
- Restricción "No comenzar antes del" en el inicio aprobado: MS Project no conoce las cuadrillas
  ni la grúa con que el motor nivela, y sin la restricción adelantaría tareas al abrir el archivo.
- La línea base 0 es el programa anterior, así el Gantt de seguimiento muestra lo que se movió.

No lleva recursos ni asignaciones. Se escribe con la biblioteca estándar (xml.etree), sin
dependencias nuevas. Falta importar el XML del cliente y parchear solo las tareas cambiadas
(ver README).
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from typing import Callable, Optional

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from .nombres import nombre_alternativa

from constructiq.domain.models import (ActivityStatus, CalendarSpec, LagBasis, PrecedenceType, Project,
                                       Schedule, TimeBasis, WorkWindow)
from constructiq.planning.calendar import WorkCalendar

NS = "http://schemas.microsoft.com/project"
_Q = "{%s}" % NS
# Campos personalizados de tarea (FieldID de MS Project).
CAMPO_ID, CAMPO_MODO, CAMPO_CAMBIO = "188743731", "188743734", "188743737"  # Texto1, Texto2, Texto3
CAMPOS = {CAMPO_ID: ("Text1", "ID ConstructIQ"), CAMPO_MODO: ("Text2", "Modo"),
          CAMPO_CAMBIO: ("Text3", "Cambio")}
TIPO_A_MSP = {PrecedenceType.FF: "0", PrecedenceType.FS: "1", PrecedenceType.SF: "2", PrecedenceType.SS: "3"}
MSP_A_TIPO = {v: k for k, v in TIPO_A_MSP.items()}
# Formatos de duración y desfase: 5 horas, 6 horas transcurridas, 7 días, 8 días transcurridos.
LAG_FORMATO = {LagBasis.WORKING: "5", LagBasis.CALENDAR: "6"}
DECIMAS_DE_MINUTO = 600  # LinkLag va en décimas de minuto
CONSTRAINT_ASAP, CONSTRAINT_SNET = "0", "4"  # Lo antes posible, No comenzar antes del


# ---------------------------------------------------------------------- lectura (verificación)
class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VinculoMSP(_Base):
    predecesora_uid: int
    tipo: PrecedenceType
    desfase_h: float
    base: LagBasis


class TareaMSP(_Base):
    uid: int
    nombre: str
    nivel: int
    resumen: bool
    inicio: datetime
    fin: datetime
    duracion_h: float
    transcurrida: bool
    id_constructiq: Optional[str] = None
    modo: Optional[str] = None
    cambio: Optional[str] = None
    notas: Optional[str] = None
    inicio_minimo: Optional[datetime] = None
    linea_base: Optional[tuple[datetime, datetime]] = None
    porcentaje: int = 0
    predecesoras: list[VinculoMSP] = Field(default_factory=list)


class CalendarioMSP(_Base):
    uid: int
    nombre: str
    ventanas: dict[int, list[tuple[int, int]]] = Field(
        description="Día de la semana (0 = lunes) -> ventanas laborales [desde, hasta) en horas")

    def spec(self) -> CalendarSpec:
        return CalendarSpec(id=str(self.uid), name=self.nombre, weekly_windows={
            d: [WorkWindow(start_hour=a, end_hour=b) for a, b in vs] for d, vs in self.ventanas.items() if vs})


class PlanMSP(_Base):
    nombre: str
    inicio: datetime
    fin: datetime
    calendario_uid: int
    calendarios: list[CalendarioMSP]
    tareas: list[TareaMSP]

    def actividades(self) -> dict[str, TareaMSP]:
        """Tareas con id de ConstructIQ (sin las tareas resumen)."""
        return {t.id_constructiq: t for t in self.tareas if t.id_constructiq and not t.resumen}


# ---------------------------------------------------------------------- formato
def _fecha(d: datetime) -> str:
    return d.replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M:%S")


def _duracion(horas: float) -> str:
    h = int(horas)
    m = round((horas - h) * 60)
    return f"PT{h}H{m}M0S"


def _leer_duracion(texto: str) -> float:
    # PT16H0M0S
    cuerpo = texto.removeprefix("PT")
    h, resto = cuerpo.split("H")
    m, resto = resto.split("M")
    return int(h) + int(m) / 60 + float(resto.rstrip("S") or 0) / 3600


def _dia_msp(d: int) -> str:
    """0 = lunes (motor) -> DayType de MS Project (1 = domingo ... 7 = sábado)."""
    return str((d + 1) % 7 + 1)


def _dia_motor(day_type: str) -> int:
    return (int(day_type) - 2) % 7


def _hora(h: int) -> str:
    return f"{h % 24:02d}:00:00"


def _sub(padre: ET.Element, etiqueta: str, texto=None) -> ET.Element:
    e = ET.SubElement(padre, etiqueta)
    if texto is not None:
        e.text = str(texto)
    return e


def _nombre(actividad) -> str:
    nombre = actividad.name or actividad.id
    return nombre[:1].upper() + nombre[1:]


# ---------------------------------------------------------------------- cambios
class Cambio(_Base):
    actividad_id: str
    nombre: str
    inicio_antes: datetime
    inicio_nuevo: datetime
    fin_antes: datetime
    fin_nuevo: datetime
    dias: float = Field(description="Desplazamiento del inicio en días corridos (+ es más tarde)")
    modo_antes: str
    modo_nuevo: str

    def texto(self) -> str:
        partes = []
        if self.inicio_antes != self.inicio_nuevo:
            horas = round((self.inicio_nuevo - self.inicio_antes).total_seconds() / 3600)
            signo = "+" if horas > 0 else ""
            if abs(horas) < 24:  # menos de un día: en horas y con la hora del día
                partes.append(f"Inicio {signo}{horas} h ({self.inicio_antes:%d-%m %H:%M} → "
                              f"{self.inicio_nuevo:%d-%m %H:%M})")
            else:
                dias = int(self.dias) if self.dias == int(self.dias) else self.dias
                partes.append(f"Inicio {signo}{dias} d ({self.inicio_antes:%d-%m} → {self.inicio_nuevo:%d-%m})")
        elif self.fin_antes != self.fin_nuevo:
            partes.append(f"Fin {self.fin_antes:%d-%m} → {self.fin_nuevo:%d-%m}")
        if self.modo_antes != self.modo_nuevo:
            partes.append(f"modo {self.modo_antes} → {self.modo_nuevo}")
        return ", ".join(partes)


def cambios(proyecto: Project, programa: Schedule, anterior: Optional[Schedule]) -> list[Cambio]:
    """Actividades cuyo inicio, fin o modo cambió respecto del programa anterior."""
    if anterior is None:
        return []
    antes = anterior.by_id()
    t0 = proyecto.start
    salida = []
    for s in programa.activities:
        a = antes.get(s.activity_id)
        if a is None or (a.start_h, a.end_h, a.mode_id) == (s.start_h, s.end_h, s.mode_id):
            continue
        dias = round((s.start_h - a.start_h) / 24, 1)
        salida.append(Cambio(
            actividad_id=s.activity_id, nombre=_nombre(proyecto.activity(s.activity_id)),
            inicio_antes=t0 + timedelta(hours=a.start_h), inicio_nuevo=t0 + timedelta(hours=s.start_h),
            fin_antes=t0 + timedelta(hours=a.end_h), fin_nuevo=t0 + timedelta(hours=s.end_h),
            dias=int(dias) if dias == int(dias) else dias, modo_antes=a.mode_id, modo_nuevo=s.mode_id))
    return salida


# ---------------------------------------------------------------------- exportar
def exportar(proyecto: Project, programa: Schedule, anterior: Optional[Schedule] = None,
             motivo: str = "") -> bytes:
    """XML MSPDI del programa. ``anterior`` queda como línea base y marca las tareas que cambiaron."""
    tramos = programa.by_id()
    faltan = [a.id for a in proyecto.activities if a.id not in tramos]
    if faltan:
        raise ValueError(f"El programa no trae {len(faltan)} actividades del proyecto: {faltan[:3]}")
    cal = WorkCalendar(proyecto.calendar, proyecto.start)
    t0 = proyecto.start
    en = lambda h: t0 + timedelta(hours=h)  # noqa: E731
    antes = anterior.by_id() if anterior else {}
    movidas = {c.actividad_id: c for c in cambios(proyecto, programa, anterior)}

    ET.register_namespace("", NS)
    raiz = ET.Element(_Q + "Project")
    q = lambda e, etiqueta, texto=None: _sub(e, _Q + etiqueta, texto)  # noqa: E731
    dias_laborales = [d for d, vs in proyecto.calendar.weekly_windows.items() if vs]
    ventanas = [w for vs in proyecto.calendar.weekly_windows.values() for w in vs]
    q(raiz, "SaveVersion", 14)
    q(raiz, "Name", f"{proyecto.id}-v{programa.project_version}.xml")
    q(raiz, "Title", f"{proyecto.name} · versión {programa.project_version}")
    q(raiz, "ScheduleFromStart", 1)
    q(raiz, "StartDate", _fecha(t0))
    q(raiz, "FinishDate", _fecha(en(programa.makespan_h)))
    q(raiz, "CalendarUID", 1)
    q(raiz, "DefaultStartTime", _hora(min(w.start_hour for w in ventanas)))
    q(raiz, "DefaultFinishTime", _hora(max(w.end_hour for w in ventanas)))
    q(raiz, "MinutesPerDay", round(cal.P * 60 / len(dias_laborales)))
    q(raiz, "MinutesPerWeek", cal.P * 60)
    q(raiz, "DaysPerMonth", 20)
    q(raiz, "DurationFormat", 7)
    q(raiz, "WeekStartDay", 1)

    atributos = q(raiz, "ExtendedAttributes")
    for campo, (nombre_campo, alias) in CAMPOS.items():
        e = q(atributos, "ExtendedAttribute")
        q(e, "FieldID", campo)
        q(e, "FieldName", nombre_campo)
        q(e, "Alias", alias)

    calendarios = q(raiz, "Calendars")
    c = q(calendarios, "Calendar")
    q(c, "UID", 1)
    q(c, "Name", proyecto.calendar.name)
    q(c, "IsBaseCalendar", 1)
    q(c, "IsBaselineCalendar", 0)
    q(c, "BaseCalendarUID", -1)
    semana = q(c, "WeekDays")
    for d in range(7):
        vs = sorted(proyecto.calendar.weekly_windows.get(d, []), key=lambda w: w.start_hour)
        wd = q(semana, "WeekDay")
        q(wd, "DayType", _dia_msp(d))
        q(wd, "DayWorking", 1 if vs else 0)
        if vs:
            horario = q(wd, "WorkingTimes")
            for w in vs:
                wt = q(horario, "WorkingTime")
                q(wt, "FromTime", _hora(w.start_hour))
                q(wt, "ToTime", _hora(w.end_hour))

    # Tareas: por piso (tarea resumen) y, dentro de cada piso, por inicio.
    uid = {a.id: i for i, a in enumerate(proyecto.activities, start=1)}
    predecesoras: dict[str, list] = {}
    for p in proyecto.precedences:
        predecesoras.setdefault(p.succ, []).append(p)
    grupos: dict[Optional[int], list] = {}
    for a in proyecto.activities:
        grupos.setdefault(a.floor, []).append(a)
    tareas = q(raiz, "Tasks")
    fila = 0
    siguiente_uid = len(proyecto.activities) + 1
    orden_grupos = sorted((g for g in grupos if g is not None)) + ([None] if None in grupos else [])
    for n_grupo, piso in enumerate(orden_grupos, start=1):
        hijas = sorted(grupos[piso], key=lambda a: (tramos[a.id].start_h, uid[a.id]))
        nivel = 1
        if piso is not None:
            fila += 1
            inicio = min(tramos[a.id].start_h for a in hijas)
            fin = max(tramos[a.id].end_h for a in hijas)
            t = q(tareas, "Task")
            q(t, "UID", siguiente_uid)
            q(t, "ID", fila)
            q(t, "Name", f"Piso {piso}")
            q(t, "OutlineNumber", n_grupo)
            q(t, "OutlineLevel", 1)
            q(t, "Start", _fecha(en(inicio)))
            q(t, "Finish", _fecha(en(fin)))
            q(t, "Duration", _duracion(cal.W(fin) - cal.W(inicio)))
            q(t, "DurationFormat", 7)
            q(t, "Milestone", 0)
            q(t, "Summary", 1)
            siguiente_uid += 1
            nivel = 2
        for n_hija, a in enumerate(hijas, start=1):
            fila += 1
            s = tramos[a.id]
            fisica = a.time_basis == TimeBasis.PHYSICAL
            horas = (s.end_h - s.start_h) if fisica else (cal.W(s.end_h) - cal.W(s.start_h))
            t = q(tareas, "Task")
            q(t, "UID", uid[a.id])
            q(t, "ID", fila)
            q(t, "Name", _nombre(a))
            q(t, "Type", 1)  # duración fija
            q(t, "OutlineNumber", f"{n_grupo}.{n_hija}" if nivel == 2 else n_grupo)
            q(t, "OutlineLevel", nivel)
            q(t, "Start", _fecha(en(s.start_h)))
            q(t, "Finish", _fecha(en(s.end_h)))
            q(t, "Duration", _duracion(horas))
            q(t, "DurationFormat", 8 if fisica else 7)
            q(t, "Milestone", 1 if horas == 0 else 0)
            q(t, "Summary", 0)
            avance = 100 if a.status == ActivityStatus.COMPLETED else round(a.progress * 100)
            q(t, "PercentComplete", avance)
            if a.actual_start_h is not None:
                q(t, "ActualStart", _fecha(en(a.actual_start_h)))
            if a.status == ActivityStatus.COMPLETED and a.actual_end_h is not None:
                q(t, "ActualFinish", _fecha(en(a.actual_end_h)))
            # ConstraintDate va después de CalendarUID: en otro lugar MS Project conserva el
            # tipo, descarta la fecha sin avisar y el programa vuelve a "lo antes posible"
            # (medido en MS Project por los autores de mspdi).
            pendiente = a.status == ActivityStatus.PLANNED
            q(t, "ConstraintType", CONSTRAINT_SNET if pendiente else CONSTRAINT_ASAP)
            q(t, "CalendarUID", -1)  # calendario del proyecto
            if pendiente:
                q(t, "ConstraintDate", _fecha(en(s.start_h)))
            cambio = movidas.get(a.id)
            if cambio and motivo:
                q(t, "Notes", f"{cambio.texto()}. Motivo: {motivo}")
            for p in predecesoras.get(a.id, []):
                lag = p.lag_for_mode(tramos[p.pred].mode_id)
                v = q(t, "PredecessorLink")
                q(v, "PredecessorUID", uid[p.pred])
                q(v, "Type", TIPO_A_MSP[p.type])
                q(v, "CrossProject", 0)
                q(v, "LinkLag", lag * DECIMAS_DE_MINUTO)
                q(v, "LagFormat", LAG_FORMATO[p.lag_basis])
            for campo, valor in ((CAMPO_ID, a.id), (CAMPO_MODO, s.mode_id),
                                 (CAMPO_CAMBIO, cambio.texto() if cambio else None)):
                if valor:
                    e = q(t, "ExtendedAttribute")
                    q(e, "FieldID", campo)
                    q(e, "Value", valor)
            previo = antes.get(a.id)
            if previo is not None:
                b = q(t, "Baseline")
                q(b, "Number", 0)
                q(b, "Start", _fecha(en(previo.start_h)))
                q(b, "Finish", _fecha(en(previo.end_h)))
    ET.indent(raiz)
    return ET.tostring(raiz, encoding="utf-8", xml_declaration=True)


# ---------------------------------------------------------------------- leer
def leer(xml: bytes | str) -> PlanMSP:
    """Lee un MSPDI (el exportado aquí o uno de MS Project) en lo que el conector usa."""
    raiz = ET.fromstring(xml)
    ns = {"p": NS}
    texto = lambda e, etiqueta, defecto=None: (  # noqa: E731
        e.findtext(f"p:{etiqueta}", defecto, ns))
    fecha = lambda s: datetime.fromisoformat(s)  # noqa: E731

    calendarios = []
    for c in raiz.findall("p:Calendars/p:Calendar", ns):
        ventanas: dict[int, list[tuple[int, int]]] = {}
        for wd in c.findall("p:WeekDays/p:WeekDay", ns):
            dia = texto(wd, "DayType")
            if dia == "0" or texto(wd, "DayWorking") != "1":
                continue  # DayType 0: excepción por fecha, no un día de la semana
            for wt in wd.findall("p:WorkingTimes/p:WorkingTime", ns):
                desde = int(texto(wt, "FromTime")[:2])
                hasta = int(texto(wt, "ToTime")[:2]) or 24
                ventanas.setdefault(_dia_motor(dia), []).append((desde, hasta))
        calendarios.append(CalendarioMSP(uid=int(texto(c, "UID")), nombre=texto(c, "Name", ""), ventanas=ventanas))

    tareas = []
    for t in raiz.findall("p:Tasks/p:Task", ns):
        if texto(t, "UID") == "0" or texto(t, "IsNull") == "1":
            continue  # tarea resumen del proyecto / fila vacía
        extra = {e.findtext("p:FieldID", None, ns): e.findtext("p:Value", None, ns)
                 for e in t.findall("p:ExtendedAttribute", ns)}
        vinculos = [VinculoMSP(
            predecesora_uid=int(texto(v, "PredecessorUID")), tipo=MSP_A_TIPO[texto(v, "Type", "1")],
            desfase_h=int(texto(v, "LinkLag", "0")) / DECIMAS_DE_MINUTO,
            base=LagBasis.CALENDAR if texto(v, "LagFormat") in ("4", "6", "8", "10", "12") else LagBasis.WORKING)
            for v in t.findall("p:PredecessorLink", ns)]
        base = next((b for b in t.findall("p:Baseline", ns) if texto(b, "Number") == "0"), None)
        restriccion = texto(t, "ConstraintType")
        tareas.append(TareaMSP(
            uid=int(texto(t, "UID")), nombre=texto(t, "Name", ""), nivel=int(texto(t, "OutlineLevel", "1")),
            resumen=texto(t, "Summary") == "1", inicio=fecha(texto(t, "Start")), fin=fecha(texto(t, "Finish")),
            duracion_h=_leer_duracion(texto(t, "Duration", "PT0H0M0S")),
            transcurrida=texto(t, "DurationFormat") in ("4", "6", "8", "10", "12"),
            id_constructiq=extra.get(CAMPO_ID), modo=extra.get(CAMPO_MODO), cambio=extra.get(CAMPO_CAMBIO),
            notas=texto(t, "Notes"),
            inicio_minimo=fecha(texto(t, "ConstraintDate")) if restriccion == CONSTRAINT_SNET else None,
            linea_base=(fecha(texto(base, "Start")), fecha(texto(base, "Finish"))) if base is not None else None,
            porcentaje=int(texto(t, "PercentComplete", "0")), predecesoras=vinculos))

    return PlanMSP(nombre=texto(raiz, "Title") or texto(raiz, "Name", ""),
                   inicio=fecha(texto(raiz, "StartDate")), fin=fecha(texto(raiz, "FinishDate")),
                   calendario_uid=int(texto(raiz, "CalendarUID", "1")), calendarios=calendarios, tareas=tareas)


# ---------------------------------------------------------------------- plan de la sesión
class PlanAprobado(_Base):
    """Lo que la sesión expone del programa vigente y de la última aprobación."""
    version: int
    proyecto: Project
    programa: Schedule
    anterior: Optional[Schedule] = None
    aprobado_por: Optional[str] = None
    propuesta_id: Optional[str] = None
    alternativa: Optional[str] = None
    motivo: str = ""


def fecha_termino(proyecto, horas: float) -> date:
    """Fecha de término de un programa: inicio del proyecto + ``makespan_h``, en la zona del proyecto.

    Una sola función para el encabezado del Gantt del chat («Plan versión N · término: …») y el término
    vigente y base de la gerencia, así las dos pantallas no pueden mostrar fechas distintas.
    """
    return (proyecto.start + timedelta(hours=horas)).date()


def plan_aprobado(sesion) -> PlanAprobado:
    """Programa vigente (``motor.ws``) y, si hubo una aprobación, el programa que reemplazó y por qué.

    Solo lee la sesión: ``motor.history`` dice qué propuesta se aprobó, su ``original_schedule`` es
    el programa anterior y el mensaje que la originó sale de ``sesion.mensajes``.
    """
    motor = sesion.motor
    with motor.lock:
        proyecto, programa = motor.ws.project, motor.ws.approved
        historia = list(motor.history)
        propuestas = dict(motor.proposals)
    if programa is None or programa.project_version != proyecto.version:
        raise ValueError("No hay un programa aprobado vigente")
    plan = PlanAprobado(version=proyecto.version, proyecto=proyecto, programa=programa)
    ultima = next((h for h in reversed(historia)
                   if h.get("action") == "approve" and h.get("version") == proyecto.version), None)
    if ultima is None:
        return plan
    propuesta = propuestas.get(ultima["proposal"])
    alternativa = next((a for a in propuesta.alternatives if a.id == ultima["alternative"]), None) \
        if propuesta else None
    etiqueta = alternativa.label if alternativa else ultima["alternative"]
    origen = next(((m, r) for m, r in list(sesion.mensajes.values()) if r.propuesta_id == ultima["proposal"]),
                  None)
    motivo = f"{etiqueta}, aprobada por {ultima['user']} (versión {proyecto.version})"
    if origen:
        mensaje, respuesta = origen
        motivo = f"{respuesta.resumen} Reporte {mensaje.mensaje_id}: «{mensaje.texto}». {motivo}"
    return plan.model_copy(update=dict(
        anterior=propuesta.original_schedule if propuesta else None, aprobado_por=ultima["user"],
        propuesta_id=ultima["proposal"], alternativa=etiqueta, motivo=motivo))


class RespuestaCambios(_Base):
    version: int
    aprobado_por: Optional[str] = None
    propuesta_id: Optional[str] = None
    alternativa: Optional[str] = None
    motivo: str = ""
    cambios: list[Cambio]


def crear_router_msproject(sesion: Callable) -> APIRouter:
    """``sesion``: función que devuelve la ``SesionTerreno`` vigente.

    GET /terreno/plan.xml?remitente=…&version=…   XML MSPDI del programa vigente (descarga)
    GET /terreno/plan/cambios?remitente=…        tareas que cambiaron con la última aprobación
    Solo remitentes autorizados. Con ``version``, responde 409 si el programa vigente ya es otro.
    """
    r = APIRouter(prefix="/terreno", tags=["terreno"])

    def vigente(remitente: str, version: Optional[int]) -> PlanAprobado:
        s = sesion()
        if not s.config.autorizado(remitente):
            raise HTTPException(403, f"Remitente no autorizado: {remitente}")
        try:
            plan = plan_aprobado(s)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        if version is not None and version != plan.version:
            raise HTTPException(409, f"El programa vigente es la versión {plan.version}, no la {version}")
        return plan

    @r.get("/plan.xml", response_class=Response,
           responses={200: {"content": {"application/xml": {}}, "description": "Plan en MSPDI"}})
    def plan_xml(remitente: str = Query(...), version: Optional[int] = None):
        plan = vigente(remitente, version)
        xml = exportar(plan.proyecto, plan.programa, plan.anterior, plan.motivo)
        nombre = f"constructiq-{plan.proyecto.id}-v{plan.version}.xml"
        return Response(xml, media_type="application/xml",
                        headers={"Content-Disposition": f'attachment; filename="{nombre}"',
                                 "Cache-Control": "no-store"})

    @r.get("/plan/cambios", response_model=RespuestaCambios)
    def plan_cambios(remitente: str = Query(...), version: Optional[int] = None):
        plan = vigente(remitente, version)
        return RespuestaCambios(version=plan.version, aprobado_por=plan.aprobado_por,
                                propuesta_id=plan.propuesta_id,
                                alternativa=None if plan.alternativa is None else nombre_alternativa(plan.alternativa),  # solo presentación: el XML y los ids siguen con los códigos
                                motivo=plan.motivo,
                                cambios=cambios(plan.proyecto, plan.programa, plan.anterior))

    return r
