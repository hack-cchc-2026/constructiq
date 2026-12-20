"""Endpoints del canal de terreno.

    POST /terreno/mensaje   mensaje del jefe de obra -> respuesta corta para el chat
    POST /terreno/aprobar   aprobación con un toque (propuesta_id + alternativa_id)
    POST /terreno/ajustar   condiciones del jefe de obra sobre una propuesta («hasta 800 mil»)
    POST /terreno/hipotesis recalcular probando una hipótesis (cuadrilla, proveedor, despacho, turno)
    GET  /terreno/propuesta/{id}/analisis?remitente=…   panel «Ver análisis del agente»
    Voz (voz_api.py): POST /terreno/audio, WS /terreno/voz/vivo y POST /terreno/voz/hablar

Para sumarlo a otra app con una Integracion existente:
    app.include_router(crear_router(lambda: SesionTerreno(integracion)))   # una sesión fija

Demo local (caso base, programa verificado del motor, sesión que se puede reiniciar):
    python -m uvicorn backend.integraciones.api:crear_app_demo --factory --port 8732
    GET  /                         portada: chat del jefe de obra y vista de gerencia
    GET  /terreno/chat             chat web para el celular
    GET  /terreno/plan/gantt, /terreno/propuesta/{id}/gantt   mini Gantt del chat (gantt.py)
    POST /terreno/demo/reiniciar   deja la sesión limpia, sin novedades ni riesgos abiertos
El reloj de abastecimiento parte el 2027-07-01 (``CONSTRUCTIQ_DEMO_FECHA``) y el reinicio vuelve a esa fecha.
Los tiempos de cálculo se ajustan con CONSTRUCTIQ_TERRENO_TIEMPO_S, _CP_S e _HIPOTESIS_S (config.py).
"""
from __future__ import annotations

import copy
import os
from datetime import date
from functools import lru_cache
from pathlib import Path
from threading import Thread
from typing import Callable, Literal, Optional, Union

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict

from .analisis import Analisis
from .canal import (Conflicto, NoAutorizado, RespuestaAprobacion, RespuestaChat, SesionTerreno,
                    SolicitudAjuste, SolicitudAmpliado, SolicitudAprobacion, SolicitudHipotesis)
from .config import ConfigCalculo, ConfigTerreno
from .gantt import crear_router_gantt
from .gerencia import costo_diario_desde_entorno, crear_router_gerencia, valor_uf_desde_entorno
from .msproject import crear_router_msproject
from .nombres import presentar, presentar_chat
from .reporte import MensajeTerreno
from .textos import parrafo_ahorro
from .extractor_llm import extractor_desde_entorno
from .voz import (ConfigVoz, Locutor, Transcriptor, locutor_por_defecto, precargar_todo,
                  transcriptor_parcial_por_defecto, transcriptor_por_defecto)
from .voz_api import crear_router_voz


def crear_router(sesion: Callable[[], SesionTerreno], costo_diario_clp: Optional[int] = None,
                 transcriptor: Callable[[], Transcriptor] = transcriptor_por_defecto,
                 transcriptor_parcial: Callable[[], Optional[Transcriptor]] = transcriptor_parcial_por_defecto,
                 locutor: Callable[[], Locutor] = locutor_por_defecto) -> APIRouter:
    """``sesion``: función que devuelve la sesión vigente (permite reiniciarla en la demo).

    ``costo_diario_clp``: costo diario del atraso para el panel; sin él se lee ``CONSTRUCTIQ_COSTO_DIARIO_CLP``.

    ``transcriptor``, ``transcriptor_parcial`` y ``locutor``: la voz (voz.py). Por defecto, Whisper y
    Kokoro locales, cargados al primer uso.
    """
    r = APIRouter(prefix="/terreno", tags=["terreno"])

    def atender(llamada, traducir=presentar_chat):
        """Llama y traduce los códigos a nombres amigables al responder (solo presentación)."""
        try:
            return traducir(llamada().model_dump())
        except NoAutorizado as error:
            raise HTTPException(403, str(error)) from error
        except Conflicto as error:
            raise HTTPException(409, str(error)) from error

    @r.post("/mensaje", response_model=RespuestaChat)
    def mensaje(m: MensajeTerreno):
        try:
            actual = sesion()
            respuesta = actual.recibir(m)
            if respuesta.estado == "propuesta":
                # La respuesta base se conserva sin montos. Un reintento vuelve a comprobar la vigencia.
                visible = next((o.alternativa_id for o in respuesta.alternativas if o.recomendada), None)
                gg = actual.integracion.estimacion_vigente(respuesta.propuesta_id, visible)
                if gg is not None:  # el párrafo corto del chat; el detalle en UF va en el panel
                    gg = dict(gg, resumen_chat=parrafo_ahorro(gg))
                respuesta = respuesta.model_copy(update={"estimacion_gg": gg})
            return presentar_chat(respuesta.model_dump())
        except NoAutorizado as error:
            raise HTTPException(403, str(error)) from error
        except Conflicto as error:
            raise HTTPException(409, str(error)) from error

    @r.post("/analisis_ampliado", response_model=RespuestaChat)
    def analisis_ampliado(s: SolicitudAmpliado):
        """Modo exhaustivo a pedido: devuelve una propuesta nueva vinculada (mejora_de); no reemplaza."""
        return atender(lambda: sesion().analisis_ampliado(s))

    @r.post("/aprobar", response_model=RespuestaAprobacion)
    def aprobar(s: SolicitudAprobacion):
        try:
            return presentar(sesion().aprobar(s).model_dump())
        except NoAutorizado as error:
            raise HTTPException(403, str(error)) from error
        except Conflicto as error:
            raise HTTPException(409, str(error)) from error

    @r.post("/ajustar", response_model=RespuestaChat)
    def ajustar(s: SolicitudAjuste):
        return atender(lambda: sesion().ajustar(s))

    @r.post("/hipotesis", response_model=RespuestaChat)
    def hipotesis(s: SolicitudHipotesis):
        return atender(lambda: sesion().hipotesis(s))

    @r.get("/propuesta/{propuesta_id}/analisis", response_model=Analisis)
    def analisis(propuesta_id: str, remitente: str):
        diario = costo_diario_clp if costo_diario_clp is not None else costo_diario_desde_entorno()
        return atender(lambda: sesion().analisis(propuesta_id, remitente, diario), presentar)

    r.include_router(crear_router_voz(lambda remitente: sesion().config.autorizado(remitente),
                                      transcriptor, transcriptor_parcial, locutor))
    return r


