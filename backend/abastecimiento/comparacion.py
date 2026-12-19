"""Contexto de abastecimiento y ficha de alternativas con los tres KPI de la mentoría.

No calcula programas ni recomienda por su cuenta: lee la propuesta del orquestador
(Alternative, Proposal) y la cruza con lotes, inventario, presupuesto y plan de acción.
Las unidades no se mezclan: la prima del motor está en CLP y los materiales en UF de 2012.
"""
from datetime import datetime, time, timedelta
from math import ceil

from . import reglas
from .logistica import informe
from .modelos import EstadoLote, TipoMaterial
from .presupuesto import presupuesto

# Evidencias que pide el motor y quién suele conseguirlas en obra (supuesto del prototipo).
GESTION_EVIDENCIA = {
    "cotizacion_subcontrato": ("Jefe de obra", "Pedir cotización del subcontrato de la cuadrilla adicional"),
    "cotizacion_flete": ("Proveedor del lote", "Cotizar el flete del despacho urgente"),
    "confirmacion_proveedor_despacho_urgente": ("Proveedor del lote",
                                                "Confirmar por escrito el despacho anticipado"),
    "cotizacion_proveedor_B": ("Abastecimiento", "Cotizar con el proveedor alternativo"),
    "curva_madurez_calibrada": ("Control de calidad", "Entregar la curva de madurez calibrada"),
    "aprobacion_ingeniero_calculista": ("Ingeniero calculista", "Aprobar el material alternativo"),
    "acuerdo_trabajadores": ("Jefe de obra", "Acordar el turno extendido con los trabajadores"),
    "autorizacion_horario_municipal": ("Administración de obra", "Obtener la autorización de horario"),
}


def _fecha(proyecto, hora):
    return (proyecto.start + timedelta(hours=hora)).date()


def _hora(proyecto, fecha):
    """Supuesto: el material se puede usar desde las 00:00 del día en que queda disponible."""
    inicio = datetime.combine(fecha, time.min, tzinfo=proyecto.start.tzinfo)
    return max(0, ceil((inicio - proyecto.start).total_seconds() / 3600))


def material_fuera_de_plazo(svc, proyecto, programa, asignacion=None):
    """Partidas pendientes que parten antes de que su material esté disponible.

    Revisa todos los lotes no liberados, no solo los que están en riesgo. Un ciclo de acero
    cubierto completamente por bodega no depende del despacho. Llamar con svc.lock tomado.
    """
    ciclos = {f["partida"]: f for f in (asignacion or {}).get("ciclos", [])}
    tramos = programa.by_id()
    salida = []
    for lote in svc.lotes.values():
        if reglas.utilizable(lote, svc.proveedores[lote.proveedor_id], svc.hoy):
            continue
        disponible = reglas.fecha_disponible(lote, svc.proveedores[lote.proveedor_id], svc.hoy)
        limite = None if disponible is None else _hora(proyecto, disponible)
        for partida in lote.partidas:
            tramo = tramos.get(partida)
            if tramo is None or tramo.fixed:
                continue
            fila = ciclos.get(partida)
            if fila and fila["pendiente_despacho_kg"] == 0:
                continue
            if limite is None or tramo.start_h < limite:
                salida.append(dict(partida=partida, lote=lote.id, inicio_h=tramo.start_h,
                                   inicio=_fecha(proyecto, tramo.start_h), disponible=disponible,
                                   faltan_h=None if limite is None else limite - tramo.start_h))
    return salida


def _lote_de_partida(svc, partida):
    ciclo = getattr(svc, "ciclos_acero", {}).get(partida)
    if ciclo:
        return ciclo["lote_id"]
    return next((l.id for l in svc.lotes.values() if partida in l.partidas), None)


