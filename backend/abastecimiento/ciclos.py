"""Traslada el saldo reservado a depósitos de acero exclusivos de cada actividad."""
from . import reglas
from constructiq.domain.models import ActivityStatus, MaterialLot, LotStatus


def asignar_ciclos(svc, proyecto, programa, corte_h):
    informe = svc.inventario.informe(svc)
    corte = informe["corte"]
    if not corte or informe["faltantes"]:
        raise ValueError("Se requiere un corte de bodega vigente con evidencias")
    tramos = programa.by_id()
    actividades = {a.id: a for a in proyecto.activities}
    filas = []
    for partida, ciclo in svc.ciclos_acero.items():
        tramo = tramos[partida]
        if tramo.start_h < corte_h or actividades[partida].status != ActivityStatus.PLANNED:
            if partida in corte.reservas_ciclo_kg:
                raise ValueError(f"Reserva para actividad ya iniciada: {partida}")
            continue
        lote = svc.lote(ciclo["lote_id"])
        prov = svc.proveedores[lote.proveedor_id]
        fecha = reglas.fecha_disponible(lote, prov, svc.hoy)
        filas.append(dict(**ciclo, partida=partida, inicio_h_programa=tramo.start_h,
                          fecha_despacho=fecha, riesgo=reglas.en_riesgo(lote, prov, svc.hoy),
                          # Liberado pero aún no utilizable (acero liberado hoy): el motor lo
                          # recibe como retenido hasta su fecha de uso.
                          estado_lote=("retenido" if reglas.estado(lote, svc.hoy).value == "liberado"
                                       and not reglas.utilizable(lote, prov, svc.hoy)
                                       else reglas.estado(lote, svc.hoy).value),
                          reserva_ciclo_kg=corte.reservas_ciclo_kg.get(partida, 0),
                          reserva_piso_kg=0, libre_asignado_kg=0))
    filas.sort(key=lambda f: (f["inicio_h_programa"], f["partida"]))
    bolsa = dict(corte.reservas_kg)
    libre = informe["libre_kg"]
    for f in filas:
        restante = f["demanda_kg"] - f["reserva_ciclo_kg"]
        lote_id = f["lote_id"]
        reservado = min(restante, bolsa.get(lote_id, 0))
        bolsa[lote_id] = bolsa.get(lote_id, 0) - reservado
        f["reserva_piso_kg"] = reservado
        restante -= reservado
        if f["riesgo"]:
            f["libre_asignado_kg"] = min(libre, restante)
            libre -= f["libre_asignado_kg"]
            restante -= f["libre_asignado_kg"]
        f["cubierto_kg"] = f["demanda_kg"] - restante
        f["pendiente_despacho_kg"] = restante
    return dict(version=informe["version"], ciclos=filas, libre_restante_kg=libre,
                reservas_piso_no_asignadas_kg=bolsa)


def proyecto_con_reservas(proyecto, asignacion, corte_h, a_hora):
    """Material exclusivo por ciclo: el solver y su verificador controlan cada saldo.

    El despacho solo aporta el faltante, para no duplicar la cobertura de bodega.
    Las actividades ya iniciadas conservan el consumo histórico del proyecto original.
    """
    copia = proyecto.model_copy(deep=True)
    acero = copia.material("acero")
    if acero.track_inventory or any(l.material_id == "acero" for l in copia.lots):
        raise ValueError("Conciliar primero los lotes de acero existentes del motor")
    por_partida = {f["partida"]: f for f in asignacion["ciclos"]}
    claves = {f"acero:{partida}" for partida in por_partida}
    copia.materials = [m for m in copia.materials if m.id not in claves]
    copia.lots = [l for l in copia.lots if l.material_id not in claves]
    for actividad in copia.activities:
        f = por_partida.get(actividad.id)
        if f is None:
            continue
        clave = f"acero:{actividad.id}"
        nuevo = acero.model_copy(update={"id": clave, "track_inventory": True,
                                         "certificates_required": [], "quantity_scale": 1})
        copia.materials.append(nuevo)
        for modo in actividad.modes:
            if sum(m.quantity for m in modo.materials if m.material_id in ("acero", clave)) != f["demanda_kg"]:
                raise ValueError(f"Consumo variable o fraccionario sin conciliar: {actividad.id}")
            for uso in modo.materials:
                if uso.material_id in ("acero", clave):
                    uso.material_id = clave
        if f["cubierto_kg"]:
            copia.lots.append(MaterialLot(id=f"bodega:{actividad.id}", material_id=clave,
                quantity=f["cubierto_kg"], expected_arrival_h=corte_h, status=LotStatus.RELEASED))
        cantidad = f["pendiente_despacho_kg"]
        fecha = f["fecha_despacho"]
        if cantidad and fecha is not None:
            # El estado del lote evita avisar como vencida una entrega que ya llegó.
            disponible = max(corte_h, a_hora(proyecto, fecha))
            estado = f.get("estado_lote")
            if estado == "liberado":
                extra = dict(expected_arrival_h=corte_h, status=LotStatus.RELEASED)
            elif estado == "retenido":
                extra = dict(expected_arrival_h=corte_h, status=LotStatus.PENDING_CERTIFICATION,
                             certificate_expected_h=disponible)
            else:
                extra = dict(expected_arrival_h=disponible, status=LotStatus.IN_TRANSIT)
            copia.lots.append(MaterialLot(id=f"despacho:{actividad.id}", material_id=clave,
                                          quantity=cantidad, **extra))
    return copia