# ---------------------------------------------------------------------- demo
ENV_DEMO_FECHA = "CONSTRUCTIQ_DEMO_FECHA"
# Caso de 12 pisos: los primeros pisos ya avanzan (la torre de gerencia no parte gris) y HO-P6,
# comprometido para el 6 de agosto, todavía no llega, así que la frase de la demo sigue sirviendo.
FECHA_DEMO = date(2027, 7, 1)
PORTADA = Path(__file__).with_name("portada.html")


def fecha_demo_desde_entorno(pisos: Optional[int] = None) -> Optional[date]:
    """Fecha con que parte el reloj de abastecimiento de la demo.

    ``CONSTRUCTIQ_DEMO_FECHA``: una fecha ISO (2027-07-01) o ``inicio`` para partir con el reloj del caso
    (1 de marzo). Sin la variable, ``FECHA_DEMO`` para el caso de 12 pisos; con otro número de pisos
    las fechas de entrega son otras, así que parte con el reloj del caso.
    """
    valor = os.getenv(ENV_DEMO_FECHA, "").strip()
    if valor.lower() == "inicio":
        return None
    if valor:
        try:
            return date.fromisoformat(valor)
        except ValueError as error:
            raise ValueError(f"{ENV_DEMO_FECHA} debe ser una fecha AAAA-MM-DD o «inicio»: {valor!r}") from error
    return FECHA_DEMO if pisos is None else None


@lru_cache(maxsize=4)
def _programa_base(pisos: Optional[int], cfg_clave: tuple, baseline_s: float):
    """Caso base y programa verificado del motor. Se calcula una vez por proceso."""
    from constructiq.adapters.caso_base_adapter import build_from_caso_base
    from constructiq.storage.service import ReplanningService
    from backend.abastecimiento.caso import cargar

    caso = cargar()
    if pisos:
        caso["demo"]["pisos_tipo"] = pisos
    proyecto, _, _ = build_from_caso_base(caso)
    motor = ReplanningService(proyecto, _cfg(cfg_clave))
    programa = motor.generate_baseline(time_s=baseline_s)
    return caso, proyecto, programa


def _cfg(clave: tuple):
    from constructiq.planning.replanning import EngineConfig
    return EngineConfig(**dict(clave))


def _corte_demo(svc) -> None:
    """Corte de bodega simulado del día: 0 kg, todo el acero llega por despacho.

    Abastecimiento no propone un atraso de acero sin inventario del día (P0), y la demo no tiene
    bodega real. Declarar 0 kg con referencia simulada mantiene el supuesto anterior a la vista.
    """
    from backend.abastecimiento.inventario import Corte
    svc.inventario.registrar(svc, Corte(version_base=len(svc.inventario.historial), fecha=svc.hoy,
                                        fisico_kg=0, certificado_kg=0, reservas_kg={},
                                        evidencia_bodega="SIM-BOD-DEMO"))