def contexto(svc, proyecto, programa, evidencias=None, cotizaciones=None, asignacion=None,
             acciones=None):
    """Foto del abastecimiento al momento de proponer. Llamar con svc.lock tomado.

    acciones: lista de gestiones del plan (dicts de Plan.acciones) o None si no hay registro.
    """
    evidencias = evidencias or {}
    cotizaciones = cotizaciones or {}
    lista = informe(svc)["tareas"]
    tareas = {t["lote"]: t for t in lista}
    orden = {t["lote"]: i for i, t in enumerate(lista)}
    costos = presupuesto(svc, cotizaciones)
    por_lote_uf = {f["lote"]: f for f in costos["lotes"]}
    inventario = svc.inventario.informe(svc)
    cobertura = {e["lote_id"]: e for e in inventario["evaluaciones"]}
    abiertas = {}
    for a in acciones or []:
        if a["estado"] != "cerrada" or a["lote"] not in abiertas:
            abiertas[a["lote"]] = a
    tramos = programa.by_id() if programa is not None else {}
    filas_ciclo = {f["partida"]: f for f in (asignacion or {}).get("ciclos", [])}

    lotes, ciclos = [], []
    # Mismo orden que las gestiones: impacto en el término cuando hay motor.
    for lote in sorted(svc.lotes.values(), key=lambda l: (orden.get(l.id, len(orden)), l.fecha_necesaria, l.id)):
        prov = svc.proveedores[lote.proveedor_id]
        if not reglas.en_riesgo(lote, prov, svc.hoy):
            continue
        disponible = reglas.fecha_disponible(lote, prov, svc.hoy)
        atraso = reglas.dias_atraso(lote, disponible)
        tarea = tareas.get(lote.id, {})
        uf = por_lote_uf.get(lote.id)
        accion = abiertas.get(lote.id)
        lotes.append(dict(
            lote=lote.id, material=lote.material.value, proveedor=prov.nombre,
            estado=reglas.estado(lote, svc.hoy).value, motivo=reglas.motivo(lote, svc.hoy).value,
            fecha_necesaria=lote.fecha_necesaria, entrega_comprometida=lote.fecha_entrega,
            llegada=lote.fecha_llegada, disponible_certificado=disponible,
            atraso_dias=None if atraso is None else max(0, atraso),
            severidad=reglas.severidad(atraso).value,
            evidencias=list(evidencias.get(lote.id, [])),
            gestion=dict(accion=tarea.get("accion"), contacto=tarea.get("responsable"),
                         dato_pendiente=tarea.get("dato_pendiente")),
            plan_accion=None if accion is None else dict(
                id=accion["id"], estado=accion["estado"], responsable=accion["responsable"],
                limite=accion["limite"], vencida=accion["estado"] != "cerrada" and accion["limite"] < svc.hoy),
            cobertura_bodega=cobertura.get(lote.id), sensibilidad=tarea.get("sensibilidad"),
            despacho_minimo=tarea.get("despacho_minimo"),
            presupuesto=None if uf is None else dict(
                base_uf=uf["base_uf"], variacion_uf=uf["variacion_uf"],
                cotizacion=None if uf["cotizacion"] is None else uf["cotizacion"].referencia)))
        for partida in lote.partidas:
            tramo = tramos.get(partida)
            fila = filas_ciclo.get(partida, {})
            demanda = svc.ciclos_acero.get(partida, {}).get("demanda_kg") \
                if lote.material == TipoMaterial.acero and getattr(svc, "ciclos_acero", None) else None
            ciclos.append(dict(
                partida=partida, lote=lote.id, material=lote.material.value,
                inicio_aprobado=None if tramo is None else _fecha(proyecto, tramo.start_h),
                inicio_aprobado_h=None if tramo is None else tramo.start_h,
                disponible_certificado=disponible, demanda_kg=demanda,
                cubierto_bodega_kg=fila.get("cubierto_kg"),
                pendiente_despacho_kg=fila.get("pendiente_despacho_kg")))

    sin_cotizacion = [l["lote"] for l in lotes if l["presupuesto"] and l["presupuesto"]["variacion_uf"] is None]
    return dict(
        fecha=svc.hoy, programa_version=None if programa is None else programa.project_version,
        lotes=lotes, ciclos=ciclos,
        inventario=dict(version=inventario["version"], libre_kg=inventario["libre_kg"],
                        faltantes=inventario["faltantes"], usado_en_calculo=asignacion is not None),
        presupuesto=dict(fuente=costos["fuente"], base_uf=costos["base_uf"], en_riesgo_uf=costos["en_riesgo_uf"],
                         variacion_cotizada_uf=costos["variacion_uf"], lotes_sin_cotizacion=sin_cotizacion,
                         variacion_completa=not sin_cotizacion,
                         nota="UF de 2012, referencia relativa. El valor en riesgo no es pérdida ni costo total."))


