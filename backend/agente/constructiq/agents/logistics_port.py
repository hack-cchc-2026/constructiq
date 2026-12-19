"""Puerto de logistica (contrato con el modulo de abastecimiento de Alexis).

Mientras el modulo real no exista, ``SimulatedLogisticsAdapter`` responde desde los datos
canonicos del proyecto (lotes, proveedores, certificados). Cualquier implementacion real
debe respetar ``LogisticsPort`` y devolver los modelos Pydantic definidos aqui.
"""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel, Field

from constructiq.domain.models import Project
from constructiq.planning.compiled import lot_available_h


class LotInfo(BaseModel):
    lot_id: str
    material_id: str
    quantity: float
    status: str
    expected_arrival_h: int
    available_h: int | None
    certificates_provided: list[str]
    certificates_missing: list[str]
    purchase_order_id: str | None
    supplier_id: str | None


class SupplierStatus(BaseModel):
    supplier_id: str
    name: str
    lead_time_h: int | None
    open_lots: list[str] = Field(default_factory=list)
    delayed_lots: list[str] = Field(default_factory=list)
    notes: str = ""


class StockInfo(BaseModel):
    material_id: str
    unit: str
    released_qty: float
    in_transit_qty: float
    blocked_qty: float
    lots: list[LotInfo]


class LogisticsPort(Protocol):
    def material_stock(self, material_id: str, at_h: int) -> StockInfo: ...
    def supplier_status(self, supplier_id: str) -> SupplierStatus: ...
    def purchase_orders(self, material_id: str | None = None) -> list[LotInfo]: ...
    def quality_certificates(self, lot_id: str) -> LotInfo: ...

    # Opcionales (el servicio los usa si existen):
    #   state_version() -> str | int
    #       version del estado logistico (inventario, reservas, novedades). Se guarda con cada
    #       propuesta; si cambia antes de aprobar, la propuesta vence y debe recalcularse.
    #   on_project_changed(project, schedule) -> None
    #       aviso tras cada aprobacion con el nuevo programa vigente (para conciliar lotes y fechas).


class SimulatedLogisticsAdapter:
    def __init__(self, project: Project):
        self.project = project

    def _lot(self, lot) -> LotInfo:
        mat = self.project.material(lot.material_id)
        return LotInfo(lot_id=lot.id, material_id=lot.material_id, quantity=lot.quantity, status=lot.status.value,
                       expected_arrival_h=lot.expected_arrival_h, available_h=lot_available_h(self.project, lot),
                       certificates_provided=list(lot.certificates_provided),
                       certificates_missing=[c for c in mat.certificates_required if c not in lot.certificates_provided],
                       purchase_order_id=lot.purchase_order_id, supplier_id=lot.supplier_id)

    def material_stock(self, material_id: str, at_h: int) -> StockInfo:
        mat = self.project.material(material_id)
        lots = [self._lot(l) for l in self.project.lots if l.material_id == material_id]
        rel = sum(l.quantity for l in lots if l.available_h is not None and l.available_h <= at_h)
        transit = sum(l.quantity for l in lots if l.available_h is not None and l.available_h > at_h)
        blocked = sum(l.quantity for l in lots if l.available_h is None)
        return StockInfo(material_id=material_id, unit=mat.unit, released_qty=rel, in_transit_qty=transit,
                         blocked_qty=blocked, lots=lots)

    def supplier_status(self, supplier_id: str) -> SupplierStatus:
        sup = next((s for s in self.project.suppliers if s.id == supplier_id), None)
        lots = [l for l in self.project.lots if l.supplier_id == supplier_id]
        return SupplierStatus(supplier_id=supplier_id, name=sup.name if sup else supplier_id,
                              lead_time_h=sup.lead_time_h if sup else None,
                              open_lots=[l.id for l in lots],
                              delayed_lots=[l.id for l in lots if "atraso" in l.notes])

    def purchase_orders(self, material_id: str | None = None) -> list[LotInfo]:
        return [self._lot(l) for l in self.project.lots
                if l.purchase_order_id and (material_id is None or l.material_id == material_id)]

    def quality_certificates(self, lot_id: str) -> LotInfo:
        return self._lot(next(l for l in self.project.lots if l.id == lot_id))
