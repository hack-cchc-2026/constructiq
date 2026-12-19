"""Panel local y consulta del mismo puerto que usa el orquestador."""
from pathlib import Path

from fastapi.responses import FileResponse

from .api import crear_app
from .logistica import simular


def montar_panel(app, svc, workspace=None):
    if workspace is not None:
        from .puerto import conectar
        conectar(workspace, svc)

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
            return workspace.logi().material_stock("acero", workspace.project.status_h)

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
