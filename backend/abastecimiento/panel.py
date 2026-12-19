"""Panel local y consulta del mismo puerto que usa el orquestador."""
from pathlib import Path
from os import getenv
from datetime import datetime, time
from math import ceil

from fastapi.responses import FileResponse

from .api import crear_app
from .logistica import simular


def montar_panel(app, svc, workspace=None):
    if workspace is not None:
        from .puerto import conectar
        conectar(workspace, svc)

    @app.get("/acciones", include_in_schema=False)
    def jornada():
        return FileResponse(Path(__file__).with_name("acciones.html"),
                            headers={"Cache-Control": "no-store"})

    @app.get("/", include_in_schema=False)
    def panel():
        return FileResponse(Path(__file__).with_name("inventario.html"),
                            headers={"Cache-Control": "no-store"})

    @app.get("/abastecimiento/consulta", operation_id="consultar_cobertura_acero")
    def consulta():
        """Leer cobertura, déficit y evidencias del corte vigente sin consumir stock."""
        with svc.lock:
            if workspace is None:
                return dict(estado_bodega="local", cobertura_bodega=svc.inventario.informe(svc))
            if workspace.logistics is None:
                conectar(workspace, svc)
            inicio_dia = datetime.combine(svc.hoy, time.min, tzinfo=workspace.project.start.tzinfo)
            hora = max(workspace.project.status_h, ceil((inicio_dia-workspace.project.start).total_seconds()/3600))
            return workspace.logi().material_stock("acero", hora)

    return app


def crear_demo():
    svc = simular("alertas")
    from .inventario import Corte
    svc.inventario.registrar(svc, Corte(version_base=0, fecha=svc.hoy, fisico_kg=38000,
        certificado_kg=35000, reservas_kg={"AC-P7": 12000},
        evidencia_bodega="SIM-BOD-01", evidencia_calidad="SIM-CAL-01"))
    workspace = None
    try:
        import constructiq
    except ModuleNotFoundError as error:
        if error.name != "constructiq":
            raise
    else:
        from constructiq.agents.tools import Workspace
        from constructiq.examples.synthetic_building import BuildingParams, build_project
        from .caso import cargar
        datos = cargar()
        proyecto = build_project(BuildingParams(floors=datos["demo"]["pisos_tipo"],
            steel_kg_per_floor=datos["cantidades_por_piso_tipo"]["acero_kg"]["valor"]))
        inicio = proyecto.start.replace(year=svc.hoy.year, month=svc.hoy.month, day=svc.hoy.day)
        workspace = Workspace(project=proyecto.model_copy(update={"start": inicio}))
    return montar_panel(crear_app(svc), svc, workspace)


def montar_aprobacion(app, integracion, identidad=None):
    """Aprobación del jefe de obra. Con identidad, el responsable es el actor autenticado."""
    from typing import Optional
    from fastapi import Depends, HTTPException
    from pydantic import BaseModel, Field
    from .api import _demo, exigir

    class Aprobacion(BaseModel):
        propuesta_id: str
        alternativa_id: str
        responsable: Optional[str] = Field(None, max_length=100)

    @app.post('/abastecimiento/aprobar')
    def aprobar(solicitud: Aprobacion, actor=Depends(identidad if identidad is not None else _demo)):
        exigir(actor, identidad, "jefe_obra")
        if identidad is None:
            responsable = (solicitud.responsable or "").strip()
            if not responsable:
                raise HTTPException(422, "Indicar responsable: la API corre sin identidad (modo demo)")
        else:
            responsable = actor.nombre
        try:
            from constructiq.domain.exceptions import StaleProposalError
        except ModuleNotFoundError:
            StaleProposalError = ValueError
        try:
            return integracion.aprobar(solicitud.propuesta_id, solicitud.alternativa_id, responsable)
        except (ValueError, KeyError, StaleProposalError) as error:
            raise HTTPException(409, str(error)) from error

    return app


