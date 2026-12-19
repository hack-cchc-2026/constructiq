"""Reglas puras (sin estado): estado de un lote, cuándo estará disponible y si es riesgo."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

from .modelos import EstadoLote, Lote, Motivo, Proveedor, Severidad

DIAS_EN_TRANSITO = 2  # se considera en tránsito 2 días antes de la entrega
# Las novedades traen fecha y no hora: un certificado o una recepción pueden registrarse a las 16:00.
# Supuesto prudente: el material con certificado se usa desde el día siguiente a su liberación.
# El hormigón (sin certificado) se vacía el mismo día que llega.
DIAS_HASTA_USO_CERTIFICADO = 1


def dias_previos_al_uso(lote: Lote, proveedor: Proveedor) -> int:
    """Plazo entre entrega y uso del mismo lote, con o sin certificado anticipado."""
    if not lote.requiere_certificado:
        return 0
    certificacion = 0 if lote.fecha_certificado else proveedor.dias_certificado + lote.demora_certificado
    return certificacion + DIAS_HASTA_USO_CERTIFICADO


def _uso(lote: Lote, liberacion: date) -> date:
    if not lote.requiere_certificado:
        return liberacion
    return liberacion + timedelta(days=DIAS_HASTA_USO_CERTIFICADO)


def estado(lote: Lote, hoy: date) -> EstadoLote:
    if lote.rechazado:
        return EstadoLote.rechazado
    if lote.fecha_llegada and lote.fecha_llegada <= hoy:
        if not lote.requiere_certificado:
            return EstadoLote.liberado
        if lote.fecha_certificado and lote.fecha_certificado <= hoy:
            return EstadoLote.liberado
        return EstadoLote.retenido
    if hoy >= lote.fecha_entrega - timedelta(days=DIAS_EN_TRANSITO):
        return EstadoLote.en_transito
    return EstadoLote.pedido


def fecha_disponible(lote: Lote, proveedor: Proveedor, hoy: date) -> Optional[date]:
    """Primer día en que el lote se puede usar. None si no hay forma de saberlo.

    Con certificado, el día siguiente a la liberación (real o estimada). Si el acero recibido sigue
    sin certificado tras la fecha prevista, su disponibilidad es desconocida (regla del PR #20).
    Entrega vencida sin llegada: a lo más hoy. `fecha_disponible_confirmada` separa la fecha
    confirmada de la estimada."""
    if lote.rechazado:
        return None
    liberacion = fecha_liberacion(lote)
    if liberacion is not None:
        return _uso(lote, liberacion)
    if lote.requiere_certificado and lote.fecha_certificado:
        # Solo falta la recepción. Una entrega ya exigible sin llegada no acredita stock.
        return _uso(lote, lote.fecha_entrega) if lote.fecha_entrega > hoy else None
    estimada = fecha_certificado_estimada(lote, proveedor)
    # Una recepción física no sustituye el certificado. Si su fecha ya pasó,
    # el despacho no puede respaldar partidas hasta actualizar la evidencia.
    if lote.requiere_certificado and lote.fecha_llegada and estimada < hoy:
        return None
    est = _uso(lote, estimada)
    if estado(lote, hoy) != EstadoLote.liberado:
        est = max(est, hoy)  # si ya pasó la fecha estimada y no está liberado, a lo más hoy
    return est


def fecha_disponible_confirmada(lote: Lote) -> Optional[date]:
    """Fecha de uso solo con recepción y certificado registrados; None mientras sea estimación."""
    liberacion = fecha_liberacion(lote)
    return None if liberacion is None else _uso(lote, liberacion)


def fecha_certificado_estimada(lote: Lote, proveedor: Proveedor) -> date:
    llegada = lote.fecha_llegada or lote.fecha_entrega
    if not lote.requiere_certificado:
        return llegada
    return llegada + timedelta(days=proveedor.dias_certificado + lote.demora_certificado)


def fecha_liberacion(lote: Lote) -> Optional[date]:
    """Día real en que quedó liberado (None si aún no)."""
    if lote.rechazado or not lote.fecha_llegada:
        return None
    if not lote.requiere_certificado:
        return lote.fecha_llegada
    if not lote.fecha_certificado:
        return None
    return max(lote.fecha_llegada, lote.fecha_certificado)


def motivo(lote: Lote, hoy: date) -> Motivo:
    est = estado(lote, hoy)
    if est == EstadoLote.rechazado:
        return Motivo.ensayo_rechazado
    if est == EstadoLote.retenido:
        return Motivo.certificado_pendiente
    if lote.demora_certificado > 0:
        return Motivo.certificado_pendiente
    return Motivo.atraso_despacho


def dias_atraso(lote: Lote, disponible: Optional[date]) -> Optional[int]:
    if disponible is None:
        return None
    return (disponible - lote.fecha_necesaria).days


def severidad(atraso: Optional[int]) -> Severidad:
    """Sin fecha o 5+ días = alta; 2 a 4 = media; menos = baja."""
    if atraso is None or atraso >= 5:
        return Severidad.alta
    if atraso >= 2:
        return Severidad.media
    return Severidad.baja


def utilizable(lote: Lote, proveedor: Proveedor, hoy: date) -> bool:
    """Liberado y ya se puede usar hoy (el acero liberado hoy se usa desde mañana)."""
    if estado(lote, hoy) != EstadoLote.liberado:
        return False
    disp = fecha_disponible(lote, proveedor, hoy)
    return disp is not None and disp <= hoy


def en_riesgo(lote: Lote, proveedor: Proveedor, hoy: date) -> bool:
    if utilizable(lote, proveedor, hoy):
        return False
    disp = fecha_disponible(lote, proveedor, hoy)
    return disp is None or disp > lote.fecha_necesaria


def estado_gestion_despacho(d, lote, hoy):
    """Distingue la necesidad teórica del anticipo de la gestión tras descontar bodega."""
    est = estado(lote, hoy)
    if est == EstadoLote.liberado:
        return "programar_uso"
    if est == EstadoLote.retenido or (lote.demora_certificado and not lote.fecha_certificado):
        return "verificar_certificado"
    if est == EstadoLote.rechazado:
        return "solicitar_reposicion"
    if lote.fecha_certificado and not lote.fecha_llegada and lote.fecha_entrega <= hoy:
        return "confirmar_recepcion"
    if d["requiere_anticipo"] is False:
        return "no_requiere_anticipo"
    if d["requiere_anticipo"] is None or d["verificado"] is not True or d["impacto_resultante_h"] != 0:
        return "sin_verificar"
    if d["deficit_kg"] is None:
        return "requiere_inventario"
    if d["deficit_kg"] == 0:
        return "cubierto_bodega"
    if any(f["solo_certificado"] and f["cubierto_bodega_kg"] < f["demanda_kg"] for f in d["filas"]):
        return "plazo_vencido"
    return "requiere_anticipo"
