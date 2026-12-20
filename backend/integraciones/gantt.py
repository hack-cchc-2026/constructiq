"""Mini Gantt de antes y después para el chat: lo que cambió y su vecindad, sin recalcular.

    GET /terreno/plan/gantt?remitente=…&version=…                 última aprobación: plan anterior → vigente
    GET /terreno/propuesta/{id}/gantt?remitente=…&alternativa=A1  plan vigente → una opción de la propuesta

Lee los programas que la sesión ya tiene: el vigente y la ``original_schedule`` de la propuesta
aprobada (como ``/terreno/plan/cambios``), o el programa de cada alternativa guardado en la
propuesta. No llama al motor.

Qué filas van:
- Una ventana de ``VENTANA_DIAS`` (6 semanas) que parte una semana antes del primer cambio, donde
  nace el imprevisto (o en hoy, si está a menos de 3 semanas antes, para ver la línea de hoy).
- Las partidas que cambiaron en esa ventana y, para dar contexto, las que no cambiaron en los mismos
  pisos. Las primeras ``MAX_VISIBLES`` (primero las que cambiaron) son ``principal``: el chat muestra
  esas y el resto con «ver más», hasta ``MAX_FILAS``.
- Las coordenadas de las barras van en días desde ``desde``, para dibujarlas sin zona horaria.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Callable, Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from constructiq.domain.models import Project, Schedule

from .msproject import fecha_termino, plan_aprobado
from .nombres import nombre, nombre_alternativa
from .textos import etiqueta_dias, termino_texto

VENTANA_DIAS = 42       # 6 semanas
ANTES_DIAS = 7          # la ventana parte una semana antes del primer cambio
MAX_VISIBLES = 10
MAX_FILAS = 30


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FilaGantt(_Base):
    actividad_id: str
    nombre: str = Field(description="Nombre amigable corto («Hormigón losa P7-S2»)")
    nombre_completo: str
    piso: Optional[int] = None
    antes: tuple[float, float] = Field(description="Barra del plan anterior, en días desde ``desde``")
    nuevo: tuple[float, float] = Field(description="Barra del plan nuevo, en días desde ``desde``")
    inicio_antes: datetime
    fin_antes: datetime
    inicio_nuevo: datetime
    fin_nuevo: datetime
    movida: bool
    desplazamiento_h: float = Field(description="Cuánto se movió el inicio (o el fin, si el inicio no cambió), "
                                                "en horas corridas; + es más tarde")
    etiqueta: str = Field(description="Días redondeados: «+5 d», «−2 d», «<1 d» (menos de medio día), "
                                      "«modo» o vacío")
    principal: bool = Field(description="Va entre las primeras filas; el resto, con «ver más»")


class GanttPlan(_Base):
    tipo: Literal["aprobado", "alternativa"]
    version: int = Field(description="Versión del plan vigente (con «aprobado», la que dejó la aprobación)")
    propuesta_id: Optional[str] = None
    alternativa_id: Optional[str] = None
    alternativa: Optional[str] = Field(None, description="Nombre amigable de la alternativa")
    termino_antes: date
    termino_nuevo: date
    termino_dias: float = Field(description="Término nuevo menos el anterior, en días (+ es atraso)")
    termino_texto: str = Field(description="Para el encabezado, en días redondeados: «+7 días», «<1 día», "
                                           "«sin cambios»")
    hoy: date
    desde: date
    dias_ventana: int
    hoy_x: float = Field(description="Hoy (00:00) en días desde ``desde``; puede caer fuera de la ventana")
    filas: list[FilaGantt]
    total_cambios: int
    cambios_fuera: int = Field(description="Partidas que cambiaron y no están en las filas")
    max_visibles: int = MAX_VISIBLES


def _dias(horas: float) -> float:
    d = round(horas / 24, 1)
    return int(d) if d == int(d) else d


def etiqueta(desplazamiento_h: float, cambia_modo: bool = False) -> str:
    """«+5 d», «−2 d» en días redondeados; menos de medio día, «<1 d». Nunca horas ni decimales:
    el dato exacto va en ``desplazamiento_h`` y en las fechas de la fila."""
    if not desplazamiento_h:
        return "modo" if cambia_modo else ""
    return etiqueta_dias(desplazamiento_h)


def _nombres(proyecto: Project, actividad_id: str) -> tuple[str, str]:
    corto, completo = nombre(actividad_id, corto=True), nombre(actividad_id)
    if corto == actividad_id:  # un código que nombres.py no conoce: el nombre del motor
        a = next((x for x in proyecto.activities if x.id == actividad_id), None)
        texto = (a.name or actividad_id) if a else actividad_id
        corto = completo = texto[:1].upper() + texto[1:]
    return corto, completo


def gantt(proyecto: Project, antes: Schedule, nuevo: Schedule, hoy: date, **datos) -> GanttPlan:
    """Filas, ventana y término para dibujar ``antes`` → ``nuevo``. ``datos``: tipo, versión e ids."""
    t0 = proyecto.start
    previo = antes.by_id()
    pisos = {a.id: a.floor for a in proyecto.activities}
    pares = [(previo[s.activity_id], s) for s in nuevo.activities if s.activity_id in previo]
    cambiadas = {s.activity_id for a, s in pares if (a.start_h, a.end_h, a.mode_id) != (s.start_h, s.end_h, s.mode_id)}
    hoy_h = (datetime.combine(hoy, time.min, tzinfo=t0.tzinfo) - t0).total_seconds() / 3600
    ventana_h = VENTANA_DIAS * 24

    # Ventana: parte una semana antes del primer cambio. Con el pasivo cambian cientos de partidas
    # hasta el final de la obra; lo que interesa es dónde empieza a moverse el programa.
    def toca(a, s, desde_h):
        return min(a.start_h, s.start_h) < desde_h + ventana_h and max(a.end_h, s.end_h) > desde_h
    if cambiadas:
        desde_h = min(min(a.start_h, s.start_h) for a, s in pares if s.activity_id in cambiadas) - ANTES_DIAS * 24
        if desde_h - 21 * 24 <= hoy_h < desde_h:  # hoy está cerca: la ventana parte en hoy, para ver la línea
            desde_h = hoy_h - 2 * 24
    else:
        desde_h = hoy_h - 2 * 24
    desde = (t0 + timedelta(hours=desde_h)).date()
    desde_h = (datetime.combine(desde, time.min, tzinfo=t0.tzinfo) - t0).total_seconds() / 3600

    en_ventana = sorted(((a, s) for a, s in pares if toca(a, s, desde_h)),
                        key=lambda p: (p[1].start_h, p[1].end_h, p[1].activity_id))
    movidas = [p for p in en_ventana if p[1].activity_id in cambiadas]
    pisos_afectados = {pisos.get(s.activity_id) for _, s in movidas} - {None}
    # Contexto: sin cambios, en los pisos afectados; las más cercanas al primer cambio primero.
    ancla = movidas[0][1].start_h if movidas else hoy_h
    vecinas = sorted((p for p in en_ventana if p[1].activity_id not in cambiadas
                      and (not pisos_afectados or pisos.get(p[1].activity_id) in pisos_afectados)),
                     key=lambda p: abs(p[1].start_h - ancla))
    elegidas = (movidas + vecinas)[:MAX_FILAS]
    principales = {s.activity_id for _, s in elegidas[:MAX_VISIBLES]}

    x = lambda h: round((h - desde_h) / 24, 3)  # noqa: E731
    en = lambda h: t0 + timedelta(hours=h)  # noqa: E731
    filas = []
    for a, s in sorted(elegidas, key=lambda p: (p[1].start_h, p[1].end_h, p[1].activity_id)):
        movida = s.activity_id in cambiadas
        desplazamiento = (s.start_h - a.start_h) or (s.end_h - a.end_h)
        corto, completo = _nombres(proyecto, s.activity_id)
        filas.append(FilaGantt(
            actividad_id=s.activity_id, nombre=corto, nombre_completo=completo, piso=pisos.get(s.activity_id),
            antes=(x(a.start_h), x(a.end_h)), nuevo=(x(s.start_h), x(s.end_h)),
            inicio_antes=en(a.start_h), fin_antes=en(a.end_h), inicio_nuevo=en(s.start_h), fin_nuevo=en(s.end_h),
            movida=movida, desplazamiento_h=desplazamiento,
            etiqueta=etiqueta(desplazamiento, a.mode_id != s.mode_id) if movida else "",
            principal=s.activity_id in principales))
    incluidas = sum(f.movida for f in filas)
    return GanttPlan(
        termino_antes=fecha_termino(proyecto, antes.makespan_h),
        termino_nuevo=fecha_termino(proyecto, nuevo.makespan_h),
        termino_dias=_dias(nuevo.makespan_h - antes.makespan_h),
        termino_texto=termino_texto(nuevo.makespan_h - antes.makespan_h), hoy=hoy, desde=desde,
        dias_ventana=VENTANA_DIAS, hoy_x=x(hoy_h), filas=filas, total_cambios=len(cambiadas),
        cambios_fuera=len(cambiadas) - incluidas, **datos)


# ---------------------------------------------------------------------- router
def crear_router_gantt(sesion: Callable) -> APIRouter:
    """``sesion``: función que devuelve la ``SesionTerreno`` vigente. Solo remitentes autorizados."""
    r = APIRouter(prefix="/terreno", tags=["terreno"])

    def autorizada(remitente: str):
        s = sesion()
        if not s.config.autorizado(remitente):
            raise HTTPException(403, f"Remitente no autorizado: {remitente}")
        return s

    @r.get("/plan/gantt", response_model=GanttPlan)
    def plan_gantt(remitente: str = Query(...), version: Optional[int] = None):
        s = autorizada(remitente)
        try:
            plan = plan_aprobado(s)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        if version is not None and version != plan.version:
            raise HTTPException(409, f"El programa vigente es la versión {plan.version}, no la {version}")
        return gantt(plan.proyecto, plan.anterior or plan.programa, plan.programa, s.svc.hoy,
                     tipo="aprobado", version=plan.version, propuesta_id=plan.propuesta_id,
                     alternativa=None if plan.alternativa is None else nombre_alternativa(plan.alternativa))

    @r.get("/propuesta/{propuesta_id}/gantt", response_model=GanttPlan)
    def propuesta_gantt(propuesta_id: str, remitente: str = Query(...), alternativa: str = Query(...)):
        s = autorizada(remitente)
        motor = s.motor
        with motor.lock:
            propuesta = motor.proposals.get(propuesta_id)
            proyecto, version = motor.ws.project, motor.ws.project.version
        if propuesta is None:
            raise HTTPException(404, "Propuesta desconocida")
        alt = next((a for a in propuesta.alternatives if a.id == alternativa), None)
        if alt is None:
            raise HTTPException(404, f"La propuesta no tiene la alternativa {alternativa}")
        return gantt(proyecto, propuesta.original_schedule, alt.schedule, s.svc.hoy,
                     tipo="alternativa", version=version, propuesta_id=propuesta_id,
                     alternativa_id=alt.id, alternativa=nombre_alternativa(alt.label))

    return r