def crear_integrada(reevaluar=True, identidad=None):
    """Entrada para ejecutar los dos módulos con el caso base del equipo.

    `identidad` es la dependencia de FastAPI del proveedor de identidad del equipo y devuelve
    `Actor`. Sin ella la API queda en modo demo y la aprobación pide `responsable` en el cuerpo."""
    from fastapi import HTTPException
    from pydantic import BaseModel
    from constructiq.adapters.caso_base_adapter import build_from_caso_base
    from constructiq.storage.service import ReplanningService
    from .caso import cargar
    from .integracion import Integracion, desde_programa

    caso = cargar()
    proyecto, _, _ = build_from_caso_base(caso)
    motor = ReplanningService(proyecto)
    motor.generate_baseline(time_s=10)
    svc = desde_programa(motor.ws, caso)
    from .presupuesto import Cotizacion, Escenario
    integracion = Integracion(motor, svc, caso, reevaluar=reevaluar)
    app = montar_panel(crear_app(svc, archivo=getenv("CONSTRUCTIQ_INTEGRADA_DB"), identidad=identidad),
                       svc, motor.ws)
    integracion.registro = app.state.registro
    montar_aprobacion(app, integracion, identidad)

    from constructiq.agents.feedback import FeedbackConstraints

    class Solicitud(BaseModel):
        evidencias: dict[str, list[str]]
        cotizaciones: dict[str, Cotizacion] = {}
        # Condiciones del jefe de obra («Ajustar»): tope de costo incremental CLP, término, hipótesis.
        restricciones: FeedbackConstraints | None = None

    @app.get('/abastecimiento/ciclos')
    def ciclos():
        with svc.lock:
            integracion.conciliar()
            return svc.ciclos_acero

    @app.get('/abastecimiento/programa')
    def programa():
        return motor.ws.approved

    @app.post('/abastecimiento/replanificacion')
    def replanificacion(solicitud: Solicitud):
        try:
            return integracion.proponer(solicitud.evidencias, cotizaciones=solicitud.cotizaciones,
                                       constraints=solicitud.restricciones)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @app.get('/abastecimiento/sensibilidad')
    def sensibilidad(lote: str | None = None):
        """Holgura de suministro: fecha límite sin mover el término y escalones de impacto."""
        from .logistica import informe
        from .servicio import LoteNoEncontrado
        with svc.lock:
            integracion.conciliar()
            if lote is not None:
                try:
                    return [integracion.sensibilidad.lote(lote)]
                except LoteNoEncontrado as error:
                    raise HTTPException(404, f"Lote {lote} no existe") from error
            return [t["sensibilidad"] for t in informe(svc)["tareas"] if t.get("sensibilidad")]

    @app.get('/abastecimiento/despacho-minimo')
    def despacho_minimo(lote: str | None = None):
        """Menor anticipo de acero, en ciclos completos, que deja el término sin cambio. Solo consulta."""
        from .logistica import informe
        from .servicio import LoteNoEncontrado
        with svc.lock:
            integracion.conciliar()
            if lote is not None:
                try:
                    return [integracion.sensibilidad.despacho_minimo(lote)]
                except LoteNoEncontrado as error:
                    raise HTTPException(404, f"Lote {lote} no existe") from error
            return [t["despacho_minimo"] for t in informe(svc)["tareas"] if t.get("despacho_minimo")]

    @app.get('/abastecimiento/reevaluacion')
    def reevaluacion():
        """Estado del recálculo automático tras llegar el dato que faltaba."""
        vigilada = integracion.vigilada
        return dict(ultima=integracion.reevaluacion,
                    vigilando=None if vigilada is None else dict(propuesta_id=vigilada["propuesta_id"],
                                                                  esperados=vigilada["esperados"]))

    @app.get('/abastecimiento/propuestas/{propuesta_id}/comparacion')
    def comparacion(propuesta_id: str):
        """Alternativas del orquestador con los KPI de programa, presupuesto y plan de acción."""
        try:
            return integracion.comparar(propuesta_id)
        except KeyError as error:
            raise HTTPException(404, "Propuesta sin ficha de abastecimiento") from error

    @app.post('/abastecimiento/propuestas/{propuesta_id}/comparacion')
    def cotizar(propuesta_id: str, datos: Escenario):
        """Recalcula solo el presupuesto de materiales con cotizaciones respaldadas."""
        try:
            return integracion.comparar(propuesta_id, datos.cotizaciones)
        except KeyError as error:
            raise HTTPException(404, "Propuesta sin ficha de abastecimiento") from error
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    return app
