"""Modelos de la capa 3 (abastecimiento).

- Proveedor y Lote: lo que hay que hacer llegar a la obra.
- Novedad: lo que nos informan (proveedor, laboratorio, bodega).
- EventoAbastecimiento: lo que entregamos al agente (capa 4).
"""
from __future__ import annotations

from datetime import date
from enum import Enum
from typing import Literal, Optional, Union

from pydantic import BaseModel, Field


class TipoMaterial(str, Enum):
    acero = "acero"
    hormigon = "hormigon"
    moldaje = "moldaje"
    otro = "otro"


class EstadoLote(str, Enum):
    pedido = "pedido"
    en_transito = "en_transito"
    retenido = "retenido"      # en obra, esperando certificado de calidad
    liberado = "liberado"      # se puede usar
    rechazado = "rechazado"    # no pasó el ensayo; espera reposición


class Motivo(str, Enum):
    atraso_despacho = "atraso_despacho"
    certificado_pendiente = "certificado_pendiente"
    ensayo_rechazado = "ensayo_rechazado"


class Severidad(str, Enum):
    baja = "baja"
    media = "media"
    alta = "alta"


class EstadoAlerta(str, Enum):
    nueva = "nueva"            # primera vez que el lote pone en riesgo una partida
    actualizada = "actualizada"  # cambió la fecha disponible o el motivo
    resuelta = "resuelta"      # el lote vuelve a llegar a tiempo


# ---------- Datos base ----------
class Proveedor(BaseModel):
    id: str
    nombre: str
    dias_certificado: int = Field(0, ge=0, description="Días típicos entre llegada y certificado")


class Lote(BaseModel):
    id: str
    material: TipoMaterial
    descripcion: str = ""
    cantidad: str = ""
    hormigon_muros_m3: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False)
    hormigon_losas_m3: Optional[float] = Field(
        default=None, gt=0, allow_inf_nan=False, description="Losa y vigas, que se hormigonan juntas")
    cantidad_kg: Optional[int] = Field(default=None, gt=0)
    proveedor_id: str
    partidas: list[str] = Field(min_length=1, description="Partidas del plan que usan este lote")
    fecha_necesaria: date = Field(description="Inicio de la primera partida que lo usa")
    fecha_entrega: date = Field(description="Fecha comprometida por el proveedor")
    requiere_certificado: bool = Field(
        True, description="False para hormigón: se usa fresco y se valida la guía al llegar")

    # Estado vivo (lo va llenando el servicio con las novedades)
    fecha_llegada: Optional[date] = None
    demora_certificado: int = 0
    fecha_certificado: Optional[date] = None
    rechazado: bool = False


# ---------- Entradas: novedades ----------
class _NovedadBase(BaseModel):
    lote_id: str
    fecha: date = Field(description="Día en que se informa la novedad")
    nota: str = ""


class AtrasoDespacho(_NovedadBase):
    tipo: Literal["atraso_despacho"] = "atraso_despacho"
    dias: int = Field(gt=0)


class DemoraCertificado(_NovedadBase):
    tipo: Literal["demora_certificado"] = "demora_certificado"
    dias: int = Field(gt=0)


class Llegada(_NovedadBase):
    tipo: Literal["llegada"] = "llegada"


class CertificadoEmitido(_NovedadBase):
    tipo: Literal["certificado_emitido"] = "certificado_emitido"


class EnsayoRechazado(_NovedadBase):
    tipo: Literal["ensayo_rechazado"] = "ensayo_rechazado"


class ReposicionConfirmada(_NovedadBase):
    tipo: Literal["reposicion_confirmada"] = "reposicion_confirmada"
    nueva_fecha_entrega: date


Novedad = Union[AtrasoDespacho, DemoraCertificado, Llegada,
                CertificadoEmitido, EnsayoRechazado, ReposicionConfirmada]


# ---------- Salida: evento para el agente ----------
class EventoAbastecimiento(BaseModel):
    """Formato que la capa 3 entrega al agente (propuesta para el modelo 'Evento')."""
    id: str
    fuente: Literal["abastecimiento"] = "abastecimiento"
    estado_alerta: EstadoAlerta
    fecha_deteccion: date
    lote_id: str
    material: TipoMaterial
    proveedor: str
    partidas_afectadas: list[str]
    motivo: Optional[Motivo] = Field(None, description="None cuando la alerta queda resuelta")
    fecha_necesaria: date
    fecha_disponible_estimada: Optional[date] = Field(
        None, description="None si no se sabe (p.ej. rechazado sin reposición confirmada)")
    dias_atraso: Optional[int] = Field(None, description="None si no hay fecha disponible")
    severidad: Severidad
    detalle: str
