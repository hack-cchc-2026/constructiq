"""Endpoints FastAPI de abastecimiento.

El agente (o la interfaz) los usa así:
    GET  /abastecimiento/lotes                    estado de cada lote
    GET  /abastecimiento/eventos?despues_de=EV-003 solo los eventos nuevos
    POST /abastecimiento/novedades                registrar lo que informa un proveedor o laboratorio
    POST /abastecimiento/reloj                    (demo) avanzar la fecha simulada

Para correrlo solo:  uvicorn abastecimiento.api:app --reload
Para sumarlo a otra app:  app.include_router(crear_router(servicio))
"""
from __future__ import annotations

from datetime import date
from typing import Annotated, Optional

from fastapi import APIRouter, Body, FastAPI, HTTPException
from pydantic import BaseModel, Field

from . import reglas
from .inventario import Corte
from .caso import servicio_base, cargar
from .logistica import informe, simular
from typing import Literal
from .modelos import EventoAbastecimiento, Novedad
from .servicio import LoteNoEncontrado, ServicioAbastecimiento


class AvanzarReloj(BaseModel):
    fecha: date


class Estado(BaseModel):
    hoy: date
    total_eventos: int


def crear_router(svc: ServicioAbastecimiento) -> APIRouter:
    r = APIRouter(prefix="/abastecimiento", tags=["abastecimiento"])

    @r.get("/inventario")
    def inventario():
        with svc.lock:
            return svc.inventario.informe(svc)

    @r.put("/inventario")
    def actualizar(corte: Corte):
        with svc.lock:
            try:
                svc.inventario.registrar(svc, corte)
            except ValueError as error:
                raise HTTPException(409, str(error)) from error
            return svc.inventario.informe(svc)

    @r.get("/inventario/historial")
    def historial():
        with svc.lock:
            return list(svc.inventario.historial)

    @r.get("/inventario/demo")
    def demo(escenario: Literal["deficit", "cubierto", "sin_evidencia"] = "deficit"):
        obra = simular("alertas")
        certificado = 35000 if escenario != "cubierto" else 58000
        obra.inventario.registrar(obra, Corte(
            version_base=0, fecha=obra.hoy, fisico_kg=certificado + 3000,
            certificado_kg=certificado, reservas_kg={"AC-P7": 12000},
            evidencia_bodega="SIM-BOD-01",
            evidencia_calidad=None if escenario == "sin_evidencia" else "SIM-CAL-01"))
        return dict(simulado=True, **obra.inventario.informe(obra))

    @r.get("/estado", response_model=Estado)
    def estado():
        return Estado(hoy=svc.hoy, total_eventos=len(svc.eventos))

    @r.get("/lotes")
    def lotes():
        filas = svc.resumen_lotes()
        for fila in filas:
            lote = svc.lote(fila["id"])
            fila.update(cantidad=lote.cantidad, descripcion=lote.descripcion,
                        fecha_llegada=lote.fecha_llegada, fecha_certificado=lote.fecha_certificado,
                        fecha_liberacion=reglas.fecha_liberacion(lote),
                        fecha_certificado_estimada=(
                            reglas.fecha_certificado_estimada(lote, svc.proveedores[lote.proveedor_id])
                            if lote.requiere_certificado and not lote.rechazado else None))
        return filas

    @r.get("/eventos", response_model=list[EventoAbastecimiento])
    def eventos(despues_de: Optional[str] = None):
        return svc.eventos_desde(despues_de)

    @r.post("/novedades", response_model=list[EventoAbastecimiento])
    def novedad(n: Annotated[Novedad, Body(discriminator="tipo")]):
        try:
            with svc.lock:
                return svc.registrar(n)
        except LoteNoEncontrado:
            raise HTTPException(404, f"Lote {n.lote_id} no existe")

    @r.post("/reloj", response_model=list[EventoAbastecimiento])
    def reloj(body: AvanzarReloj):
        with svc.lock:
            if body.fecha < svc.hoy:
                raise HTTPException(400, f"La fecha simulada ya va en {svc.hoy}")
            return svc.avanzar_hasta(body.fecha)

    return r


def crear_app(svc: Optional[ServicioAbastecimiento] = None) -> FastAPI:
    svc = svc or servicio_base()
    app = FastAPI(title="ConstructIQ · Abastecimiento")
    app.include_router(crear_router(svc))

    @app.get("/logistica")
    def prioridades(modo: Literal["sesion", "alertas", "reposicion", "certificado", "cierre"] = "sesion"):
        obra = svc if modo == "sesion" else simular(modo)
        with obra.lock:
            return reporte(obra, modo)

    def reporte(obra, modo):
        datos = informe(obra)
        inventario = obra.inventario.informe(obra)
        cobertura = {e["lote_id"]: e for e in inventario["evaluaciones"]}
        for tarea in datos["tareas"]:
            lote = obra.lote(tarea["lote"])
            if lote.id in cobertura:
                tarea["cobertura"] = cobertura[lote.id]
            tarea.update(entrega=lote.fecha_entrega, llegada=lote.fecha_llegada)
            if lote.material.value == "hormigon":
                tarea["alternativas_por_confirmar"] = [
                    p.nombre for p in obra.proveedores.values()
                    if p.id.startswith("HO") and p.id != lote.proveedor_id]
        return dict(**datos, modo=modo, eventos=list(obra.eventos), inventario=inventario)

    @app.get("/abastecimiento/caso")
    def base():
        datos = cargar()
        return dict(nombre=datos["nombre"], cantidades=datos["cantidades_por_piso_tipo"],
                    pisos=datos["demo"]["pisos_tipo"], fuente=datos["fuente_general"])

    return app


app = crear_app()
