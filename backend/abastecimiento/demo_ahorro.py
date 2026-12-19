"""Demo optativa del chat de terreno con gastos generales simulados en UF y CLP históricos."""
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

from backend.integraciones import api
from .ahorro import EscenarioAhorro, resumen_ahorro


class CanalConAhorro:
    def __init__(self, sesion, escenario):
        self.sesion = sesion
        sesion.svc.escenario_ahorro = escenario

    def aprobar(self, solicitud):
        return self.sesion.aprobar(solicitud)

    def recibir(self, mensaje):
        r = self.sesion.recibir(mensaje)
        if r.estado != "propuesta":
            return r
        puente = self.sesion.integracion
        if r.propuesta_id not in puente.fichas:
            return r
        ficha = puente.comparar(r.propuesta_id)
        visible = next((o.alternativa_id for o in r.alternativas if o.recomendada), None)
        estimacion = next((a["presupuesto"].get("estimacion_gg") for a in ficha["alternativas"]
                           if a["id"] == visible and a["recomendada"]), None)
        if not estimacion or ficha["estado_propuesta"] != "PROPOSED":
            return r
        nota = resumen_ahorro(estimacion)
        if not ficha["decision"]["definitiva"]:
            motivos = ficha["decision"]["motivos_provisional"]
            nota += " Estimación provisional. " + " ".join(motivos)
        return r.model_copy(update={"resumen": f"{r.resumen} {nota}", "texto": f"{r.texto}\n{nota}"})


def crear_demo():
    escenario = EscenarioAhorro.desde_entorno()
    config = api.ConfigCalculo.desde_entorno()

    def crear(fecha=None):
        sesion = api.nueva_sesion(fecha=fecha, motor_cfg=config.motor_cfg(),
                                  time_budget_s=config.time_budget_s)
        return CanalConAhorro(sesion, escenario)

    canal = crear()
    app = FastAPI(title="ConstructIQ · Simulación de gastos generales")
    app.include_router(api.crear_router(lambda: canal))

    @app.get("/terreno/chat")
    def chat():
        return FileResponse(Path(api.__file__).with_name("chat.html"))

    @app.post("/terreno/demo/reiniciar")
    def reiniciar(body: api.Reinicio | None = None):
        nonlocal canal
        try:
            canal = crear(body.fecha if body else None)
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        svc = canal.sesion.svc
        return dict(hoy=svc.hoy, lotes=svc.resumen_lotes())

    @app.get("/abastecimiento/propuestas/{propuesta_id}/comparacion")
    def comparar(propuesta_id: str):
        try:
            return canal.sesion.integracion.comparar(propuesta_id)
        except KeyError as error:
            raise HTTPException(404, "Propuesta desconocida") from error

    return app
