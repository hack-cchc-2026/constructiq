"""Seguimiento documental de las gestiones de abastecimiento en la sesión."""
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .logistica import informe


class Asignacion(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    lote: str
    evento: str | None = None
    accion: str
    responsable: str = Field(min_length=1, max_length=100)
    limite: date


class Movimiento(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    version: int = Field(ge=1)
    operacion: Literal["iniciar", "presentar", "devolver", "validar"]
    autor: str = Field(min_length=1, max_length=100)
    referencia: str | None = Field(default=None, max_length=240)
    nota: str | None = Field(default=None, max_length=500)


PASOS = {
    ("pendiente", "iniciar"): "en_ejecucion",
    ("en_ejecucion", "presentar"): "en_revision",
    ("en_revision", "devolver"): "en_ejecucion",
    ("en_revision", "validar"): "cerrada",
}


class Plan:
    def __init__(self):
        self.acciones = {}

    def sugeridas(self, tareas):
        ocupadas = {a["lote"] for a in self.acciones.values() if a["estado"] != "cerrada"}
        hechas = {(a["lote"], a["evento"], a["accion"]) for a in self.acciones.values()}
        return [t for t in tareas if t["lote"] not in ocupadas
                and (t["lote"], t["evento"], t["accion"]) not in hechas]

    def asignar(self, svc, datos, asignada_por=None):
        tarea = next((t for t in self.sugeridas(informe(svc)["tareas"])
                      if (t["lote"], t["evento"], t["accion"]) ==
                      (datos.lote, datos.evento, datos.accion)), None)
        if tarea is None:
            raise ValueError("La gestión ya fue asignada o cambió. Actualiza la vista.")
        if datos.limite < svc.hoy:
            raise ValueError("El plazo debe comenzar hoy o después.")
        clave = f"PA-{len(self.acciones) + 1:03d}"
        accion = dict(**datos.model_dump(), id=clave, version=1, estado="pendiente",
                      prioridad=tarea["prioridad"], partida=tarea["partida"],
                      contacto=tarea["responsable"], dato=tarea["dato_pendiente"],
                      historial=[dict(fecha=svc.hoy, operacion="asignar", autor=datos.responsable, asignada_por=asignada_por)])
        self.acciones[clave] = accion
        return accion

    def mover(self, svc, clave, datos):
        anterior = self.acciones[clave]
        if svc.hoy < anterior["historial"][-1]["fecha"]:
            raise ValueError("El reloj de obra es anterior al último registro.")
        if datos.version != anterior["version"]:
            raise ValueError("La acción cambió. Actualiza la vista.")
        estado = PASOS.get((anterior["estado"], datos.operacion))
        if estado is None:
            raise ValueError("El estado actual impide ese cambio.")
        if datos.operacion == "presentar" and not datos.referencia:
            raise ValueError("Indica el documento o respaldo de la gestión.")
        if datos.operacion == "devolver" and not datos.nota:
            raise ValueError("Indica qué falta para aprobar el respaldo.")
        registro = dict(fecha=svc.hoy, **datos.model_dump(exclude={"version"}))
        nueva = dict(anterior, estado=estado, version=datos.version + 1,
                     historial=[*anterior["historial"], registro])
        self.acciones[clave] = nueva
        return nueva

    def resumen(self, svc):
        filas = []
        tareas = informe(svc)["tareas"]
        riesgos = {t["lote"]: t for t in tareas if t["prioridad"] != "preventiva"}
        atrasos = [t["atraso"] for t in riesgos.values() if t["atraso"] is not None]
        for a in self.acciones.values():
            cerrada = a["estado"] == "cerrada"
            filas.append(dict(a, vencida=not cerrada and a["limite"] < svc.hoy,
                              riesgo_activo=a["lote"] in riesgos, riesgo=riesgos.get(a["lote"])))
        filas.sort(key=lambda a: (a["estado"] == "cerrada", a["limite"], a["id"]))
        cerradas = [a for a in filas if a["estado"] == "cerrada"]
        a_tiempo = sum(a["historial"][-1]["fecha"] <= a["limite"] for a in cerradas)
        kpi = dict(total=len(filas), cerradas=len(cerradas), riesgos=len(riesgos),
                   atraso_max_dias=max(atrasos, default=None), sin_fecha=len(riesgos) - len(atrasos),
                   vencidas=sum(a["vencida"] for a in filas),
                   en_revision=sum(a["estado"] == "en_revision" for a in filas),
                   cumplimiento_pct=round(100 * a_tiempo / len(cerradas), 1) if cerradas else None)
        return dict(hoy=svc.hoy, indicadores=kpi, sugeridas=self.sugeridas(tareas), acciones=filas)
