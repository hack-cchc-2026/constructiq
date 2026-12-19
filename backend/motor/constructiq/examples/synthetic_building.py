"""Generador parametrico del caso base SINTETICO (seccion 8).

Todos los valores son SUPUESTOS FICTICIOS DE DEMOSTRACION, no datos de obra:
duraciones (muros 16/16/8/8 h + espera 24 h; losas 24/24/8 h + espera 48 h),
cuadrillas, grua, proveedores, precios y resistencias. El numero de actividades se
genera dinamicamente: N = F (4M + 4L).

Mecanismo de materiales: la espera antes del descimbre (muros, desfase calendario) y el
curado de losas (actividad fisica con modos acoplados) dependen de la mezcla elegida en
el hormigonado. La alternativa HRI (alta resistencia inicial) calcula su espera con el
metodo de madurez (``materials.concrete``) y queda deshabilitada por defecto (requiere
evidencia: ensayos de calibracion y aprobacion del profesional responsable).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from constructiq.domain.models import (
    Activity,
    Budget,
    CalendarSpec,
    ConstraintNature,
    ExecutionMode,
    LagBasis,
    LotStatus,
    Material,
    MaterialLot,
    MaterialUsage,
    ModeCoupling,
    Precedence,
    Project,
    Resource,
    ResourceType,
    ResourceUsage,
    Supplier,
    TimeBasis,
)


@dataclass
class BuildingParams:
    floors: int = 12
    wall_sectors: int = 5
    slab_sectors: int = 3
    start: datetime = datetime(2027, 3, 1, 8, 0)  # lunes
    crews: dict[str, int] = field(default_factory=lambda: {"enf": 1, "mol": 1, "hor": 1, "ret": 1})
    cranes: int = 1
    wall_hours: dict[str, int] = field(default_factory=lambda: {"ENF": 16, "MOL": 16, "HOR": 8, "RET": 8})
    slab_hours: dict[str, int] = field(default_factory=lambda: {"MOL": 24, "ENF": 24, "HOR": 8})
    wall_wait_h: int = 24  # supuesto ficticio (seccion 8)
    slab_wait_h: int = 48
    # uso de grua (horas productivas, offset) por actividad: izajes especificos
    crane_use: dict[str, tuple[int, int]] = field(default_factory=lambda: {
        "W-ENF": (0, 2), "W-MOL": (0, 2), "W-HOR": (0, 4), "W-RET": (6, 2),
        "L-MOL": (0, 4), "L-ENF": (0, 4), "L-HOR": (0, 2)})
    wall_concrete_m3_per_floor: float = 141.6
    slab_concrete_m3_per_floor: float = 94.9
    steel_kg_per_floor: float = 29000.0
    steel_wall_share: float = 0.6
    floors_per_steel_lot: int = 2
    steel_lot_margin_h: int = 72  # llegada antes del primer consumo planificado
    premium_supplier_b_clp_m3: int = 8_000
    premium_hri_clp_m3: int = 25_000
    hri_wall_wait_h: int | None = None  # None => calculado con modelo de madurez
    hri_slab_wait_h: int | None = None
    budget_limit_clp: int = 60_000_000
    daily_avoidable_cost_clp: int = 1_800_000
    extra_crew_fixed_cost_clp: int = 4_500_000
    with_materials: bool = True


def _hri_waits(p: BuildingParams) -> tuple[int, int]:
    if p.hri_wall_wait_h is not None and p.hri_slab_wait_h is not None:
        return p.hri_wall_wait_h, p.hri_slab_wait_h
    from constructiq.materials.concrete import equivalent_release_time, SYNTHETIC_MIXES
    conv, hri = SYNTHETIC_MIXES["CONV"], SYNTHETIC_MIXES["HRI"]
    w = equivalent_release_time(conv, hri, p.wall_wait_h, temperature_c=15.0)
    s = equivalent_release_time(conv, hri, p.slab_wait_h, temperature_c=15.0)
    return (p.hri_wall_wait_h or w.t_release_h, p.hri_slab_wait_h or s.t_release_h)


def _crane(p: BuildingParams, key: str) -> list[ResourceUsage]:
    if p.cranes <= 0 or key not in p.crane_use:
        return []
    off, dur = p.crane_use[key]
    return [ResourceUsage(resource_id="grua", quantity=1, offset_h=off, duration_h=dur)]


def _concrete_modes(p: BuildingParams, key: str, crew: str, d: int, m3: float) -> list[ExecutionMode]:
    base = [ResourceUsage(resource_id=crew)] + _crane(p, key)
    return [
        ExecutionMode(id="CONV_A", name="Hormigon convencional proveedor A", duration_h=d,
                      resources=base + [ResourceUsage(resource_id="despacho_A")]),
        ExecutionMode(id="CONV_B", name="Hormigon convencional proveedor B", duration_h=d,
                      resources=base + [ResourceUsage(resource_id="despacho_B")],
                      incremental_cost_clp=int(round(p.premium_supplier_b_clp_m3 * m3)), enabled=False,
                      evidence_required=["cotizacion_proveedor_B"],
                      conditions=["cambio de proveedor"]),
        ExecutionMode(id="HRI_B", name="Hormigon alta resistencia inicial proveedor B", duration_h=d,
                      resources=base + [ResourceUsage(resource_id="despacho_B")],
                      incremental_cost_clp=int(round(p.premium_hri_clp_m3 * m3)), enabled=False,
                      evidence_required=["cotizacion_proveedor_B", "curva_madurez_calibrada",
                                         "aprobacion_ingeniero_calculista"],
                      conditions=["liberacion por madurez segun ASTM C1074 (estimacion, no autoriza descimbre)"]),
    ]


def build_project(p: BuildingParams | None = None, project_id: str | None = None) -> Project:
    p = p or BuildingParams()
    F, M, L = p.floors, p.wall_sectors, p.slab_sectors
    hri_wall, hri_slab = _hri_waits(p)
    wall_m3 = p.wall_concrete_m3_per_floor / M
    slab_m3 = p.slab_concrete_m3_per_floor / L
    # cantidades enteras en kg: la conservacion de masa se verifica sin errores de redondeo
    wall_steel = int(round(p.steel_kg_per_floor * p.steel_wall_share / M))
    slab_steel = int(round(p.steel_kg_per_floor * (1 - p.steel_wall_share) / L))
    acts: list[Activity] = []
    prec: list[Precedence] = []

    def steel(q):
        return [MaterialUsage(material_id="acero", quantity=q)] if p.with_materials else []

    def slab_of(j: int) -> int:
        return min(L - 1, (j * L) // M)

    for f in range(1, F + 1):
        for j in range(1, M + 1):
            loc = dict(floor=f, sector=f"M{j}", location=f"P{f}-M{j}", specialty="obra_gruesa_muros")
            ids = {k: f"P{f:02d}-M{j}-{k}" for k in ("ENF", "MOL", "HOR", "RET")}
            acts.append(Activity(id=ids["ENF"], name="Enfierradura muros", quantity=round(wall_steel, 1), unit="kg",
                                 modes=[ExecutionMode(id="BASE", duration_h=p.wall_hours["ENF"],
                                                      resources=[ResourceUsage(resource_id="enf")] + _crane(p, "W-ENF"),
                                                      materials=steel(wall_steel))], **loc))
            acts.append(Activity(id=ids["MOL"], name="Moldaje muros", modes=[
                ExecutionMode(id="BASE", duration_h=p.wall_hours["MOL"],
                              resources=[ResourceUsage(resource_id="mol")] + _crane(p, "W-MOL"))], **loc))
            acts.append(Activity(id=ids["HOR"], name="Hormigonado muros", quantity=round(wall_m3, 2), unit="m3",
                                 divisible=False, interruptible=False,
                                 modes=_concrete_modes(p, "W-HOR", "hor", p.wall_hours["HOR"], wall_m3), **loc))
            acts.append(Activity(id=ids["RET"], name="Retiro moldaje muros", modes=[
                ExecutionMode(id="BASE", duration_h=p.wall_hours["RET"],
                              resources=[ResourceUsage(resource_id="ret")] + _crane(p, "W-RET"))], **loc))
            prec += [Precedence(pred=ids["ENF"], succ=ids["MOL"], justification="secuencia constructiva"),
                     Precedence(pred=ids["MOL"], succ=ids["HOR"], justification="moldaje cerrado antes de hormigonar"),
                     Precedence(pred=ids["HOR"], succ=ids["RET"], lag_h=p.wall_wait_h, lag_basis=LagBasis.CALENDAR,
                                mode_lags_h={"CONV_A": p.wall_wait_h, "CONV_B": p.wall_wait_h, "HRI_B": hri_wall},
                                justification="espera fisica de resistencia antes del descimbre (supuesto ficticio)")]
            if f > 1:
                prec.append(Precedence(pred=f"P{f-1:02d}-L{slab_of(j-1)+1}-CUR", succ=ids["ENF"],
                                       justification="muros del piso superior sobre losa curada"))
        for s in range(1, L + 1):
            loc = dict(floor=f, sector=f"L{s}", location=f"P{f}-L{s}", specialty="obra_gruesa_losas")
            ids = {k: f"P{f:02d}-L{s}-{k}" for k in ("MOL", "ENF", "HOR", "CUR")}
            acts.append(Activity(id=ids["MOL"], name="Moldaje losa", modes=[
                ExecutionMode(id="BASE", duration_h=p.slab_hours["MOL"],
                              resources=[ResourceUsage(resource_id="mol")] + _crane(p, "L-MOL"))], **loc))
            acts.append(Activity(id=ids["ENF"], name="Enfierradura losa", quantity=round(slab_steel, 1), unit="kg",
                                 modes=[ExecutionMode(id="BASE", duration_h=p.slab_hours["ENF"],
                                                      resources=[ResourceUsage(resource_id="enf")] + _crane(p, "L-ENF"),
                                                      materials=steel(slab_steel))], **loc))
            acts.append(Activity(id=ids["HOR"], name="Hormigonado losa", quantity=round(slab_m3, 2), unit="m3",
                                 divisible=False, interruptible=False,
                                 modes=_concrete_modes(p, "L-HOR", "hor", p.slab_hours["HOR"], slab_m3), **loc))
            acts.append(Activity(id=ids["CUR"], name="Espera fisica losa (curado)", time_basis=TimeBasis.PHYSICAL,
                                 modes=[ExecutionMode(id="CONV", duration_h=p.slab_wait_h,
                                                      coupled_to=ModeCoupling(activity_id=ids["HOR"],
                                                                              mode_ids=["CONV_A", "CONV_B"])),
                                        ExecutionMode(id="HRI", duration_h=hri_slab,
                                                      coupled_to=ModeCoupling(activity_id=ids["HOR"],
                                                                              mode_ids=["HRI_B"]))], **loc))
            prec += [Precedence(pred=ids["MOL"], succ=ids["ENF"]),
                     Precedence(pred=ids["ENF"], succ=ids["HOR"]),
                     Precedence(pred=ids["HOR"], succ=ids["CUR"])]
            for j in range(1, M + 1):
                if slab_of(j - 1) == s - 1:
                    prec.append(Precedence(pred=f"P{f:02d}-M{j}-RET", succ=ids["MOL"],
                                           justification="losa apoyada en muros descimbrados del sector (supuesto)"))

    resources = [
        Resource(id="enf", name="Cuadrilla enfierradura", capacity=p.crews.get("enf", 1), cost_per_hour_clp=45_000,
                 extra_unit_fixed_cost_clp=p.extra_crew_fixed_cost_clp,
                 extra_units_evidence_required=["cotizacion_subcontrato"]),
        Resource(id="mol", name="Cuadrilla moldaje", capacity=p.crews.get("mol", 1), cost_per_hour_clp=45_000,
                 extra_unit_fixed_cost_clp=p.extra_crew_fixed_cost_clp,
                 extra_units_evidence_required=["cotizacion_subcontrato"]),
        Resource(id="hor", name="Cuadrilla hormigonado", capacity=p.crews.get("hor", 1), cost_per_hour_clp=40_000,
                 extra_unit_fixed_cost_clp=p.extra_crew_fixed_cost_clp),
        Resource(id="ret", name="Cuadrilla retiro moldaje", capacity=p.crews.get("ret", 1), cost_per_hour_clp=35_000,
                 extra_unit_fixed_cost_clp=p.extra_crew_fixed_cost_clp),
        Resource(id="despacho_A", name="Despacho hormigon proveedor A", type=ResourceType.SUPPLY, capacity=1),
        Resource(id="despacho_B", name="Despacho hormigon proveedor B", type=ResourceType.SUPPLY, capacity=1),
    ]
    if p.cranes > 0:
        resources.append(Resource(id="grua", name="Grua torre", type=ResourceType.EQUIPMENT, capacity=p.cranes,
                                  cost_per_hour_clp=60_000))
    materials = [
        Material(id="acero", name="Acero A630-420H (ficticio)", unit="kg", supplier_ids=["PROV_ACERO"],
                 price_per_unit_clp=1_100, certificates_required=["certificado_calidad_acero"],
                 track_inventory=p.with_materials, quantity_scale=1),
        Material(id="hormigon_conv", name="Hormigon G25 convencional (ficticio)", unit="m3",
                 supplier_ids=["PROV_HA", "PROV_HB"], track_inventory=False,
                 properties={"mix": "CONV"}),
        Material(id="hormigon_hri", name="Hormigon alta resistencia inicial (ficticio)", unit="m3",
                 supplier_ids=["PROV_HB"], track_inventory=False, properties={"mix": "HRI"}),
    ]
    suppliers = [Supplier(id="PROV_HA", name="Hormigones Ficticios A", lead_time_h=48),
                 Supplier(id="PROV_HB", name="Hormigones Ficticios B", lead_time_h=72),
                 Supplier(id="PROV_ACERO", name="Aceros Ficticios", lead_time_h=240)]
    project = Project(
        id=project_id or f"sintetico_{F}p_{M}m_{L}l",
        name=f"Edificio sintetico {F} pisos ({M} sectores muro, {L} sectores losa)",
        start=p.start, calendar=CalendarSpec(), activities=acts, precedences=prec,
        resources=resources, materials=materials, suppliers=suppliers,
        budget=Budget(limit_clp=p.budget_limit_clp, daily_avoidable_cost_clp=p.daily_avoidable_cost_clp),
        locations=sorted({a.location for a in acts if a.location}),
        metadata={"synthetic": True, "generator": "synthetic_building", "params": {
            "floors": F, "wall_sectors": M, "slab_sectors": L, "crews": p.crews, "cranes": p.cranes,
            "wall_wait_h": p.wall_wait_h, "slab_wait_h": p.slab_wait_h,
            "hri_wall_wait_h": hri_wall, "hri_slab_wait_h": hri_slab},
            "expected_activity_count": F * (4 * M + 4 * L),
            "disclaimer": "Datos ficticios de demostracion. No representan una obra real."},
    )
    if p.with_materials:
        project = _plan_steel_lots(project, p)
    return project


def _plan_steel_lots(project: Project, p: BuildingParams) -> Project:
    """Planifica lotes de acero 'justo a tiempo' a partir de un programa sin restriccion de material.

    Representa la planificacion de compras del caso base: cada lote cubre ``floors_per_steel_lot`` pisos
    y llega ``steel_lot_margin_h`` horas antes del primer consumo previsto.
    """
    from constructiq.planning.compiled import compile_project
    from constructiq.planning.heuristic import SerialScheduler, _make_order_fn

    tmp = project.model_copy(deep=True)
    for m in tmp.materials:
        m.track_inventory = False
    cp = compile_project(tmp)
    res = SerialScheduler(cp).run(_make_order_fn(cp, "EST", 0), "EST", 0)
    first_use: dict[int, int] = {}
    qty: dict[int, float] = {}
    for i, pl in res.placements.items():
        a = project.activities[i]
        for mu in a.modes[0].materials:
            g = (a.floor - 1) // p.floors_per_steel_lot
            first_use[g] = min(first_use.get(g, 10**12), pl.cs)
            qty[g] = qty.get(g, 0.0) + mu.quantity
    lots = []
    for g in sorted(first_use):
        f0 = g * p.floors_per_steel_lot + 1
        f1 = min(project.metadata["params"]["floors"], f0 + p.floors_per_steel_lot - 1)
        lots.append(MaterialLot(id=f"ACERO-L{g+1:02d}", material_id="acero", quantity=qty[g],
                                supplier_id="PROV_ACERO", status=LotStatus.IN_TRANSIT,
                                expected_arrival_h=max(0, first_use[g] - p.steel_lot_margin_h),
                                certificates_provided=["certificado_calidad_acero"],
                                purchase_order_id=f"OC-ACERO-{g+1:02d}",
                                notes=f"pisos {f0}-{f1}"))
    project = project.model_copy(update={"lots": lots})
    return project