def _ejecucion(alt):
    if alt.schedule.verification_status.value != "PASSED":
        return "vetada", ["El verificador independiente rechazó el programa"]
    # el tope del jefe de obra se informa también cuando además falta evidencia (antes se perdía)
    jefe = [r for r in alt.risks if r.startswith("Fuera de las restricciones del jefe de obra")]
    if alt.missing_evidence:
        return "condicionada", [f"Falta {e}" for e in alt.missing_evidence] + jefe
    if not alt.approvable:
        return "condicionada", jefe or ["El orquestador no la marcó como aprobable"]
    return "ejecutable", []


def _costo(alt):
    faltan = [e for e in alt.missing_evidence if e.startswith("cotizacion")]
    if faltan:
        return dict(prima_clp=None, estado="indeterminada",
                    detalle=f"La prima informada ({alt.cost_clp:,} CLP) no incluye {', '.join(faltan)}")
    supuesto = (alt.hypothesis_id or "").startswith("H-expedite")
    return dict(prima_clp=alt.cost_clp, estado="supuesto" if supuesto else "calculada",
                detalle="Prima de despacho urgente de configuración del motor, sin cotización"
                if supuesto else "Costo incremental calculado por el motor")


def _vencidas(svc, propuesta):
    lotes = {}
    for paso in propuesta.trace:
        if paso.get("action") == "entregas_vencidas_sin_recepcion":
            for lot in paso["detail"].get("lots", []):
                partida = lot.split(":", 1)[-1]
                lote = _lote_de_partida(svc, partida) or lot
                lotes.setdefault(lote, []).append(lot)
    return lotes


