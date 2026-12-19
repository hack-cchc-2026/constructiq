"""Saldo de acero compatible y cobertura conjunta de partidas en riesgo."""
from datetime import date
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import reglas
from .modelos import TipoMaterial

Kg = Annotated[int, Field(strict=True, ge=0)]
Referencia = Annotated[str, Field(min_length=1, max_length=200, pattern=r"\S")]


class Corte(BaseModel):
    """Foto completa de bodega. Las reservas están incluidas en el certificado."""
    model_config = ConfigDict(extra="forbid")
    version_base: Kg
    fecha: date
    fisico_kg: Kg
    certificado_kg: Kg
    reservas_kg: dict[str, Annotated[int, Field(strict=True, gt=0)]]
    reservas_ciclo_kg: dict[str, Annotated[int, Field(strict=True, gt=0)]] = Field(default_factory=dict)
    evidencia_bodega: Referencia | None = None
    evidencia_calidad: Referencia | None = None

    @model_validator(mode="after")
    def saldos(self):
        if self.certificado_kg > self.fisico_kg:
            raise ValueError("El certificado supera el físico")
        if sum(self.reservas_kg.values()) + sum(self.reservas_ciclo_kg.values()) > self.certificado_kg:
            raise ValueError("Las reservas superan el certificado")
        return self


def demanda(lote):
    if lote.cantidad_kg is not None:
        return lote.cantidad_kg
    valor, unidad = lote.cantidad.split()
    if unidad != "kg" or int(valor) <= 0:
        raise ValueError("La demanda de acero debe expresarse en kg enteros positivos")
    return int(valor)


class Inventario:
    def __init__(self):
        self.historial: list[Corte] = []

    def registrar(self, svc, corte):
        if corte.version_base != len(self.historial):
            raise ValueError("Versión desactualizada. Consultar inventario antes de reemplazarlo")
        if corte.fecha != svc.hoy:
            raise ValueError("El corte debe corresponder al día simulado")
        for clave, kg in corte.reservas_kg.items():
            lote = svc.lotes.get(clave)
            if not lote or lote.material != TipoMaterial.acero:
                raise ValueError(f"Reserva sin lote de acero válido: {clave}")
            if kg > demanda(lote):
                raise ValueError(f"Reserva superior a la demanda de {clave}")
        ciclos = getattr(svc, "ciclos_acero", {})
        por_lote = dict(corte.reservas_kg)
        for partida, kg in corte.reservas_ciclo_kg.items():
            ciclo = ciclos.get(partida)
            if ciclo is None or kg > ciclo["demanda_kg"]:
                raise ValueError(f"Reserva inválida para ciclo: {partida}")
            if ciclo["fecha_necesaria"] < svc.hoy:
                raise ValueError(f"Confirmar avance antes de reservar para {partida}")
            lote_id = ciclo["lote_id"]
            por_lote[lote_id] = por_lote.get(lote_id, 0) + kg
            if por_lote[lote_id] > demanda(svc.lote(lote_id)):
                raise ValueError(f"Reservas combinadas superiores a la demanda de {lote_id}")
        self.historial.append(corte.model_copy(deep=True))
        for suscriptor in list(svc.al_corte_inventario):
            suscriptor(corte)

    def informe(self, svc):
        corte = self.historial[-1] if self.historial else None
        faltantes = []
        if not corte or corte.fecha != svc.hoy:
            faltantes.append("Corte de inventario y reservas del día")
        if not corte or not corte.evidencia_bodega:
            faltantes.append("Referencia de bodega con reservas vigentes")
        if not corte or (corte.certificado_kg and not corte.evidencia_calidad):
            faltantes.append("Respaldo de calidad y compatibilidad del acero")
        reservas = dict(corte.reservas_kg) if corte else {}
        if corte:
            for partida, kg in corte.reservas_ciclo_kg.items():
                lote_id = svc.ciclos_acero[partida]["lote_id"]
                reservas[lote_id] = reservas.get(lote_id, 0) + kg
        reservado = sum(reservas.values()) if corte else None
        libre = None if faltantes else corte.certificado_kg - reservado
        saldo = libre
        casos = []
        riesgos = [l for l in svc.lotes.values() if l.material == TipoMaterial.acero
                   and reglas.en_riesgo(l, svc.proveedores[l.proveedor_id], svc.hoy)]
        for lote in sorted(riesgos, key=lambda l: (l.fecha_necesaria, l.id)):
            # La reserva propia ya se descontó del saldo común.
            propia = reservas.get(lote.id, 0) if corte else None
            kg = demanda(lote)
            asignado = deficit = None
            accion = "solicitar_evidencia"
            if saldo is not None:
                adicional = min(saldo, kg - propia)
                saldo -= adicional
                asignado = propia + adicional
                deficit = kg - asignado
                accion = "evaluar_replanificacion" if deficit else "proponer_mantener_programa"
            casos.append(dict(lote_id=lote.id, partidas=lote.partidas,
                              fecha_necesaria=lote.fecha_necesaria, demanda_kg=kg,
                              reserva_propia_kg=propia, cobertura_propuesta_kg=asignado,
                              deficit_kg=deficit, recomendacion=accion))
        return dict(version=len(self.historial), hoy=svc.hoy, corte=corte,
                    retenido_kg=corte.fisico_kg - corte.certificado_kg if corte else None,
                    reservado_kg=reservado, libre_kg=libre, faltantes=faltantes,
                    saldo_tras_propuesta_kg=saldo, evaluaciones=casos)
