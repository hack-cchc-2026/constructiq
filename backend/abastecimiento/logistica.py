from datetime import timedelta

from . import reglas
from .caso import servicio_base
from .modelos import AtrasoDespacho, EnsayoRechazado, EstadoLote, ReposicionConfirmada
from .servicio import ServicioAbastecimiento


def simular(modo):
    svc = servicio_base()
    dia = svc.lote("AC-P6").fecha_necesaria

    def registrar(novedad):
        svc.avanzar_hasta(novedad.fecha)
        svc.registrar(novedad)

    registrar(EnsayoRechazado(lote_id="AC-P6", fecha=dia - timedelta(days=2)))
    for lote, dias in [("AC-P7", 3), ("HO-P6", 2)]:
        registrar(AtrasoDespacho(lote_id=lote, fecha=dia, dias=dias))
    if modo != "alertas":
        registrar(ReposicionConfirmada(lote_id="AC-P6", fecha=dia + timedelta(days=1),
                                       nueva_fecha_entrega=dia + timedelta(days=3)))
    if modo == "certificado":
        svc.avanzar_hasta(dia + timedelta(days=3))
    elif modo == "cierre":
        svc.avanzar_hasta(svc.lote("HO-P7").fecha_necesaria - timedelta(days=1))
    return svc


def gestionar(lote, proveedor, estado, hoy):
    if estado == EstadoLote.rechazado:
        return ("Solicitar reposición", proveedor.nombre,
                "Confirmen el reemplazo del lote rechazado, su fecha de entrega y el nuevo ensayo.")
    if estado == EstadoLote.retenido:
        return ("Verificar certificado", "Control de calidad",
                "Confirmen el estado del ensayo y la fecha de emisión del certificado. Mantener el lote retenido hasta su liberación.")
    if lote.demora_certificado:
        return ("Coordinar ensayo", "Control de calidad",
                "Confirmen el turno de laboratorio y cuándo se podrá liberar el lote.")
    if lote.material.value == "hormigon":
        return ("Coordinar despacho", proveedor.nombre,
                "Confirmen la hora de despacho y la disponibilidad de la planta para el hormigonado.")
    limite = lote.fecha_necesaria - timedelta(days=proveedor.dias_certificado)
    if limite < hoy:
        return ("Revisar stock alternativo", "Bodega de obra",
                "Confirmen el stock compatible ya liberado y el faltante para informar a planificación.")
    return ("Confirmar entrega", proveedor.nombre,
            f"¿Pueden entregar a más tardar el {limite} para dejar {proveedor.dias_certificado} días de certificación? Confirmen la fecha comprometida.")


def informe(svc: ServicioAbastecimiento):
    hoy = svc.hoy
    tareas = []
    ultimos = {ev.lote_id: ev for ev in svc.eventos}
    liberados = 0
    for lote in svc.lotes.values():
        proveedor = svc.proveedores[lote.proveedor_id]
        estado = reglas.estado(lote, hoy)
        if estado == EstadoLote.liberado:
            liberados += 1
            continue
        disponible = reglas.fecha_disponible(lote, proveedor, hoy)
        atraso = reglas.dias_atraso(lote, disponible)
        riesgo = reglas.en_riesgo(lote, proveedor, hoy)
        # Ventana de seguimiento preventivo, sin cambiar la severidad de las alertas.
        if not riesgo and lote.fecha_necesaria > hoy + timedelta(days=2):
            continue
        asunto, contacto, pedido = gestionar(lote, proveedor, estado, hoy)
        prioridad = reglas.severidad(atraso).value if riesgo else "preventiva"
        ultimo = ultimos.get(lote.id)
        tareas.append(dict(
            lote=lote.id, estado=estado.value, prioridad=prioridad,
            partida=lote.partidas[0], cantidad=lote.cantidad,
            necesaria=lote.fecha_necesaria, disponible=disponible,
            atraso=None if atraso is None else max(0, atraso),
            accion=asunto, responsable=contacto, dato_pendiente=pedido,
            evento=ultimo.id if ultimo and riesgo else None,
            borrador=f"Hola, necesitamos {lote.cantidad} para {lote.partidas[0].replace('_', ' ')} el {lote.fecha_necesaria} (lote {lote.id}). {pedido}",
        ))
    orden = {"alta": 0, "media": 1, "baja": 2, "preventiva": 3}
    tareas.sort(key=lambda t: (orden[t["prioridad"]], t["necesaria"], t["lote"]))
    return dict(fecha=hoy, total=len(svc.lotes), liberados=liberados,
                riesgos=sum(t["prioridad"] != "preventiva" for t in tareas), tareas=tareas)