def ficha(propuesta, ctx, proyecto, svc=None, asignacion=None):
    """Compara las alternativas del orquestador sin cambiar su recomendación."""
    programa = propuesta.original_schedule
    ref = programa.by_id()
    ciclos = ctx["ciclos"]
    vencidas = _vencidas(svc, propuesta) if svc is not None else {}
    alternativas = []
    for alt in propuesta.alternatives:
        tramos = alt.schedule.by_id()
        estado, motivos = _ejecucion(alt)
        fuera = material_fuera_de_plazo(svc, proyecto, alt.schedule, asignacion) if svc is not None else []
        tarde = {f["partida"] for f in fuera}
        if fuera and estado != "vetada":
            estado = "vetada"
            motivos = [*motivos, f"{len(fuera)} partida(s) usan material antes de su disponibilidad: "
                       + ", ".join(f"{f['partida']} ({f['lote']})" for f in fuera[:3])]
        afectados = []
        for c in ciclos:
            t, r = tramos.get(c["partida"]), ref.get(c["partida"])
            if t is None or r is None:
                continue
            inicio = _fecha(proyecto, t.start_h)
            disponible = c["disponible_certificado"]
            afectados.append(dict(
                partida=c["partida"], lote=c["lote"], inicio_aprobado=_fecha(proyecto, r.start_h),
                inicio_alternativa=inicio, desplazamiento_h=t.start_h - r.start_h,
                disponible_certificado=disponible, cubierto_bodega_kg=c["cubierto_bodega_kg"],
                material_a_tiempo=None if disponible is None else c["partida"] not in tarde))
        gestiones = [dict(evidencia=e, responsable=GESTION_EVIDENCIA.get(e, ("Por definir", ""))[0],
                          accion=GESTION_EVIDENCIA.get(e, ("", f"Conseguir {e}"))[1])
                     for e in alt.missing_evidence]
        alternativas.append(dict(
            id=alt.id, nombre=alt.label, ejecucion=estado, motivos=motivos,
            dominada=alt.dominated, recomendada=alt.id == propuesta.recommended_id,
            programa=dict(termino_h=alt.makespan_h, termino=_fecha(proyecto, alt.makespan_h),
                          atraso_vs_aprobado_h=alt.residual_delay_h, recupera_h=alt.recovered_h,
                          cambios=alt.n_changes, perturbacion=alt.disruption,
                          verificacion=alt.schedule.verification_status.value,
                          partidas_abastecimiento=afectados,
                          partidas_desplazadas=sum(a["desplazamiento_h"] != 0 for a in afectados)),
            material_fuera_de_plazo=fuera, presupuesto=_costo(alt), gestiones=gestiones))

    criterio = ("beneficio económico con costo diario evitable" if proyecto.budget.daily_avoidable_cost_clp
                is not None else "plazo, luego costo y luego perturbación")
    rec = next((a for a in alternativas if a["recomendada"]), None)
    provisional = []
    for l in ctx["lotes"]:
        if l["disponible_certificado"] is None:
            provisional.append(f"{l['lote']} no tiene fecha de disponibilidad confirmada")
    for lote, ids in vencidas.items():
        provisional.append(f"{lote}: entrega comprometida vencida sin llegada registrada; el motor la supuso "
                           f"recibida ({len(ids)} consumo(s))")
    if rec is not None:
        for a in alternativas:
            if a["ejecucion"] == "condicionada" and a["programa"]["termino_h"] < rec["programa"]["termino_h"]:
                falta = ", ".join(g["evidencia"] for g in a["gestiones"]) or "confirmación"
                provisional.append(f"{a['id']} ({a['nombre']}) terminaría {rec['programa']['termino_h'] - a['programa']['termino_h']} h "
                                   f"antes, pero falta {falta}")
        if rec["ejecucion"] != "ejecutable":
            provisional.append(f"La opción del orquestador {rec['id']} no es ejecutable: " + "; ".join(rec["motivos"]))
        if rec["dominada"]:
            provisional.append(f"El orquestador marcó {rec['id']} como dominada por una alternativa sin costo confirmado")
    diferencias = []
    if rec is not None:
        for a in alternativas:
            if a is rec or a["ejecucion"] == "vetada":
                continue
            p, q = a["programa"], rec["programa"]
            prima = a["presupuesto"]["prima_clp"]
            diferencias.append(dict(
                id=a["id"], ejecucion=a["ejecucion"],
                termino_h=p["termino_h"] - q["termino_h"],
                prima_clp=None if prima is None or rec["presupuesto"]["prima_clp"] is None
                else prima - rec["presupuesto"]["prima_clp"],
                perturbacion=None if p["perturbacion"] is None or q["perturbacion"] is None
                else p["perturbacion"] - q["perturbacion"],
                cambios=None if p["cambios"] is None or q["cambios"] is None else p["cambios"] - q["cambios"]))

    acciones = [dict(lote=l["lote"], **l["gestion"], plan_accion=l["plan_accion"], evidencias=l["evidencias"])
                for l in ctx["lotes"]]
    for lote in vencidas:
        acciones.append(dict(lote=lote, accion="Confirmar recepción", contacto="Bodega de obra",
                             dato_pendiente="Registrar la llegada o informar el atraso del despacho",
                             plan_accion=None, evidencias=[]))
    decision = dict(recomendada_orquestador=propuesta.recommended_id, criterio_orquestador=criterio,
                    definitiva=(rec is not None and rec["ejecucion"] == "ejecutable" and not provisional
                                and propuesta.status.value == "PROPOSED"),
                    motivos_provisional=provisional,
                    aprueba="Jefe de obra")
    return dict(propuesta_id=propuesta.id, estado_propuesta=propuesta.status.value,
                programa_version=propuesta.source_version, fecha=ctx["fecha"],
                decision=decision, alternativas=alternativas, diferencias_vs_recomendada=diferencias,
                presupuesto_materiales=ctx["presupuesto"], inventario=ctx["inventario"],
                lotes=ctx["lotes"], acciones=acciones, mensaje=mensaje(decision, alternativas, ctx, acciones))


