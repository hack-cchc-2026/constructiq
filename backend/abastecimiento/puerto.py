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
        from .comparacion import contexto
        with self.servicio.lock:
            return contexto(self.servicio, self.project, self.workspace.approved)


def conectar(workspace, servicio, material_acero="acero"):
    workspace.logistics = PuertoAbastecimiento(workspace, servicio, material_acero)
    return workspace.logistics
