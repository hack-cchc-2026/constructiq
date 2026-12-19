"""Adaptador opcional del contrato de ConstructIQ 3bf2579."""
from datetime import timedelta

from constructiq.agents.logistics_port import SimulatedLogisticsAdapter, StockInfo


class StockConCobertura(StockInfo):
    cobertura_bodega: dict | None = None
    estado_bodega: str


def revision_abastecimiento(servicio):
    """Estado de abastecimiento que debe seguir vigente para aprobar (fecha, novedades e
    inventario). Es la misma revision que usa Integracion._revision, sin la version del programa."""
    return (servicio.hoy, len(servicio.novedades), len(servicio.inventario.historial))


class PuertoAbastecimiento(SimulatedLogisticsAdapter):
    """Conserva lotes, OC y certificados del proyecto sin duplicar el saldo de bodega."""

    def __init__(self, workspace, servicio, material_acero):
        self.workspace = workspace
        self.servicio = servicio
        self.material_acero = material_acero

    @property
    def project(self):
        return self.workspace.project

    def state_version(self):
        """Contrato opcional de LogisticsPort: el motor guarda esta version con cada propuesta y
        rechaza aprobarla si cambio, tambien cuando se llama a ReplanningService.approve directo."""
        # Sin tomar servicio.lock: el motor la consulta con su propio candado tomado y
        # Integracion.proponer toma los candados en el orden inverso (evita un bloqueo mutuo).
        return "|".join(map(str, revision_abastecimiento(self.servicio)))

    def material_stock(self, material_id: str, at_h: int) -> StockInfo:
        stock = super().material_stock(material_id, at_h)
        if material_id != self.material_acero:
            return stock
        fecha = (self.project.start + timedelta(hours=at_h)).date()
        with self.servicio.lock:
            cobertura = None
            if stock.unit != "kg":
                estado = "unidad_incompatible"
            elif fecha != self.servicio.hoy:
                estado = "fecha_no_coincide"
            else:
                cobertura = self.servicio.inventario.informe(self.servicio)
                estado = "solicitar_evidencia" if cobertura["faltantes"] else "disponible"
        return StockConCobertura(**stock.model_dump(), cobertura_bodega=cobertura,
                                 estado_bodega=estado)


    def supply_context(self) -> dict:
        """Contrato opcional propuesto: lotes en riesgo, ciclos, disponibilidad certificada,
        presupuesto y gestiones del día, sobre el programa vigente del workspace."""
        from .comparacion import _hora, contexto
        from .ciclos import asignar_ciclos
        svc = self.servicio
        with svc.lock:
            proyecto, programa = self.project, self.workspace.approved
            asignacion = None
            if programa is not None and getattr(svc, "ciclos_acero", None):
                corte = max(proyecto.status_h, _hora(proyecto, svc.hoy))
                try:
                    asignacion = asignar_ciclos(svc, proyecto, programa, corte)
                except ValueError:
                    # Sin corte válido se mantienen desconocidas las cantidades por ciclo.
                    pass
            return contexto(svc, proyecto, programa, asignacion=asignacion,
                            evidencias=getattr(svc, "evidencias_vigentes", dict)())


    def minimum_dispatch(self, lot_id: str) -> dict:
        """Contrato con el orquestador: despacho mínimo urgente de un lote, solo consulta.

        Separa lo calculado de lo que falta: kg anticipados, déficit tras bodega (null si no hay
        corte vigente), fechas límite por ciclo, verificación del motor, supuestos y datos
        pendientes con su motivo. La decisión es del jefe de obra."""
        from . import reglas
        svc = self.servicio
        with svc.lock:
            lote = svc.lote(lot_id)  # LoteNoEncontrado si no existe
            prov = svc.proveedores[lote.proveedor_id]
            calcular = getattr(svc, "despacho_minimo", None)
            d = calcular(lot_id) if calcular else None
            en_riesgo = reglas.en_riesgo(lote, prov, svc.hoy)
            evidencias = getattr(svc, "evidencias_vigentes", dict)().get(lot_id, [])
            pendientes = []
            disponible = reglas.fecha_disponible(lote, prov, svc.hoy)
            if lote.material.value != "acero":
                estado = "no_aplica"
            elif calcular is None:
                estado = "sin_motor"
                pendientes.append(dict(dato="motor", motivo="Sin programa del motor no se puede medir el "
                                                             "impacto en el término"))
            elif disponible is None:
                estado = "sin_fecha"
                pendientes.append(dict(dato="disponibilidad", motivo=(
                    f"{lot_id} no tiene fecha de uso conocida: confirmar certificado, llegada o reposición "
                    "con el proveedor")))
            elif d is None:
                estado = "sin_partidas_pendientes"
            else:
                estado = "requiere_anticipo" if d["requiere_anticipo"] else "no_requiere_anticipo"
                if d["requiere_anticipo"] is None:
                    estado = "sin_verificar"
            gestion = reglas.estado_gestion_despacho(d, lote, svc.hoy) if d else estado
            if gestion == "sin_verificar":
                pendientes.append(dict(dato="motor", motivo="Revisar el impacto y la verificación del programa"))
            elif gestion == "requiere_inventario":
                pendientes += [dict(dato="inventario", motivo=m) for m in d["pendientes"]]
            elif gestion == "plazo_vencido":
                pendientes.append(dict(dato="stock_certificado", motivo="Confirmar acero ya certificado"))
            if en_riesgo and reglas.estado(lote, svc.hoy).value != "liberado" and not evidencias:
                pendientes.append(dict(dato="evidencia", motivo=f"Falta respaldo del atraso de {lot_id} "
                                                                "(referencia del proveedor o de bodega)"))
            filas = (d or {}).get("filas", [])
            return dict(
                lot_id=lot_id, material=lote.material.value, estado=estado, estado_gestion=gestion, en_riesgo=en_riesgo,
                fecha_disponible=disponible,
                fecha_disponible_confirmada=reglas.fecha_disponible_confirmada(lote),
                impacto_sin_intervencion_h=(d or {}).get("impacto_sin_intervencion_h"),
                kg_totales=(d or {}).get("kg_totales"), ciclos_totales=(d or {}).get("ciclos_totales"),
                kg_anticipados=(d or {}).get("kg_anticipados"),
                ciclos_anticipados=(d or {}).get("ciclos_anticipados"),
                porcentaje_anticipado=(d or {}).get("porcentaje"),
                inventario_conocido=bool(d) and not svc.inventario.informe(svc)["faltantes"],
                deficit_tras_bodega_kg=(d or {}).get("deficit_kg"),
                fechas_limite=[dict(partida=f["partida"], kg=f["demanda_kg"], uso=f["uso"],
                                    entrega_limite=f["entrega_limite"],
                                    cubierto_bodega_kg=f["cubierto_bodega_kg"],
                                    solo_stock_certificado=f["solo_certificado"]) for f in filas],
                impacto_resultante_h=(d or {}).get("impacto_resultante_h"),
                verificado=(d or {}).get("verificado"),
                supuestos=[s for s in [(d or {}).get("supuesto")] if s],
                pendientes=pendientes, evidencias=list(evidencias),
                decision="Solo consulta: no cambia el programa. La aprobación es del jefe de obra.")


def conectar(workspace, servicio, material_acero="acero"):
    workspace.logistics = PuertoAbastecimiento(workspace, servicio, material_acero)
    return workspace.logistics