def mensaje(decision, alternativas, ctx, acciones):
    """Resumen para leer en menos de un minuto."""
    lineas = []
    if ctx.get("reevaluacion"):
        lineas.append(f"Recalculado porque llegó: {ctx['reevaluacion']['dato_recibido']}.")
    for l in ctx["lotes"]:
        disp = l["disponible_certificado"] or "sin fecha"
        lineas.append(f"{l['lote']} ({l['material']}, {l['estado']}): necesario {l['fecha_necesaria']}, "
                      f"utilizable {disp}, atraso " + ('desconocido' if l['atraso_dias'] is None
                                  else f"{l['atraso_dias']} día" + ("" if l['atraso_dias'] == 1 else "s")) + ".")
        s = l.get("sensibilidad")
        if s and s["escalones"]:
            limite = s["fecha_limite_sin_impacto"]
            paso = s["escalones"][0]
            lineas.append(f"  {l['lote']}: " + (f"hasta el {limite} no mueve el término; " if limite else "")
                          + f"desde el {paso['desde']} suma {paso['impacto_h']} h al término"
                          + ("" if s["impacto_actual_h"] is None else f" (con la fecha actual: {s['impacto_actual_h']} h)")
                          + ".")
        d = l.get("despacho_minimo")
        if d and d["requiere_anticipo"]:
            evita = ("evita las" if d["impacto_resultante_h"] == 0
                     else f"deja {d['impacto_resultante_h']} h de")
            bodega = ("; falta el corte de bodega para saber cuánto pedir" if d["deficit_kg"] is None
                      else f"; tras bodega faltan {d['deficit_kg']} kg")
            lineas.append(f"  Despacho mínimo {l['lote']}: anticipar {d['kg_anticipados']} kg ({d['ciclos_anticipados']} de "
                          f"{d['ciclos_totales']} ciclos, {d['porcentaje']} %) entregados antes del "
                          f"{d['filas'][0]['entrega_limite']} {evita} {d['impacto_sin_intervencion_h']} h; el resto puede "
                          f"llegar el {d['disponible']}{bodega}.")
    for a in alternativas:
        if a["material_fuera_de_plazo"]:
            f = a["material_fuera_de_plazo"][0]
            lineas.append(f"ADVERTENCIA {a['id']}: programa {f['partida']} el {f['inicio']} y el material de "
                          f"{f['lote']} estará disponible el {f['disponible'] or 'sin fecha'}"
                          + (f" (y {len(a['material_fuera_de_plazo']) - 1} partida(s) más)"
                             if len(a['material_fuera_de_plazo']) > 1 else "") + ". No se puede aprobar.")
    rec = next((a for a in alternativas if a["recomendada"]), None)
    if rec:
        p = rec["programa"]
        lineas.append(f"Opción del orquestador: {rec['id']} {rec['nombre']}, término {p['termino']} "
                      f"({p['atraso_vs_aprobado_h']:+} h vs aprobado), {p['partidas_desplazadas']} partidas de "
                      f"abastecimiento desplazadas, {rec['ejecucion']}.")
    else:
        lineas.append("Ninguna alternativa es ejecutable hoy.")
    otras = [a for a in alternativas if not a["recomendada"] and a["ejecucion"] == "condicionada"]
    for a in otras[:2]:
        lineas.append(f"{a['id']} {a['nombre']}: {a['presupuesto']['detalle']}.")
    pres = ctx["presupuesto"]
    if pres["en_riesgo_uf"] is not None:
        var = pres["variacion_cotizada_uf"]
        lineas.append(f"Materiales en riesgo: {pres['en_riesgo_uf']} UF (2012). Variación por cotizaciones: "
                      + (f"{var} UF" if var is not None else "sin cotizaciones")
                      + ("" if pres["variacion_completa"] else f"; falta cotizar {', '.join(pres['lotes_sin_cotizacion'])}") + ".")
    # Un lote liberado que solo espera su día de uso no tiene gestión pendiente.
    for a in [a for a in acciones if a["accion"]][:4]:
        estado = f" [{a['plan_accion']['estado']}]" if a.get("plan_accion") else " [sin asignar]"
        lineas.append(f"Gestión {a['lote']}: {a['accion']} con {a['contacto']}{estado}.")
    if decision["definitiva"]:
        lineas.append("Ningún dato pendiente cambia la elección entre alternativas"
                      + ("" if pres["variacion_completa"] else " (la cotización faltante afecta a todas por igual)")
                      + ". La aprobación es del jefe de obra.")
    else:
        lineas.append("Recomendación provisional: " + "; ".join(decision["motivos_provisional"][:3]) + ".")
    return "\n".join(lineas)
