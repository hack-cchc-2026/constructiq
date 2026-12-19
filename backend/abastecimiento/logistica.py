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
    if estado == EstadoLote.liberado:
        uso = reglas.fecha_disponible(lote, proveedor, hoy)
        return ("Programar uso", "Bodega de obra",
                f"El lote está liberado y se puede usar desde el {uso}. Confirmen el traslado a terreno para esa fecha.")
    if estado == EstadoLote.retenido:
        return ("Verificar certificado", "Control de calidad",
                "Confirmen el estado del ensayo y la fecha de emisión del certificado. Mantener el lote retenido hasta su liberación.")
    if lote.requiere_certificado and lote.fecha_certificado and not lote.fecha_llegada:
        if lote.fecha_entrega <= hoy:
            return ("Confirmar recepción", "Bodega de obra",
                    "El certificado está registrado. Confirmen la llegada física y su fecha.")
        return ("Confirmar entrega", proveedor.nombre,
                f"El certificado está registrado. ¿Pueden entregar a más tardar el {lote.fecha_necesaria}?")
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


def _borrador_parcial(svc, tarea, d):
    """Pide solo el acero que evita mover el término; el resto mantiene su nueva fecha."""
    lote = svc.lote(tarea["lote"])
    primera = d["filas"][0]
    kg = d["kg_anticipados"] if d["deficit_kg"] is None else d["deficit_kg"]
    return (f"Hola, por el atraso del lote {lote.id} necesitamos un despacho parcial de {kg} kg "
            f"({d['ciclos_anticipados']} de {d['ciclos_totales']} ciclos de enfierradura). ¿Pueden entregar a más "
            f"tardar el {primera['entrega_limite']} para certificar y usarlo el {primera['uso']}? El resto puede "
            f"llegar el {d['disponible']}. Confirmen fecha y costo del despacho extraordinario.")


def _borrador_con_limite(svc, tarea, curva):
    """Un solo pedido con la fecha que evita mover el término de obra."""
    lote = svc.lote(tarea["lote"])
    proveedor = svc.proveedores[lote.proveedor_id]
    limite = curva["fecha_limite_sin_impacto"]
    paso = curva["escalones"][0]
    inicio = (f"Hola, necesitamos {lote.cantidad} para {tarea['partida'].replace('_', ' ')} "
              f"(lote {lote.id}). ")
    consecuencia = f"Desde el {paso['desde']} se mueve el término de obra en {paso['impacto_h']} h. "
    if tarea["accion"] in ("Confirmar entrega", "Solicitar reposición", "Coordinar despacho"):
        if lote.requiere_certificado and not lote.fecha_certificado and proveedor.dias_certificado:
            entrega = limite - timedelta(days=proveedor.dias_certificado)
            pedido = (f"¿Pueden entregar a más tardar el {entrega}, para certificar y usarlo el {limite}? ")
        else:
            pedido = f"¿Pueden entregar a más tardar el {limite}? "
        return inicio + pedido + consecuencia + "Confirmen la fecha comprometida."
    return (inicio + tarea["dato_pendiente"] + f" Necesitamos el material utilizable a más tardar el {limite}. "
            + consecuencia.strip())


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
            # Liberado no basta: el acero liberado hoy se usa desde mañana y sigue en seguimiento.
            if reglas.utilizable(lote, proveedor, hoy):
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
    sensibilidad = getattr(svc, "sensibilidad", None)
    if sensibilidad is None:
        tareas.sort(key=lambda t: (orden[t["prioridad"]], t["necesaria"], t["lote"]))
    else:
        for t in tareas:
            curva = sensibilidad(t["lote"])
            t["sensibilidad"] = curva
            t["impacto_termino_h"] = None if curva is None else curva["impacto_actual_h"]
            t["fecha_limite_llegada"] = None if curva is None else curva["fecha_limite_sin_impacto"]
            if curva and curva["fecha_limite_sin_impacto"] and curva["escalones"]:
                t["borrador"] = _borrador_con_limite(svc, t, curva)
            despacho = getattr(svc, "despacho_minimo", None)
            t["despacho_minimo"] = despacho(t["lote"]) if despacho and t["prioridad"] != "preventiva" else None
            if t["despacho_minimo"] and t["despacho_minimo"]["requiere_anticipo"]:
                t["borrador"] = _borrador_parcial(svc, t, t["despacho_minimo"])

        def clave(t):
            # Impacto en el término primero; sin fecha cuenta como el peor caso.
            impacto = t.get("impacto_termino_h")
            sin_fecha = t["disponible"] is None and t["prioridad"] != "preventiva"
            return (t["prioridad"] == "preventiva", 0 if sin_fecha else 1, -(impacto or 0),
                    orden[t["prioridad"]], t["necesaria"], t["lote"])
        tareas.sort(key=clave)
    return dict(fecha=hoy, total=len(svc.lotes), liberados=liberados,
                riesgos=sum(t["prioridad"] != "preventiva" for t in tareas), tareas=tareas)
