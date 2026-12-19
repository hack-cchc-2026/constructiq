"""Vista de gerencia: los datos clave de la obra en una pantalla, sin tener que interpretarlos.

    GET /terreno/gerencia           panel para computador (gerencia.html), se actualiza solo
    GET /terreno/gerencia/resumen   lo que muestra el panel, en JSON

Todo sale de la sesión y de abastecimiento, sin modificarlos:
- Desvío: término del programa vigente contra el del plan base (el programa de la versión 1,
  que es la ``original_schedule`` de la primera propuesta aprobada).
- Costo del atraso: días de desvío por el costo diario de la obra, más las primas de las
  decisiones aprobadas. El caso base no trae costo diario: sin ``CONSTRUCTIQ_COSTO_DIARIO_CLP``
  (o ``budget.daily_avoidable_cost_clp`` en el proyecto) no se valoriza el atraso y se dice.
- Lotes: los en riesgo y las próximas entregas, con la holgura de abastecimiento
  (``Integracion.sensibilidad``): hasta cuándo puede llegar el material sin mover el término.
- Decisiones: aprobadas (``motor.history``) y pendientes (propuestas en estado PROPOSED).
- Antes y después: programa por piso del plan anterior y del vigente (``plan_aprobado``).
- Caso real: plazo y rendimiento de la obra de referencia (``data/caso_base.json``) y el ritmo
  que da el motor con la calibración de cuadrillas (``docs/motor/calibracion_pisos.json``).

Lectura sin identidad, como los paneles de abastecimiento en modo demo.
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Callable, Literal, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from constructiq.domain.models import ApprovalStatus

from .msproject import plan_aprobado

RAIZ = Path(__file__).resolve().parents[2]
CASO_BASE = RAIZ / "data" / "caso_base.json"
CALIBRACION = RAIZ / "docs" / "motor" / "calibracion_pisos.json"
ENV_COSTO_DIARIO = "CONSTRUCTIQ_COSTO_DIARIO_CLP"
# Semáforo del desvío: verde sin atraso, ámbar hasta una semana, rojo sobre una semana.
DESVIO_ROJO_DIAS = 7
MAX_LOTES = 4

Semaforo = Literal["verde", "ambar", "rojo", "gris"]
ORDEN = {"gris": 0, "verde": 1, "ambar": 2, "rojo": 3}


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Desvio(_Base):
    semaforo: Semaforo
    dias: float = Field(description="Término vigente menos término del plan base, en días corridos")
    termino_base: date
    termino_vigente: date
    pendiente_dias: Optional[float] = Field(
        None, description="Atraso del término si no se decide la propuesta pendiente (impacto pasivo)")


class Costo(_Base):
    semaforo: Semaforo
    clp: Optional[int] = Field(description="Costo estimado: atraso valorizado más primas aprobadas")
    primas_aprobadas_clp: int
    costo_diario_clp: Optional[int] = None
    detalle: str


class LoteGerencia(_Base):
    lote: str
    material: str
    semaforo: Semaforo
    en_riesgo: bool
    fecha_necesaria: date
    disponible: Optional[date] = None
    holgura_dias: Optional[int] = Field(None, description="Días que puede atrasarse sin mover el término")
    fecha_limite: Optional[date] = Field(None, description="Última fecha de llegada sin mover el término")
    impacto_dias: Optional[float] = Field(None, description="Cuánto mueve el término con la llegada estimada")
    texto: str


class Lotes(_Base):
    semaforo: Semaforo
    en_riesgo: int
    lotes: list[LoteGerencia]


class Decision(_Base):
    propuesta_id: str
    version: Optional[int] = None
    alternativa: Optional[str] = None
    responsable: Optional[str] = None
    resumen: str = ""
    impacto_dias: Optional[float] = None


class Decisiones(_Base):
    semaforo: Semaforo
    aprobadas: int
    pendientes: int
    ultimas_aprobadas: list[Decision]
    por_decidir: list[Decision]


class Indicadores(_Base):
    desvio: Desvio
    costo: Costo
    lotes: Lotes
    decisiones: Decisiones


class Piso(_Base):
    piso: int
    inicio: datetime
    fin: datetime


class Gantt(_Base):
    inicio: datetime
    fin: datetime
    hoy: date
    vigente: list[Piso]
    anterior: Optional[list[Piso]] = Field(None, description="Plan anterior a la última aprobación")
    pisos_cambiados: list[int] = Field(default_factory=list)
    version: int
    aprobado_por: Optional[str] = None
    alternativa: Optional[str] = None


class CasoReal(_Base):
    obra: str
    plazo_planificado_meses: float
    plazo_real_meses: float
    rendimiento_proyectado_pisos_mes: float
    rendimiento_real_pisos_mes: float
    motor_pisos_mes: Optional[float] = None
    motor_cuadrillas: Optional[str] = None
    motor_pisos_medidos: Optional[int] = None
    nota: str
    fuente: str


class Resumen(_Base):
    obra: str
    hoy: date
    version: int
    actualizado: datetime
    indicadores: Indicadores
    gantt: Gantt
    caso_real: Optional[CasoReal] = None


# ---------------------------------------------------------------------- utilidades
def _dias(horas: float) -> float:
    d = round(horas / 24, 1)
    return int(d) if d == int(d) else d


def _peor(*semaforos: Semaforo) -> Semaforo:
    return max(semaforos, key=ORDEN.get)


def costo_diario_desde_entorno() -> Optional[int]:
    """``CONSTRUCTIQ_COSTO_DIARIO_CLP``: costo diario evitable de la obra, en pesos (supuesto del equipo)."""
    valor = os.getenv(ENV_COSTO_DIARIO, "").strip().replace(".", "").replace("_", "")
    if not valor:
        return None
    if not valor.isdigit() or int(valor) <= 0:
        raise ValueError(f"{ENV_COSTO_DIARIO} debe ser un monto entero en pesos mayor que cero: {valor!r}")
    return int(valor)


def _pisos(proyecto, programa) -> list[Piso]:
    pisos: dict[int, list[int]] = {}
    tramos = programa.by_id()
    for a in proyecto.activities:
        s = tramos.get(a.id)
        if a.floor is None or s is None:
            continue
        rango = pisos.setdefault(a.floor, [s.start_h, s.end_h])
        rango[0], rango[1] = min(rango[0], s.start_h), max(rango[1], s.end_h)
    t0 = proyecto.start
    return [Piso(piso=p, inicio=t0 + timedelta(hours=a), fin=t0 + timedelta(hours=b))
            for p, (a, b) in sorted(pisos.items())]


# ---------------------------------------------------------------------- caso real
@lru_cache(maxsize=1)
def caso_real() -> Optional[CasoReal]:
    try:
        caso = json.loads(CASO_BASE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    real, rend = caso["resultado_real"], caso["rendimientos"]
    motor = None
    try:
        calibracion = json.loads(CALIBRACION.read_text(encoding="utf-8"))
        # La configuración de cuadrillas cuyo ritmo medido coincide con el real.
        motor = next((r for r in calibracion["resultados"]
                      if abs(r["pisos_por_mes"] - rend["real"]["pisos_por_mes"]) < 0.005), None)
        medidos = calibracion.get("pisos")
    except (OSError, ValueError, KeyError):
        medidos = None
    return CasoReal(
        obra=caso["fuente_general"].split(".")[0],
        plazo_planificado_meses=real["plazo_contractual_meses"], plazo_real_meses=real["plazo_real_meses"],
        rendimiento_proyectado_pisos_mes=rend["proyectado"]["pisos_por_mes"],
        rendimiento_real_pisos_mes=rend["real"]["pisos_por_mes"],
        motor_pisos_mes=motor["pisos_por_mes"] if motor else None,
        motor_cuadrillas=motor["config"] if motor else None,
        motor_pisos_medidos=medidos if motor else None,
        nota=("Con 2 cuadrillas de enfierradura y 2 de moldaje, el motor da el mismo ritmo que la obra "
              "real. Es una coincidencia que falta validar con los mentores, no un ajuste fino."
              if motor else "Sin medición de calibración disponible."),
        fuente=f"{real['fuente']} y {rend['real']['fuente']}; calibración del motor (docs/motor)")


# ---------------------------------------------------------------------- resumen
def resumen(sesion, costo_diario_clp: Optional[int] = None) -> Resumen:
    plan = plan_aprobado(sesion)  # ValueError si no hay programa vigente
    motor, svc, integracion = sesion.motor, sesion.svc, sesion.integracion
    with motor.lock:
        historia = list(motor.history)
        propuestas = dict(motor.proposals)
    proyecto, programa = plan.proyecto, plan.programa
    t0 = proyecto.start
    respuestas = {r.propuesta_id: r for _, r in list(sesion.mensajes.values()) if r.propuesta_id}

    # Decisiones
    aprobaciones = [h for h in historia if h.get("action") == "approve"]
    aprobadas, primas = [], 0
    for h in aprobaciones:
        p = propuestas.get(h["proposal"])
        alt = next((a for a in p.alternatives if a.id == h["alternative"]), None) if p else None
        primas += alt.cost_clp if alt else 0
        r = respuestas.get(h["proposal"])
        aprobadas.append(Decision(propuesta_id=h["proposal"], version=h["version"],
                                  alternativa=alt.label if alt else h["alternative"], responsable=h["user"],
                                  resumen=r.resumen if r else "",
                                  impacto_dias=_dias(alt.makespan_h - p.baseline_makespan_h) if alt else None))
    por_decidir = []
    for p in propuestas.values():
        if p.status != ApprovalStatus.PROPOSED:
            continue
        r = respuestas.get(p.id)
        texto = r.resumen if r else next((l for l in p.summary.splitlines() if l.strip()), "")
        por_decidir.append(Decision(propuesta_id=p.id, resumen=texto,
                                    impacto_dias=_dias(max(0, p.passive_makespan_h - p.baseline_makespan_h))))
    decisiones = Decisiones(semaforo="ambar" if por_decidir else "verde", aprobadas=len(aprobadas),
                            pendientes=len(por_decidir), ultimas_aprobadas=aprobadas[::-1][:3],
                            por_decidir=por_decidir)

    # Desvío frente al plan base (versión 1)
    primera = propuestas.get(aprobaciones[0]["proposal"]) if aprobaciones else None
    base = primera.original_schedule if primera else programa
    dias = _dias(programa.makespan_h - base.makespan_h)
    pendiente = max((d.impacto_dias for d in por_decidir), default=None)
    desvio = Desvio(semaforo="verde" if dias <= 0 else ("rojo" if dias > DESVIO_ROJO_DIAS else "ambar"),
                    dias=dias, termino_base=(t0 + timedelta(hours=base.makespan_h)).date(),
                    termino_vigente=(t0 + timedelta(hours=programa.makespan_h)).date(),
                    pendiente_dias=pendiente)

    # Costo del atraso
    diario = costo_diario_clp if costo_diario_clp is not None else proyecto.budget.daily_avoidable_cost_clp
    if dias > 0 and diario:
        costo = Costo(semaforo="rojo" if dias > DESVIO_ROJO_DIAS else "ambar",
                      clp=round(dias * diario) + primas, primas_aprobadas_clp=primas, costo_diario_clp=diario,
                      detalle=f"{dias} días × ${diario:,.0f} por día".replace(",", ".")
                      + (f" + primas aprobadas" if primas else ""))
    elif dias > 0:
        costo = Costo(semaforo="gris", clp=primas or None, primas_aprobadas_clp=primas,
                      detalle=f"Falta el costo diario de la obra para valorizar {dias} días de atraso"
                      + (" (se muestran solo las primas aprobadas)" if primas else ""))
    else:
        costo = Costo(semaforo="ambar" if primas else "verde", clp=primas, primas_aprobadas_clp=primas,
                      costo_diario_clp=diario,
                      detalle="El término no se atrasa" + ("; primas de las decisiones aprobadas" if primas
                                                            else " y no hay primas aprobadas"))

    # Lotes: en riesgo primero y luego las próximas entregas, con su holgura
    with svc.lock:
        integracion.conciliar()
        filas = svc.resumen_lotes()
        hoy = svc.hoy
        abiertas = [f for f in filas if f["estado"] != "liberado"]
        en_riesgo = sorted((f for f in abiertas if f["en_riesgo"]), key=lambda f: f["fecha_necesaria"])
        proximas = sorted((f for f in abiertas if not f["en_riesgo"] and f["fecha_necesaria"] >= hoy),
                          key=lambda f: f["fecha_necesaria"])
        elegidas = (en_riesgo + proximas)[:max(MAX_LOTES, len(en_riesgo))]
        curvas = {f["id"]: integracion.sensibilidad.lote(f["id"]) for f in elegidas}
    lotes = [_lote(f, curvas[f["id"]]) for f in elegidas]
    indicador_lotes = Lotes(
        semaforo=_peor("verde", *(l.semaforo for l in lotes if l.en_riesgo)) if en_riesgo else "verde",
        en_riesgo=len(en_riesgo), lotes=lotes)

    # Antes y después
    vigente = _pisos(proyecto, programa)
    anterior = _pisos(proyecto, plan.anterior) if plan.anterior else None
    cambiados = sorted(a.piso for a, b in zip(vigente, anterior or [])
                       if (a.inicio, a.fin) != (b.inicio, b.fin)) if anterior else []
    todos = vigente + (anterior or [])
    gantt = Gantt(inicio=min((p.inicio for p in todos), default=t0),
                  fin=max((p.fin for p in todos), default=t0), hoy=hoy, vigente=vigente,
                  anterior=anterior, pisos_cambiados=cambiados, version=plan.version,
                  aprobado_por=plan.aprobado_por, alternativa=plan.alternativa)

    return Resumen(obra=proyecto.name, hoy=hoy, version=plan.version, actualizado=datetime.now(),
                   indicadores=Indicadores(desvio=desvio, costo=costo, lotes=indicador_lotes,
                                           decisiones=decisiones),
                   gantt=gantt, caso_real=caso_real())


def _lote(fila: dict, curva: Optional[dict]) -> LoteGerencia:
    base = dict(lote=fila["id"], material=fila["material"], en_riesgo=fila["en_riesgo"],
                fecha_necesaria=fila["fecha_necesaria"], disponible=fila["fecha_disponible_estimada"])
    if curva is None:
        return LoteGerencia(**base, semaforo="ambar" if fila["en_riesgo"] else "gris",
                            texto="Sin holgura calculada (sin partidas pendientes o sin programa)")
    impacto = curva["impacto_actual_h"]
    impacto_dias = None if impacto is None else _dias(impacto)
    limite = curva["fecha_limite_sin_impacto"]
    if impacto:
        semaforo, texto = "rojo", f"Mueve el término {impacto_dias} días con la llegada estimada"
    elif limite is None:
        semaforo = "ambar" if fila["en_riesgo"] else "verde"
        texto = "Sin holgura: cualquier atraso mueve el término"
    else:
        semaforo = "ambar" if fila["en_riesgo"] else "verde"
        dias = curva["holgura_dias"]
        texto = (f"Sin margen: tiene que llegar a más tardar el {limite:%d-%m}" if dias == 0 else
                 f"Puede atrasarse hasta {dias} {'día' if dias == 1 else 'días'} "
                 f"(llegar el {limite:%d-%m}) sin mover el término")
    return LoteGerencia(**base, semaforo=semaforo, holgura_dias=curva["holgura_dias"], fecha_limite=limite,
                        impacto_dias=impacto_dias, texto=texto)


# ---------------------------------------------------------------------- router
def crear_router_gerencia(sesion: Callable, costo_diario_clp: Optional[int] = None) -> APIRouter:
    """``sesion``: función que devuelve la ``SesionTerreno`` vigente.

    ``costo_diario_clp``: costo diario evitable de la obra; sin él se lee ``CONSTRUCTIQ_COSTO_DIARIO_CLP``.
    """
    diario = costo_diario_clp if costo_diario_clp is not None else costo_diario_desde_entorno()
    r = APIRouter(prefix="/terreno", tags=["terreno"])

    @r.get("/gerencia", include_in_schema=False)
    def panel():
        return FileResponse(Path(__file__).with_name("gerencia.html"), headers={"Cache-Control": "no-store"})

    @r.get("/gerencia/resumen", response_model=Resumen)
    def datos():
        try:
            return resumen(sesion(), diario)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    return r