def nueva_sesion(pisos: Optional[int] = None, fecha: Optional[date] = None,
                 config: Optional[ConfigTerreno] = None, motor_cfg: Optional[dict] = None,
                 baseline_s: float = 10, time_budget_s: float = 30) -> SesionTerreno:
    """Sesión limpia sobre el caso base: programa aprobado, lotes desde el programa y sin novedades.

    ``fecha`` avanza el reloj de abastecimiento (las entregas anteriores llegan según lo programado).
    """
    from constructiq.storage.service import ReplanningService
    from backend.abastecimiento.ahorro import EscenarioAhorro
    from backend.abastecimiento.integracion import Integracion, desde_programa

    clave = tuple(sorted((motor_cfg or {}).items()))
    caso, proyecto, programa = _programa_base(pisos, clave, baseline_s)
    caso = copy.deepcopy(caso)
    motor = ReplanningService(proyecto.model_copy(deep=True), _cfg(clave))
    motor.ws.approved = programa.model_copy(deep=True)
    svc = desde_programa(motor.ws, caso)
    if fecha is not None:
        if fecha < svc.hoy:
            raise ValueError(f"La sesión parte el {svc.hoy}: la fecha no puede ser anterior")
        svc.avanzar_hasta(fecha)
    _corte_demo(svc)
    diario = costo_diario_desde_entorno()
    svc.escenario_ahorro = EscenarioAhorro.desde_entorno(
        valor_uf=valor_uf_desde_entorno(),
        diario=diario if diario is not None else proyecto.budget.daily_avoidable_cost_clp)
    return SesionTerreno(Integracion(motor, svc, caso), config, time_budget_s=time_budget_s,
                         extractor=extractor_desde_entorno(svc))


class Reinicio(BaseModel):
    """Sin ``fecha``, el reinicio vuelve a la fecha con que partió la demo; ``null`` es el inicio del caso."""
    model_config = ConfigDict(extra="forbid")
    fecha: Optional[date] = None


def crear_app_demo(pisos: Optional[int] = None, motor_cfg: Optional[dict] = None,
                   baseline_s: float = 10, time_budget_s: Optional[float] = None,
                   fecha: Union[date, None, Literal["entorno"]] = "entorno") -> FastAPI:
    """Sin argumentos, los tiempos de cálculo salen de ``ConfigCalculo.desde_entorno()``.

    ``fecha``: con qué día parte el reloj de abastecimiento, y al que vuelve «Reiniciar». Por defecto,
    ``fecha_demo_desde_entorno(pisos)``; ``None`` parte con el reloj del caso.
    """
    calculo = ConfigCalculo.desde_entorno()
    motor_cfg = calculo.motor_cfg() if motor_cfg is None else motor_cfg
    time_budget_s = calculo.time_budget_s if time_budget_s is None else time_budget_s
    fecha_inicial = fecha_demo_desde_entorno(pisos) if fecha == "entorno" else fecha
    opciones = dict(pisos=pisos, motor_cfg=motor_cfg, baseline_s=baseline_s, time_budget_s=time_budget_s)
    estado = {"sesion": nueva_sesion(fecha=fecha_inicial, **opciones)}
    if ConfigVoz.desde_entorno().precargar:  # ~10 s en CPU; en segundo plano para no atrasar el inicio
        Thread(target=precargar_todo, name="precarga-voz", daemon=True).start()
    app = FastAPI(title="ConstructIQ · Canal de terreno (demo)")
    app.state.sesion = lambda: estado["sesion"]  # sesión vigente (pruebas y herramientas de la demo)
    app.include_router(crear_router(lambda: estado["sesion"]))
    app.include_router(crear_router_msproject(lambda: estado["sesion"]))
    app.include_router(crear_router_gantt(lambda: estado["sesion"]))
    app.include_router(crear_router_gerencia(lambda: estado["sesion"], presupuesto_demo=True))

    @app.post("/terreno/demo/reiniciar", tags=["terreno"])
    def reiniciar(body: Optional[Reinicio] = None):
        try:
            pedida = body is not None and "fecha" in body.model_fields_set
            estado["sesion"] = nueva_sesion(fecha=body.fecha if pedida else fecha_inicial, **opciones)
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        svc = estado["sesion"].svc
        return dict(hoy=svc.hoy, lotes=svc.resumen_lotes())

    @app.get("/abastecimiento/propuestas/{propuesta_id}/comparacion")
    def comparar(propuesta_id: str):
        try:
            return estado["sesion"].integracion.comparar(propuesta_id)
        except KeyError as error:
            raise HTTPException(404, "Propuesta desconocida") from error

    @app.get("/", include_in_schema=False)
    def portada():
        return FileResponse(PORTADA, headers={"Cache-Control": "no-store"})

    @app.get("/terreno/chat", include_in_schema=False)
    def chat():
        return FileResponse(Path(__file__).with_name("chat.html"), headers={"Cache-Control": "no-store"})

    @app.get("/terreno/demo/lotes", tags=["terreno"])
    def lotes():
        svc = estado["sesion"].svc
        with svc.lock:
            return dict(hoy=svc.hoy, lotes=svc.resumen_lotes())

    return app
