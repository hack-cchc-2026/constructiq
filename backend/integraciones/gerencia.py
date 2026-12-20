"""Vista de gerencia: el estado de la obra en una pantalla, sin tener que interpretarlo.

    GET /terreno/gerencia           panel para computador (gerencia.html), se actualiza solo
    GET /terreno/gerencia/resumen   lo que muestra el panel, en JSON
    GET /terreno/gerencia/static/…  visor 3D (static/visor3d.js) y Three.js vendorizado, sin CDN

Bloques, de arriba hacia abajo:
1. Estado del programa: adelantado, al día o atrasado frente al plan base (la versión 1, que es
   la ``original_schedule`` de la primera propuesta aprobada).
2. Visor de la obra: cada piso terminado, en curso, pendiente o atrasado. La demo no registra
   avance real: se usa el avance programado a la fecha (reloj de abastecimiento) y se rotula así.
   Si el motor ya congeló el avance al corte de una propuesta y abastecimiento es la simulación
   (``auto_avance``), se rotula «Avance simulado a la fecha»: tampoco es avance real.
3. Principales riesgos de desviación: los lotes con más impacto y su holgura
   (``Integracion.sensibilidad``): hasta cuándo pueden llegar sin mover el término.
4. Principales desviaciones: pisos que terminan después que en el plan base, con la causa (el
   imprevisto de cada aprobación que los movió).
5. Propuestas de acción: alternativas del motor por decidir, gestiones de abastecimiento para los
   lotes en riesgo (``logistica.informe``) y decisiones aprobadas, con impacto, costo y quién aprueba.
6. Presupuesto: base contra costo estimado vigente. Base de la obra: ``budget.limit_clp`` del
   proyecto; materiales del alcance logístico: ``presupuesto`` de abastecimiento (UF del Anexo AB).
   Lo que falta queda "Sin dato": costo diario (``CONSTRUCTIQ_COSTO_DIARIO_CLP``) y valor de la UF
   (``CONSTRUCTIQ_VALOR_UF_CLP``) son supuestos que el equipo puede declarar.
Y al final, el caso real de referencia con la salvedad de la calibración.

Todo se lee de la sesión y de abastecimiento sin modificarlos (salvo ``Integracion.conciliar``,
que alinea abastecimiento con el programa vigente igual que los endpoints de abastecimiento).
Lectura sin identidad, como los paneles de abastecimiento en modo demo.
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
from pathlib import Path
from typing import Callable, Literal, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from backend.abastecimiento.logistica import informe
from backend.abastecimiento.presupuesto import presupuesto, presupuesto_parcial
from constructiq.domain.models import ActivityStatus, ApprovalStatus

from .msproject import fecha_termino, plan_aprobado
from .nombres import presentar
from .textos import clp, con_resumen_chat, horas_en_dias, numero

RAIZ = Path(__file__).resolve().parents[2]
CASO_BASE = RAIZ / "data" / "caso_base.json"
CALIBRACION = RAIZ / "docs" / "motor" / "calibracion_pisos.json"
ESTATICO = Path(__file__).with_name("static")
ESTATICOS = ("visor3d.js", "vendor/three/three.module.min.js", "vendor/three/three.core.min.js")
ENV_COSTO_DIARIO = "CONSTRUCTIQ_COSTO_DIARIO_CLP"
ENV_VALOR_UF = "CONSTRUCTIQ_VALOR_UF_CLP"
DESVIO_ROJO_DIAS = 7          # estado: ámbar hasta una semana de atraso, rojo sobre una semana
HOLGURA_AMBAR_DIAS = 2        # riesgo: con 2 días o menos de holgura el lote queda en ámbar
PRESUPUESTO_ROJO_PCT = 5      # presupuesto: rojo sobre 5 % de desviación
MAX_RIESGOS = 5
CANDIDATOS_PROXIMOS = 6       # próximas entregas que se evalúan (la holgura toma ~1 s por lote)
MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
         "octubre", "noviembre", "diciembre")

Semaforo = Literal["verde", "ambar", "rojo", "gris"]
EstadoPiso = Literal["terminado", "en_curso", "pendiente", "atrasado"]


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------- modelos de respuesta
class Estado(_Base):
    semaforo: Semaforo
    titular: str = Field(description="«Atrasado 7 días», «Adelantado 2 días» o «Al día»")
    dias: float = Field(description="Término vigente menos término del plan base (+ es atraso)")
    termino_vigente: date
    termino_base: date
    pendiente_dias: Optional[float] = Field(
        None, description="Atraso adicional del término si no se decide la propuesta abierta")


class PisoVisor(_Base):
    piso: int
    estado: EstadoPiso
    avance_pct: float
    inicio: datetime
    fin: datetime
    inicio_base: datetime = Field(description="Inicio del piso en el plan base (fechas planificadas)")
    fin_base: datetime
    atraso_dias: float = Field(description="Fin del piso frente al plan base (+ es atraso)")
    actividad: Optional[str] = Field(
        None, description="Partida en curso al día de la obra o, si no hay, la próxima (código; la respuesta "
                          "la trae con el nombre amigable). Vacío si el piso terminó")
    en_riesgo: bool = Field(description="Tiene un lote en riesgo de abastecimiento")
    afectado: bool = Field(description="Piso del lote que motivó una propuesta (abierta o aprobada) o "
                                       "con un lote en riesgo: se resalta en el visor")
    imprevisto_abierto: bool = Field(
        False, description="Imprevisto sin resolver en el piso: lote de una propuesta abierta o lote en riesgo. "
                           "Al aprobar, un piso que no queda atrasado deja de estarlo (el visor 3D lo muestra)")


class Visor(_Base):
    pisos: list[PisoVisor]
    total_pisos: int
    pisos_terminados: int
    avance_pct: float
    tipo_avance: Literal["programado", "simulado", "real"]
    rotulo: str


class Riesgo(_Base):
    lote: str
    lote_nombre: Optional[str] = Field(None, description="Nombre amigable del lote (solo presentación)")
    material: str
    piso: Optional[int] = None
    semaforo: Semaforo
    en_riesgo: bool
    fecha_necesaria: date
    disponible: Optional[date] = None
    holgura_dias: Optional[int] = None
    fecha_limite: Optional[date] = None
    impacto_dias: Optional[float] = Field(None, description="Cuánto mueve el término con la llegada estimada")
    texto: str


class Desviacion(_Base):
    piso: int
    dias: float
    fin_base: datetime
    fin_vigente: datetime
    causas: list[str]


class Opcion(_Base):
    nombre: str
    dias: Optional[float] = Field(None, description="Atraso del término respecto del programa vigente")
    costo_clp: Optional[int] = Field(None, description="Costo extra (prima del motor)")
    costo_texto: str = Field("", description="Costo total, el mismo texto del chat (textos.costo_opcion): "
                                             "«$0 extra», «≈ $6,0 M por atraso», «costo extra sin dato»…")
    recomendada: bool = False


class Accion(_Base):
    tipo: Literal["replanificacion", "abastecimiento"]
    estado: Literal["pendiente_de_decision", "sugerida", "aprobada"]
    titulo: str
    detalle: str = ""
    referencia: Optional[str] = Field(None, description="Propuesta o lote al que responde")
    impacto_dias: Optional[float] = None
    impacto_texto: str = ""
    costo_clp: Optional[int] = None
    costo_texto: str = ""
    aprueba: str
    responsable: Optional[str] = None
    opciones: list[Opcion] = Field(default_factory=list)
    estimacion_gg: Optional[dict] = None


class Presupuesto(_Base):
    semaforo: Semaforo
    base_clp: Optional[int] = Field(None, description="Presupuesto base de la obra en pesos")
    base_fuente: str
    referencia: Optional[dict] = None
    materiales_base_uf: Optional[str] = None
    materiales_en_riesgo_uf: Optional[str] = None
    materiales_fuente: Optional[str] = None
    cambios_aprobados_clp: int
    atraso_clp: Optional[int] = Field(None, description="Atraso valorizado (días × costo diario)")
    desviacion_clp: Optional[int] = None
    desviacion_pct: Optional[float] = None
    vigente_clp: Optional[int] = None
    notas: list[str] = Field(default_factory=list)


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
    estado: Estado
    visor: Visor
    riesgos: list[Riesgo]
    desviaciones: list[Desviacion]
    acciones: list[Accion]
    presupuesto: Presupuesto
    caso_real: Optional[CasoReal] = None


# ---------------------------------------------------------------------- utilidades
def _dias(horas: float) -> float:
    d = round(horas / 24, 1)
    return int(d) if d == int(d) else d


def _texto_dias(d: float) -> str:
    d = abs(d)
    return f"{d:g} {'día' if d == 1 else 'días'}".replace(".", ",")


def fecha_larga(d: date) -> str:
    return f"{d.day} de {MESES[d.month - 1]}"


def _entero_env(nombre: str) -> Optional[int]:
    valor = os.getenv(nombre, "").strip().replace(".", "").replace("_", "")
    if not valor:
        return None
    if not valor.isdigit() or int(valor) <= 0:
        raise ValueError(f"{nombre} debe ser un monto entero en pesos mayor que cero: {valor!r}")
    return int(valor)


def costo_diario_desde_entorno() -> Optional[int]:
    """``CONSTRUCTIQ_COSTO_DIARIO_CLP``: costo diario evitable de la obra, en pesos (supuesto del equipo)."""
    return _entero_env(ENV_COSTO_DIARIO)


def valor_uf_desde_entorno() -> Optional[int]:
    """``CONSTRUCTIQ_VALOR_UF_CLP``: pesos por UF para convertir el presupuesto de materiales."""
    return _entero_env(ENV_VALOR_UF)


def _rangos(proyecto, programa) -> dict[int, tuple[int, int]]:
    """Piso -> (inicio_h, fin_h) del programa."""
    tramos, salida = programa.by_id(), {}
    for a in proyecto.activities:
        s = tramos.get(a.id)
        if a.floor is None or s is None:
            continue
        a0, b0 = salida.get(a.floor, (s.start_h, s.end_h))
        salida[a.floor] = (min(a0, s.start_h), max(b0, s.end_h))
    return dict(sorted(salida.items()))


def _hora_de(proyecto, dia: date) -> int:
    """Horas desde el inicio del proyecto hasta las 00:00 de ``dia`` (0 si es antes del inicio)."""
    inicio = datetime.combine(dia, time.min, tzinfo=proyecto.start.tzinfo)
    return max(0, int((inicio - proyecto.start).total_seconds() // 3600))


def _piso_lote(lote: Optional[str]) -> Optional[int]:
    """Piso de un lote por su código (``HO-P6`` -> 6)."""
    cola = (lote or "").rsplit("P", 1)[-1]
    return int(cola) if cola.isdigit() else None


def _actividad(tramos: list, ahora: int, real: bool) -> Optional[str]:
    """Partida en curso a la hora ``ahora`` (la que empezó primero) o, si no hay, la próxima por empezar."""
    if real:
        abiertas = [(s.start_h, a.id) for a, s in tramos
                    if a.status not in (ActivityStatus.COMPLETED, ActivityStatus.PLANNED)]
    else:
        abiertas = [(s.start_h, a.id) for a, s in tramos if s.start_h <= ahora < s.end_h]
    if not abiertas:
        abiertas = [(s.start_h, a.id) for a, s in tramos if s.start_h >= ahora
                    and (not real or a.status == ActivityStatus.PLANNED)]
    return min(abiertas)[1] if abiertas else None


def texto_recuperacion(propuesta, alternativa) -> str:
    """Lo que logró una reprogramación aprobada frente al atraso que dejaba no decidir.

    «Recupera los 7 días: el término no se mueve», «Recupera 1 de 7 días (término +6 días)».
    """
    queda = _dias(alternativa.makespan_h - propuesta.baseline_makespan_h)
    sin = _dias(max(0, propuesta.passive_makespan_h - propuesta.baseline_makespan_h))
    if sin <= 0:
        return ("El término no se mueve" if queda == 0 else
                f"Término {'+' if queda > 0 else '−'}{_texto_dias(queda)} frente al programa de entonces")
    if queda <= 0:
        todo = "el día" if sin == 1 else f"los {_texto_dias(sin)}"
        return (f"Recupera {todo}: el término no se mueve" if queda == 0 else
                f"Recupera {todo} y adelanta el término {_texto_dias(queda)}")
    recupera = _dias(max(0, sin - queda) * 24)
    if recupera <= 0:
        return f"No recupera el atraso: término +{_texto_dias(queda)}"
    return f"Recupera {recupera:g} de {_texto_dias(sin)} (término +{_texto_dias(queda)})".replace(".", ",")


def _causa(propuesta, respuesta) -> str:
    if respuesta is not None:
        return respuesta.resumen
    linea = next((l for l in propuesta.summary.splitlines()
                  if l.strip() and not l.startswith("Contingencias")), "")
    return linea or "Imprevisto reportado en terreno"


# ---------------------------------------------------------------------- caso real
@lru_cache(maxsize=1)
def caso_real() -> Optional[CasoReal]:
    try:
        caso = json.loads(CASO_BASE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    real, rend = caso["resultado_real"], caso["rendimientos"]
    motor, medidos = None, None
    try:
        calibracion = json.loads(CALIBRACION.read_text(encoding="utf-8"))
        # La configuración de cuadrillas cuyo ritmo medido coincide con el real.
        motor = next((r for r in calibracion["resultados"]
                      if abs(r["pisos_por_mes"] - rend["real"]["pisos_por_mes"]) < 0.005), None)
        medidos = calibracion.get("pisos")
    except (OSError, ValueError, KeyError):
        pass
    return CasoReal(
        obra=caso["fuente_general"].split(".")[0],
        plazo_planificado_meses=real["plazo_contractual_meses"], plazo_real_meses=real["plazo_real_meses"],
        rendimiento_proyectado_pisos_mes=rend["proyectado"]["pisos_por_mes"],
        rendimiento_real_pisos_mes=rend["real"]["pisos_por_mes"],
        motor_pisos_mes=motor["pisos_por_mes"] if motor else None,
        motor_cuadrillas=motor["config"] if motor else None,
        motor_pisos_medidos=medidos if motor else None,
        nota=("Con 2 cuadrillas de enfierradura y 2 de moldaje, el motor da el mismo ritmo que la obra "
              "real. Es una coincidencia que falta validar con los mentores, no un ajuste fino. La demo "
              "usa 1 cuadrilla por especialidad."
              if motor else "Sin medición de calibración disponible."),
        fuente=f"{real['fuente']} y {rend['real']['fuente']}; calibración del motor (docs/motor)")


# ---------------------------------------------------------------------- bloques
def _riesgo(fila: dict, curva: Optional[dict]) -> Riesgo:
    base = dict(lote=fila["id"], material=fila["material"], piso=_piso_lote(fila["id"]),
                en_riesgo=fila["en_riesgo"], fecha_necesaria=fila["fecha_necesaria"],
                disponible=fila["fecha_disponible_estimada"])
    if curva is None:
        return Riesgo(**base, semaforo="ambar" if fila["en_riesgo"] else "gris",
                      texto=f"{fila['id']}: sin margen calculado (no le quedan partidas pendientes)")
    impacto = curva["impacto_actual_h"]
    impacto_dias = None if impacto is None else _dias(impacto)
    limite, holgura = curva["fecha_limite_sin_impacto"], curva["holgura_dias"]
    lote = fila["id"]
    if impacto:
        semaforo = "rojo"
        texto = f"{lote} ya mueve el término {_texto_dias(impacto_dias)}"
        if limite:
            texto += f": tenía que llegar a más tardar el {fecha_larga(limite)}"
    elif limite is None:
        semaforo, texto = "ambar", f"{lote} no tiene margen: cualquier atraso mueve el término"
    elif holgura == 0:
        semaforo = "ambar"
        texto = f"{lote} no tiene margen: tiene que llegar a más tardar el {fecha_larga(limite)}"
    else:
        semaforo = "ambar" if fila["en_riesgo"] or holgura <= HOLGURA_AMBAR_DIAS else "verde"
        texto = f"{lote} puede atrasarse hasta el {fecha_larga(limite)} sin mover el término"
    return Riesgo(**base, semaforo=semaforo, holgura_dias=holgura, fecha_limite=limite,
                  impacto_dias=impacto_dias, texto=texto)


def _orden_riesgo(r: Riesgo):
    return (-(r.impacto_dias or 0), not r.en_riesgo, r.holgura_dias if r.holgura_dias is not None else -1,
            r.fecha_necesaria, r.lote)


def _presupuesto(proyecto, svc, primas: int, dias: float, diario: Optional[int],
                 valor_uf: Optional[int], pisos_demo=None) -> Presupuesto:
    materiales = presupuesto(svc, {}, pisos=pisos_demo)
    notas = []
    base_uf = materiales["base_uf"]
    ref = None
    if pisos_demo and proyecto.budget.limit_clp is None:
        escenario = svc.escenario_ahorro
        tasa = Decimal(valor_uf) if valor_uf else escenario.uf_base_clp
        ref = presupuesto_parcial(svc, materiales, pisos_demo, tasa)
    if ref:
        base_clp = ref["total_clp"]
        origen = "configurada" if valor_uf else "del contrato"
        base_fuente = f"Obra gruesa parcial · {pisos_demo} pisos · {numero(ref['total_uf'], 2)} UF"
        notas.extend([f"Valor de la UF {origen}: ${numero(tasa, 2)}. Precios del Anexo AB, p. 132. "
                      "Moldajes estimados por piso.",
                      "Excluye fundaciones, escaleras, terminaciones, gastos generales, utilidad e IVA. "
                      "El costo extra de cada opción es una estimación de la simulación."])
        if diario is None:
            diario = escenario.diario_en_pesos(tasa)
            notas.append(f"Cada día de atraso se valoriza en {clp(round(diario))} "
                         f"(supuesto: {numero(escenario.evitable_pct, 4)} % de los gastos generales evitables).")
    elif proyecto.budget.limit_clp is not None:
        base_clp, base_fuente = proyecto.budget.limit_clp, "Presupuesto de la obra"
    elif pisos_demo:
        base_clp, base_fuente = None, "Sin referencia completa para los pisos seleccionados"
        notas.append("Revisar lotes, cantidades y precios de las seis partidas antes de valorizar.")
    elif base_uf is not None and valor_uf:
        base_clp = round(Decimal(base_uf) * valor_uf)
        base_fuente = f"Materiales de acero y hormigón a ${valor_uf:,} por UF (supuesto)".replace(",", ".")
    else:
        base_clp, base_fuente = None, "Sin dato: el proyecto no trae presupuesto base en pesos"
        if base_uf is not None:
            notas.append("Los materiales de acero y hormigón están en UF de 2012 (Anexo AB); sin valor UF "
                         "no se suman a los pesos de los cambios")
    if dias > 0:
        atraso = (int((Decimal(str(dias)) * diario).to_integral_value(rounding=ROUND_HALF_UP))
                  if diario is not None else None)
        if atraso is None:
            notas.append(f"Falta el costo diario de la obra para valorizar {_texto_dias(float(dias))} de atraso")
    else:
        atraso = 0
    desviacion = None if atraso is None else primas + atraso
    pct = None if desviacion is None or not base_clp else round(100 * desviacion / base_clp, 1)
    if desviacion is None:
        semaforo = "gris"
    elif desviacion == 0:
        semaforo = "verde"
    else:
        semaforo = "rojo" if pct is not None and pct > PRESUPUESTO_ROJO_PCT else "ambar"
    return Presupuesto(
        semaforo=semaforo, base_clp=base_clp, base_fuente=base_fuente, referencia=ref, materiales_base_uf=base_uf,
        materiales_en_riesgo_uf=materiales["en_riesgo_uf"], materiales_fuente=materiales["fuente"],
        cambios_aprobados_clp=primas, atraso_clp=atraso, desviacion_clp=desviacion, desviacion_pct=pct,
        vigente_clp=None if base_clp is None or desviacion is None else base_clp + desviacion,
        notas=notas + list(materiales["supuestos"]))


# ---------------------------------------------------------------------- resumen
def resumen(sesion, costo_diario_clp: Optional[int] = None, valor_uf_clp: Optional[int] = None,
            *, presupuesto_demo=False) -> Resumen:
    plan = plan_aprobado(sesion)  # ValueError si no hay programa vigente
    motor, svc, integracion = sesion.motor, sesion.svc, sesion.integracion
    with motor.lock:
        historia = list(motor.history)
        propuestas = dict(motor.proposals)
    proyecto, programa = plan.proyecto, plan.programa
    t0 = proyecto.start
    en = lambda h: t0 + timedelta(hours=h)  # noqa: E731
    respuestas = {r.propuesta_id: r for _, r in list(sesion.mensajes.values()) if r.propuesta_id}
    aprueba = ", ".join(sesion.config.remitentes.values()) + ", desde el chat"

    # Aprobaciones en orden: propuesta, alternativa aprobada y su programa
    aprobaciones = []
    for h in historia:
        if h.get("action") != "approve":
            continue
        p = propuestas.get(h["proposal"])
        alt = next((a for a in p.alternatives if a.id == h["alternative"]), None) if p else None
        aprobaciones.append((h, p, alt))
    primas = sum(alt.cost_clp for _, _, alt in aprobaciones if alt)
    base = aprobaciones[0][1].original_schedule if aprobaciones and aprobaciones[0][1] else programa
    abiertas = [p for p in propuestas.values() if p.status == ApprovalStatus.PROPOSED]

    # 1. Estado del programa
    dias = _dias(programa.makespan_h - base.makespan_h)
    pendiente = max((_dias(max(0, p.passive_makespan_h - p.baseline_makespan_h)) for p in abiertas), default=None)
    titular = (f"Atrasado {_texto_dias(dias)}" if dias > 0 else
               f"Adelantado {_texto_dias(dias)}" if dias < 0 else "Al día")
    estado = Estado(semaforo="verde" if dias <= 0 else ("rojo" if dias > DESVIO_ROJO_DIAS else "ambar"),
                    titular=titular, dias=dias, termino_vigente=fecha_termino(proyecto, programa.makespan_h),
                    termino_base=fecha_termino(proyecto, base.makespan_h), pendiente_dias=pendiente or None)

    # 3. Riesgos (y datos de abastecimiento para el visor, acciones y presupuesto)
    with svc.lock:
        integracion.conciliar()
        hoy = svc.hoy
        filas = [f for f in svc.resumen_lotes() if f["estado"] != "liberado"]
        en_riesgo = [f for f in filas if f["en_riesgo"]]
        proximas = sorted((f for f in filas if not f["en_riesgo"] and f["fecha_necesaria"] >= hoy),
                          key=lambda f: f["fecha_necesaria"])[:CANDIDATOS_PROXIMOS]
        candidatos = en_riesgo + proximas
        riesgos = sorted((_riesgo(f, integracion.sensibilidad.lote(f["id"])) for f in candidatos),
                         key=_orden_riesgo)
        riesgos = riesgos[:MAX_RIESGOS]
        gestiones = {t["lote"]: t for t in informe(svc)["tareas"]}
        # Los días del encabezado se redondean solo para presentación.
        dias_exactos = Decimal(programa.makespan_h - base.makespan_h) / 24
        presup = _presupuesto(proyecto, svc, primas, dias_exactos, costo_diario_clp
                              if costo_diario_clp is not None else proyecto.budget.daily_avoidable_cost_clp,
                              valor_uf_clp, integracion.caso["demo"]["pisos_tipo"] if presupuesto_demo else None)

    # 2. Visor
    rangos, rangos_base = _rangos(proyecto, programa), _rangos(proyecto, base)
    real = any(a.status != ActivityStatus.PLANNED for a in proyecto.activities)
    # Con la simulación de abastecimiento, el estado de las partidas lo pone el motor al congelar el
    # programa en el corte (reloj de la simulación), no un reporte de terreno.
    simulado = real and getattr(svc, "auto_avance", False)
    ahora = _hora_de(proyecto, hoy)
    pisos_riesgo = {r.piso for r in riesgos if r.en_riesgo and r.piso is not None}
    motivos = [p.id for p in abiertas] + [p.id for _, p, _ in aprobaciones if p is not None]
    afectados = pisos_riesgo | {_piso_lote(respuestas[pid].lote_id) for pid in motivos if pid in respuestas}
    abiertos = pisos_riesgo | {_piso_lote(respuestas[p.id].lote_id) for p in abiertas if p.id in respuestas}
    por_piso: dict[int, list] = {}
    tramos = programa.by_id()
    for a in proyecto.activities:
        if a.floor is not None and a.id in tramos:
            por_piso.setdefault(a.floor, []).append((a, tramos[a.id]))
    pisos, hecho_total, peso_total = [], 0.0, 0.0
    for piso, (ini, fin) in rangos.items():
        hecho = peso = 0.0
        for a, s in por_piso[piso]:
            largo = max(1, s.end_h - s.start_h)
            if real:
                f = 1.0 if a.status == ActivityStatus.COMPLETED else a.progress
            else:
                f = min(max(ahora - s.start_h, 0), largo) / largo
            hecho, peso = hecho + f * largo, peso + largo
        hecho_total, peso_total = hecho_total + hecho, peso_total + peso
        avance = round(100 * hecho / peso, 1) if peso else 0.0
        ini_base, fin_base = rangos_base.get(piso, (ini, fin))
        atraso = _dias(fin - fin_base)
        actividad = _actividad(por_piso[piso], ahora, real)
        if avance >= 100:
            tipo = "terminado"
        elif atraso > 0:
            tipo = "atrasado"
        elif avance > 0:
            tipo = "en_curso"
        else:
            tipo = "pendiente"
        pisos.append(PisoVisor(piso=piso, estado=tipo, avance_pct=avance, inicio=en(ini), fin=en(fin),
                               inicio_base=en(ini_base), fin_base=en(fin_base), atraso_dias=atraso,
                               actividad=None if tipo == "terminado" else actividad,
                               en_riesgo=piso in pisos_riesgo, afectado=piso in afectados,
                               imprevisto_abierto=piso in abiertos))
    visor = Visor(
        pisos=pisos, total_pisos=len(pisos), pisos_terminados=sum(p.avance_pct >= 100 for p in pisos),
        avance_pct=round(100 * hecho_total / peso_total, 1) if peso_total else 0.0,
        tipo_avance="simulado" if simulado else "real" if real else "programado",
        rotulo=(f"Avance simulado al {fecha_larga(hoy)}: la demo no registra avance real en terreno" if simulado else
                "Avance real registrado" if real else
                f"Avance programado al {fecha_larga(hoy)}: la demo no registra avance real"))

    # 4. Desviaciones: pisos que terminan después que en el plan base, con su causa
    causas: dict[int, list[str]] = {}
    for h, p, alt in aprobaciones:
        if p is None or alt is None:
            continue
        antes, despues = _rangos(proyecto, p.original_schedule), _rangos(proyecto, alt.schedule)
        r = respuestas.get(p.id)
        origen = _piso_lote(r.lote_id) if r is not None else None
        decision = f"Aprobado: {alt.label} (versión {h['version']})."
        for piso, (_, fin) in despues.items():
            if piso in antes and fin > antes[piso][1]:
                # El piso del lote lleva la causa completa; los de arriba, el arrastre; los de
                # abajo se mueven porque la reprogramación reordena cuadrillas.
                if origen and piso > origen:
                    texto = f"Arrastre de {r.lote_id}. {decision}"
                elif origen and piso < origen:
                    texto = f"Reprogramación por {r.lote_id}. {decision}"
                else:
                    texto = f"{_causa(p, r)} {decision}"
                causas.setdefault(piso, []).append(texto)
    desviaciones = sorted(
        (Desviacion(piso=p.piso, dias=p.atraso_dias, fin_base=p.fin_base, fin_vigente=p.fin,
                    causas=causas.get(p.piso) or ["Arrastre de pisos anteriores"])
         for p in pisos if p.atraso_dias > 0),
        key=lambda d: (d.piso not in afectados, -d.dias, d.piso))  # primero el piso que originó el atraso

    # 5. Propuestas de acción
    acciones = []
    for p in abiertas:
        r = respuestas.get(p.id)
        # Costo de cada opción: el mismo costo total que el chat (prima + días de atraso × costo diario).
        alts = {a.id: a for a in p.alternatives}
        if r is not None:
            opciones = [Opcion(nombre=o.nombre, dias=o.dias_atraso, costo_clp=o.costo_clp, recomendada=o.recomendada,
                               costo_texto=o.costo_texto or (sesion.costo_alternativa(p, alts[o.alternativa_id])[1]
                                                             if o.alternativa_id in alts else ""))
                        for o in r.alternativas]
        else:
            opciones = [Opcion(nombre=a.label, dias=_dias(max(0, a.makespan_h - p.baseline_makespan_h)),
                               costo_clp=a.cost_clp, costo_texto=sesion.costo_alternativa(p, a)[1],
                               recomendada=a.id == p.recommended_id) for a in p.alternatives if a.approvable]
        visible = (next((o.alternativa_id for o in r.alternativas if o.recomendada), None)
                   if r is not None else p.recommended_id)
        gg = con_resumen_chat(integracion.estimacion_vigente(p.id, visible))  # mismo objeto que el chat
        rec = next((o for o in opciones if o.recomendada), opciones[0] if opciones else None)
        sin = _dias(max(0, p.passive_makespan_h - p.baseline_makespan_h))
        acciones.append(Accion(
            tipo="replanificacion", estado="pendiente_de_decision", referencia=p.id,
            titulo=f"Reprogramar: {rec.nombre}" if rec else "Reprogramar",
            detalle=_causa(p, r), estimacion_gg=gg, impacto_dias=rec.dias if rec else None,
            impacto_texto=("" if rec is None else
                           f"Término +{_texto_dias(rec.dias)}, lo mismo que sin decidir" if rec.dias and rec.dias >= sin else
                           f"Término +{_texto_dias(rec.dias)} (sin decidir: +{_texto_dias(sin)})" if rec.dias else
                           f"Recupera todo el atraso (sin decidir: +{_texto_dias(sin)})"),
            costo_clp=rec.costo_clp if rec else None, costo_texto=rec.costo_texto if rec else "",
            aprueba=aprueba, opciones=opciones))
    for r in riesgos:
        t = gestiones.get(r.lote)
        if t is None or (not r.en_riesgo and r.semaforo == "verde"):
            continue
        acciones.append(Accion(
            tipo="abastecimiento", estado="sugerida", referencia=r.lote,
            titulo=f"{t['accion']}: {r.lote}", detalle=t["dato_pendiente"], responsable=t["responsable"],
            impacto_dias=-r.impacto_dias if r.impacto_dias else None,
            impacto_texto=(f"Evita {_texto_dias(r.impacto_dias)} si llega a más tardar el {fecha_larga(r.fecha_limite)}"
                           if r.impacto_dias and r.fecha_limite else
                           f"Mantiene el término si llega a más tardar el {fecha_larga(r.fecha_limite)}"
                           if r.fecha_limite else "Protege el término"),
            costo_texto="Sin dato", aprueba="Jefe de obra (asigna la gestión en el plan de acción)"))
    for h, p, alt in reversed(aprobaciones[-3:]):
        if alt is None:
            continue
        acciones.append(Accion(
            tipo="replanificacion", estado="aprobada", referencia=h["proposal"],
            titulo=f"{alt.label} (versión {h['version']})", detalle=_causa(p, respuestas.get(p.id)),
            impacto_dias=_dias(alt.makespan_h - p.baseline_makespan_h),
            impacto_texto=texto_recuperacion(p, alt),
            costo_clp=alt.cost_clp, costo_texto=sesion.costo_alternativa(p, alt)[1],
            aprueba=f"Aprobada por {h['user']}"))

    return Resumen(obra=proyecto.name, hoy=hoy, version=plan.version, actualizado=datetime.now(),
                   estado=estado, visor=visor, riesgos=riesgos, desviaciones=desviaciones,
                   acciones=acciones, presupuesto=presup, caso_real=caso_real())


# ---------------------------------------------------------------------- router
def crear_router_gerencia(sesion: Callable, costo_diario_clp: Optional[int] = None,
                          valor_uf_clp: Optional[int] = None, *, presupuesto_demo=False) -> APIRouter:
    """``sesion``: función que devuelve la ``SesionTerreno`` vigente.

    ``costo_diario_clp`` y ``valor_uf_clp``: supuestos del equipo; sin ellos se leen
    ``CONSTRUCTIQ_COSTO_DIARIO_CLP`` y ``CONSTRUCTIQ_VALOR_UF_CLP``, y si faltan se muestra "Sin dato".
    """
    diario = costo_diario_clp if costo_diario_clp is not None else costo_diario_desde_entorno()
    uf = valor_uf_clp if valor_uf_clp is not None else valor_uf_desde_entorno()
    r = APIRouter(prefix="/terreno", tags=["terreno"])

    @r.get("/gerencia", include_in_schema=False)
    def panel():
        return FileResponse(Path(__file__).with_name("gerencia.html"), headers={"Cache-Control": "no-store"})

    @r.get("/gerencia/static/{ruta:path}", include_in_schema=False)
    def estatico(ruta: str):
        # Solo los archivos de la lista (visor 3D y three.js vendorizado): la demo funciona sin internet.
        if ruta not in ESTATICOS:
            raise HTTPException(404, "No existe")
        # media_type explícito: en Windows, mimetypes puede dar text/plain y el navegador no carga el módulo.
        return FileResponse(ESTATICO / ruta, media_type="text/javascript",
                            headers={"Cache-Control": "no-cache"})

    @r.get("/gerencia/resumen", response_model=Resumen)
    def datos():
        try:
            datos = presentar(resumen(sesion(), diario, uf, presupuesto_demo=presupuesto_demo).model_dump())
            # Ninguna duración en horas en la pantalla. ``estimacion_gg`` queda idéntico al del chat (lo
            # exige abastecimiento): lo que se ve de él, resumen_chat y detalle_chat, ya está en días.
            return horas_en_dias(datos, conservar=frozenset({"estimacion_gg"}))
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    return r
