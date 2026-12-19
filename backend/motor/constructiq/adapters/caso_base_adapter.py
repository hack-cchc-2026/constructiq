"""Adaptador del caso base del equipo (``data/caso_base.json``) al modelo canonico.

El adaptador NO fija pisos, ciclos, partidas ni recursos: los lee de la seccion
``secuencia_piso_tipo`` (grupos con ``ciclos_por_piso`` y ``partidas_por_ciclo``) y de
``demo``/``recursos``/``cantidades_por_piso_tipo``. Todo lo que el JSON no trae (esperas
de curado, usos de grua, primas, enlace entre pisos) se completa con SUPUESTOS explicitos
y queda en el informe de mapeo con estado NEEDS_CONFIRMATION.

Decisiones de modelacion (ver docs/SPEC.md):
- ``dias`` -> horas productivas = dias x horas laborales por dia del calendario.
- Partidas con "hormig" son hormigonados indivisibles con modos de mezcla/proveedor.
- La espera fisica tras el hormigonado se modela como desfase calendario hacia las
  sucesoras del mismo ciclo; si el hormigonado no tiene sucesoras en su grupo (losas) se
  crea una actividad fisica de curado (enlace con el piso superior).
- ``opciones_para_pareto`` NO se aplican como factores de dias/costo: se convierten en
  hipotesis con mecanismo (cuadrilla adicional, mezcla con acelerante, turno extendido).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import datetime
import os
from pathlib import Path
from typing import Any

from constructiq.adapters.schema_mapper import MappingReport
from constructiq.domain.models import (
    Activity,
    Budget,
    CalendarSpec,
    DataStatus,
    DisruptionEvent,
    EventType,
    ExecutionMode,
    LagBasis,
    Material,
    MaterialUsage,
    ModeCoupling,
    Precedence,
    Project,
    Resource,
    ResourceType,
    ResourceUsage,
    TimeBasis,
)
from constructiq.optimization.scenarios import Hypothesis



def _default_path() -> Path:
    """``data/caso_base.json`` del repo: variable CONSTRUCTIQ_CASO_BASE, o la raiz del repositorio
    (backend/motor/constructiq/adapters -> raiz), o el directorio actual."""
    env = os.environ.get("CONSTRUCTIQ_CASO_BASE")
    if env:
        return Path(env)
    repo = Path(__file__).resolve().parents[4] / "data" / "caso_base.json"
    return repo if repo.exists() else Path("data/caso_base.json")


DEFAULT_PATH = _default_path()

# palabra clave en el id de la partida -> tipo de cuadrilla
KIND_KEYWORDS = [("enfierr", "enf"), ("moldaje", "mol"), ("hormig", "hor"), ("descimbre", "ret"), ("retiro", "ret")]
CREW_NAMES = {"enf": "Cuadrilla enfierradura", "mol": "Cuadrilla moldaje", "hor": "Cuadrilla hormigonado",
              "ret": "Cuadrilla descimbre"}


@dataclass
class CasoBaseAssumptions:
    """Supuestos que el JSON no entrega. Todos se reportan como NEEDS_CONFIRMATION."""

    start: datetime = datetime(2027, 3, 1, 8, 0)
    calendar: CalendarSpec = field(default_factory=CalendarSpec)
    # espera fisica tras hormigonar, por grupo (h continuas). Seccion 8 del enunciado.
    concrete_wait_h: dict[str, int] = field(default_factory=lambda: {"muros": 24, "losas": 48})
    default_concrete_wait_h: int = 24
    # (offset, duracion) de uso de grua en horas productivas, por (grupo, tipo) o por tipo
    crane_use: dict[str, tuple[int, int]] = field(default_factory=lambda: {
        "muros/enf": (0, 2), "muros/mol": (0, 2), "muros/hor": (0, 4), "muros/ret": (6, 2),
        "losas/mol": (0, 4), "losas/enf": (0, 4), "losas/hor": (0, 2)})
    # cuadrillas por especialidad. None: se leen de recursos.cuadrillas del JSON (un total
    # repartido en partes iguales, o un dict {enf|enfierradura: n, ...}); un int o dict aqui manda.
    crews_per_kind: int | dict[str, int] | None = None
    premium_supplier_b_clp_m3: int = 8_000
    premium_accelerant_clp_m3: int = 12_000
    premium_hri_clp_m3: int = 25_000
    curing_temperature_c: float = 18.0  # Antofagasta, supuesto sintetico
    uf_clp: float | None = None  # sin valor UF no se convierten precios
    extra_crew_fixed_cost_clp: int | None = None  # sin cotizacion -> hipotesis exploratoria
    daily_avoidable_cost_clp: int | None = None


def load_caso_base(path: str | Path = DEFAULT_PATH) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _val(x: Any) -> Any:
    return x["valor"] if isinstance(x, dict) and "valor" in x else x


def _kind(task_id: str) -> str | None:
    t = task_id.lower()
    for kw, k in KIND_KEYWORDS:
        if kw in t:
            return k
    return None


def _cycle_map(k: int, c_self: int, c_other: int) -> list[int]:
    """Ciclos del otro grupo de los que depende el ciclo k (asignacion proporcional)."""
    if c_other >= c_self:
        return [j for j in range(c_other) if min(c_self - 1, (j * c_self) // c_other) == k]
    return [min(c_other - 1, (k * c_other) // c_self)]


def build_from_caso_base(data: dict, a: CasoBaseAssumptions | None = None, floors: int | None = None,
                         source_name: str = "caso_base.json") -> tuple[Project, MappingReport, list[Hypothesis]]:
    a = a or CasoBaseAssumptions()
    rep = MappingReport(source_name=source_name)
    src = data.get("fuente_general", "")
    NC = DataStatus.NEEDS_CONFIRMATION

    # ---------------------------------------------------------------- pisos y calendario
    F = floors or _val(data.get("demo", {}).get("pisos_tipo"))
    if not F:
        F = _val(data.get("edificio_real", {}).get("pisos"))
        rep.add(original_field="edificio_real.pisos", normalized_field="floors", original_value=F,
                normalized_value=F, assumption="sin demo.pisos_tipo", status=NC, source=src)
    else:
        rep.add(original_field="demo.pisos_tipo" if not floors else "(parametro)", normalized_field="floors",
                original_value=F, normalized_value=F, source=data.get("demo", {}).get("nota"),
                confidence=1.0 if not floors else 0.9)
    from constructiq.planning.calendar import WorkCalendar
    cal = WorkCalendar(a.calendar, a.start)
    h_day = max(cal.window_lengths) if not cal.is_continuous else 24
    rep.add(original_field="(calendario)", normalized_field="calendar", normalized_value=a.calendar.name,
            assumption="calendario ficticio configurable (seccion 11)", status=NC)
    rep.add(original_field="partidas_por_ciclo[].dias", normalized_field="ExecutionMode.duration_h",
            original_unit="dia laboral", transformed_unit="h productivas",
            assumption=f"1 dia laboral = {h_day} h productivas segun calendario", confidence=0.85, status=NC)

    # ---------------------------------------------------------------- cantidades
    q = data.get("cantidades_por_piso_tipo", {})
    vol = {"muros": _val(q.get("hormigon_muros_m3", 0)) or 0.0,
           "losas": (_val(q.get("hormigon_losas_m3", 0)) or 0.0) + (_val(q.get("hormigon_vigas_m3", 0)) or 0.0)}
    for k in ("hormigon_muros_m3", "hormigon_losas_m3", "hormigon_vigas_m3"):
        if k in q:
            rep.add(original_field=f"cantidades_por_piso_tipo.{k}", normalized_field="Activity.quantity (hormigonado)",
                    original_value=_val(q[k]), original_unit="m3", transformed_unit="m3",
                    source=q[k].get("fuente") if isinstance(q[k], dict) else None,
                    assumption="vigas se hormigonan con la losa" if "vigas" in k else None,
                    confidence=0.9 if "ESTIMADO" not in str(q[k]) else 0.7)
    if "hormigon_escalas_m3" in q:
        rep.skip("cantidades_por_piso_tipo.hormigon_escalas_m3", "escalas no figuran en la secuencia del ciclo tipo",
                 value=_val(q["hormigon_escalas_m3"]))
    steel = _val(q.get("acero_kg"))
    total_vol = sum(vol.values())
    if steel:
        rep.add(original_field="cantidades_por_piso_tipo.acero_kg", normalized_field="MaterialUsage(acero)",
                original_value=steel, original_unit="kg", transformed_unit="kg",
                assumption="reparto entre grupos proporcional al volumen de hormigon (cuantia uniforme, "
                           "consistente con la estimacion de la fuente)", confidence=0.7, status=NC,
                source=q["acero_kg"].get("fuente") if isinstance(q["acero_kg"], dict) else None)
    for k in ("moldaje_muros_m2", "moldaje_losas_m2"):
        if k in q:
            rep.skip(f"cantidades_por_piso_tipo.{k}", "informativo: las duraciones vienen dadas en dias",
                     status=DataStatus.READY, value=_val(q[k]))

    # ---------------------------------------------------------------- secuencia
    seq = data.get("secuencia_piso_tipo", {})
    groups = [(g, seq[g]) for g in seq if isinstance(seq[g], dict) and "partidas_por_ciclo" in seq[g]]
    if not groups:
        raise ValueError("secuencia_piso_tipo sin grupos con partidas_por_ciclo")
    task_group = {t["id"]: g for g, spec in groups for t in spec["partidas_por_ciclo"]}
    cycles = {g: int(spec.get("ciclos_por_piso", 1)) for g, spec in groups}
    for g, spec in groups:
        rep.add(original_field=f"secuencia_piso_tipo.{g}.ciclos_por_piso", normalized_field=f"sectores {g}",
                original_value=cycles[g], normalized_value=cycles[g], source=seq.get("fuente"))
        if spec.get("nota"):
            rep.skip(f"secuencia_piso_tipo.{g}.nota", f"nota textual: {spec['nota']}", status=DataStatus.READY)

    from constructiq.materials.concrete import SYNTHETIC_MIXES, equivalent_release_time
    conv = SYNTHETIC_MIXES["CONV"]
    alt_waits: dict[tuple[str, str], int] = {}

    def waits_for(g: str) -> dict[str, int]:
        base = a.concrete_wait_h.get(g, a.default_concrete_wait_h)
        out = {"CONV_A": base, "CONV_B": base}
        for mode, mix in (("ACEL_A", "ACEL"), ("HRI_B", "HRI")):
            est = equivalent_release_time(conv, SYNTHETIC_MIXES[mix], base, a.curing_temperature_c)
            out[mode] = est.t_release_h or base
            alt_waits[(g, mode)] = out[mode]
        return out

    acts: list[Activity] = []
    prec: list[Precedence] = []
    used_kinds: set[str] = set()
    group_waits = {}
    for g, spec in groups:
        tasks = spec["partidas_por_ciclo"]
        has_concrete = any(_kind(t["id"]) == "hor" for t in tasks)
        if has_concrete:
            group_waits[g] = waits_for(g)
            rep.add(original_field=f"(no informado) espera post-hormigonado {g}", normalized_field="desfase/curado",
                    normalized_value=group_waits[g]["CONV_A"], transformed_unit="h continuas",
                    assumption="supuesto ficticio del enunciado (seccion 8); mezclas alternativas por madurez",
                    status=NC, confidence=0.5)
    for f in range(1, F + 1):
        for g, spec in groups:
            tasks = spec["partidas_por_ciclo"]
            ids_in_group = {t["id"] for t in tasks}
            for c in range(cycles[g]):
                for t in tasks:
                    kind = _kind(t["id"])
                    if kind is None:
                        kind = f"crew_{t['id']}"
                        if f == 1 and c == 0:
                            rep.add(original_field=f"{g}.{t['id']}", normalized_field="Resource",
                                    assumption="tipo de cuadrilla no reconocido: recurso propio", status=NC,
                                    confidence=0.4)
                    used_kinds.add(kind)
                    d = int(round(float(t["dias"]) * h_day))
                    aid = f"P{f:02d}-{g[:3].upper()}{c+1}-{t['id']}"
                    crane = a.crane_use.get(f"{g}/{kind}") or a.crane_use.get(kind)
                    uses = [ResourceUsage(resource_id=kind)]
                    if crane and _cranes(data) > 0:
                        off, dur = crane
                        dur = min(dur, d - off) if off < d else 0
                        if dur > 0:
                            uses.append(ResourceUsage(resource_id="grua", offset_h=off, duration_h=dur))
                    mats = []
                    if kind == "enf" and steel and total_vol:
                        qty = int(round(steel * vol.get(g, 0) / total_vol / cycles[g]))
                        if qty > 0:
                            mats = [MaterialUsage(material_id="acero", quantity=qty)]
                    common = dict(floor=f, sector=f"{g}-{c+1}", location=f"P{f}-{g}-{c+1}",
                                  specialty=f"obra_gruesa_{g}", name=t["id"].replace("_", " "))
                    if kind == "hor":
                        m3 = vol.get(g, 0) / cycles[g] if vol.get(g) else None
                        modes = _concrete_modes(uses, d, m3 or 0.0, a)
                        acts.append(Activity(id=aid, modes=modes, divisible=False, interruptible=False,
                                             quantity=round(m3, 2) if m3 else None, unit="m3", **common))
                    else:
                        acts.append(Activity(id=aid, modes=[ExecutionMode(id="BASE", duration_h=d, resources=uses,
                                                                          materials=mats)],
                                             quantity=mats[0].quantity if mats else None,
                                             unit="kg" if mats else None, **common))
                    # precedencias declaradas
                    for p in t.get("predecesoras", []):
                        if p in ids_in_group:
                            pk = _kind(p)
                            lag = {}
                            if pk == "hor":
                                w = group_waits[g]
                                lag = dict(lag_h=w["CONV_A"], lag_basis=LagBasis.CALENDAR, mode_lags_h=w,
                                           justification="espera fisica antes de descimbrar (supuesto)")
                            prec.append(Precedence(pred=f"P{f:02d}-{g[:3].upper()}{c+1}-{p}", succ=aid, **lag))
                        elif p in task_group:
                            og = task_group[p]
                            for j in _cycle_map(c, cycles[g], cycles[og]):
                                prec.append(Precedence(pred=f"P{f:02d}-{og[:3].upper()}{j+1}-{p}", succ=aid,
                                                       justification=f"{g} ciclo {c+1} sobre {og} ciclo {j+1} "
                                                                     "(asignacion proporcional, supuesto)"))
                        else:
                            rep.add(original_field=f"{g}.{t['id']}.predecesoras", normalized_field="Precedence",
                                    original_value=p, assumption="predecesora inexistente", status=DataStatus.INVALID_INPUT)
                # curado si el hormigonado no tiene sucesoras en su grupo
                for t in tasks:
                    if _kind(t["id"]) != "hor":
                        continue
                    if any(t["id"] in s.get("predecesoras", []) for s in tasks):
                        continue
                    hid = f"P{f:02d}-{g[:3].upper()}{c+1}-{t['id']}"
                    w = group_waits[g]
                    cur = f"P{f:02d}-{g[:3].upper()}{c+1}-curado"
                    acts.append(Activity(id=cur, name=f"espera fisica {g} (curado)", time_basis=TimeBasis.PHYSICAL,
                                         floor=f, sector=f"{g}-{c+1}", location=f"P{f}-{g}-{c+1}",
                                         modes=[ExecutionMode(id=mid, duration_h=w[src_m],
                                                              coupled_to=ModeCoupling(activity_id=hid, mode_ids=srcs))
                                                for mid, src_m, srcs in (("CONV", "CONV_A", ["CONV_A", "CONV_B"]),
                                                                         ("ACEL", "ACEL_A", ["ACEL_A"]),
                                                                         ("HRI", "HRI_B", ["HRI_B"]))]))
                    prec.append(Precedence(pred=hid, succ=cur))
    # enlace entre pisos: el orden de grupos se deduce de las dependencias entre grupos (no del orden
    # de claves del JSON). El grupo base (sin predecesoras externas) del piso f+1 inicia tras los
    # terminales del grupo superior (del que no depende ningun otro) del piso f.
    deps = {g: {task_group[p] for t in spec["partidas_por_ciclo"] for p in t.get("predecesoras", [])
                if p in task_group and task_group[p] != g} for g, spec in groups}
    order: list[str] = []
    pending = sorted(deps)
    while pending:
        nxt = [g for g in pending if deps[g] <= set(order)]
        if not nxt:
            raise ValueError("dependencias circulares entre grupos de partidas")
        order.append(sorted(nxt)[0])
        pending.remove(order[-1])
    spec_of = dict(groups)
    g_first, g_last = order[0], order[-1]
    roots = [t["id"] for t in spec_of[g_first]["partidas_por_ciclo"] if not t.get("predecesoras")]
    last_tasks = spec_of[g_last]["partidas_por_ciclo"]
    term_ids = []
    for t in last_tasks:
        if any(t["id"] in u.get("predecesoras", []) for u in last_tasks):
            continue
        term_ids.append("curado" if _kind(t["id"]) == "hor" else t["id"])
    for f in range(1, F):
        for c in range(cycles[g_first]):
            for r_id in roots:
                for j in _cycle_map(c, cycles[g_first], cycles[g_last]):
                    for tid in term_ids:
                        prec.append(Precedence(pred=f"P{f:02d}-{g_last[:3].upper()}{j+1}-{tid}",
                                               succ=f"P{f+1:02d}-{g_first[:3].upper()}{c+1}-{r_id}",
                                               justification="piso superior sobre losa terminada/curada (supuesto)"))
    rep.add(original_field="(no informado) enlace entre pisos", normalized_field="Precedence",
            assumption=f"{g_first} del piso f+1 inicia tras {g_last} del piso f (curado)", status=NC, confidence=0.7)

    # ---------------------------------------------------------------- recursos
    rec = data.get("recursos", {})
    crews = _val(rec.get("cuadrillas"))
    per_kind, how = _resolve_crews(a.crews_per_kind, crews, sorted(used_kinds))
    rep.add(original_field="recursos.cuadrillas", normalized_field="Resource(CREW)", original_value=crews,
            normalized_value=per_kind, assumption=how,
            source=(rec.get("cuadrillas") or {}).get("fuente") if isinstance(rec.get("cuadrillas"), dict) else None,
            status=NC, confidence=0.6)
    resources = [Resource(id=k, name=CREW_NAMES.get(k, k), capacity=per_kind[k],
                          extra_unit_fixed_cost_clp=a.extra_crew_fixed_cost_clp or 0,
                          extra_units_evidence_required=["cotizacion_subcontrato"]) for k in sorted(used_kinds)]
    n_cranes = _cranes(data)
    if n_cranes:
        resources.append(Resource(id="grua", name=str(rec["gruas"][0].get("modelo", "grua")),
                                  type=ResourceType.EQUIPMENT, capacity=n_cranes))
        rep.add(original_field="recursos.gruas", normalized_field="Resource(grua)", original_value=n_cranes,
                normalized_value=n_cranes, source=rec.get("fuente"))
        rep.add(original_field="(no informado) uso de grua por partida", normalized_field="ResourceUsage(offset,dur)",
                assumption="izajes especificos (seccion 8), no toda la actividad", status=NC, confidence=0.5)
    n_sup = int(_val(rec.get("proveedores_hormigon", 1)) or 1)
    for k in range(min(n_sup, 2)):
        resources.append(Resource(id=f"despacho_{'AB'[k]}", name=f"Despacho hormigon proveedor {'AB'[k]}",
                                  type=ResourceType.SUPPLY, capacity=1))
    rep.add(original_field="recursos.proveedores_hormigon", normalized_field="Resource(SUPPLY)", original_value=n_sup,
            normalized_value=min(n_sup, 2), assumption="un despacho simultaneo por proveedor", status=NC,
            confidence=0.7)
    if n_sup < 2:
        for act in acts:
            for m in act.modes:
                m.resources = [r for r in m.resources if r.resource_id != "despacho_B"]
    for k in ("montacargas", "moldaje"):
        if k in rec:
            rep.skip(f"recursos.{k}", "no modelado como restriccion en esta version", value=rec[k])

    # ---------------------------------------------------------------- precios y opciones
    prices = data.get("precios_unitarios_uf", {})
    if prices:
        if a.uf_clp is None:
            rep.skip("precios_unitarios_uf", "sin valor UF informado no se convierten a CLP (UF 2012, referencia "
                                             "relativa)", status=DataStatus.MISSING_DATA)
        else:
            rep.add(original_field="precios_unitarios_uf", normalized_field="Material.price_per_unit_clp",
                    original_unit="UF", transformed_unit="CLP", assumption=f"UF = {a.uf_clp} CLP", status=NC)
    rep.add(original_field="(no informado) primas de mezclas/proveedor", normalized_field="incremental_cost_clp",
            normalized_value=f"B {a.premium_supplier_b_clp_m3}/m3, acelerante {a.premium_accelerant_clp_m3}/m3, "
                             f"HRI {a.premium_hri_clp_m3}/m3",
            assumption="primas ficticias; requieren cotizacion", status=NC, confidence=0.3)
    hyps: list[Hypothesis] = []
    for opt in data.get("opciones_para_pareto", []):
        oid = opt.get("id", "")
        low = oid.lower()
        h = None
        if "cuadrilla" in low:
            kind = _kind(low) or "mol"
            h = Hypothesis(id=f"H-{oid}", kind="add_crew", label=oid.replace("_", " "),
                           params={"resource_id": kind, "units": 1}, evidence_required=["cotizacion_subcontrato"],
                           rationale="abre un frente adicional de la especialidad")
        elif "acelerante" in low:
            h = Hypothesis(id=f"H-{oid}", kind="material_option", label=oid.replace("_", " "),
                           params={"mode_ids": ["ACEL_A"]},
                           evidence_required=["curva_madurez_calibrada", "aprobacion_ingeniero_calculista"],
                           rationale="adelanta la liberacion por madurez; se propaga por precedencias")
        elif "turno" in low:
            h = Hypothesis(id=f"H-{oid}", kind="extended_shift", label=oid.replace("_", " "),
                           evidence_required=["acuerdo_trabajadores"])
        if h is not None:
            hyps.append(h)
            rep.hypotheses.append({"source_id": oid, "kind": h.kind,
                                   "note": f"factor_dias={opt.get('factor_dias')} y factor_costo={opt.get('factor_costo')} "
                                           "NO se aplican; el efecto lo calcula el motor"})
        elif oid != "base":
            rep.skip(f"opciones_para_pareto.{oid}", "opcion sin mecanismo reconocido")
    for k in ("rendimientos", "resultado_real", "imprevistos_reales_para_la_demo", "validacion", "edificio_real"):
        if k in data and k not in ("edificio_real",):
            rep.skip(k, "contexto/validacion: no se usa para calibrar parametros", status=DataStatus.READY)
    sp = seq
    rep.validation_targets = {
        "duracion_piso_programada_dias": _val(sp.get("duracion_piso_programada_dias")),
        "desfase_entre_pisos_dias": _val(sp.get("desfase_entre_pisos_dias")),
        "pisos_por_mes_proyectado": _val(data.get("rendimientos", {}).get("proyectado", {}).get("pisos_por_mes")),
        "pisos_por_mes_real": _val(data.get("rendimientos", {}).get("real", {}).get("pisos_por_mes")),
    }

    materials = [Material(id="acero", name="Acero de refuerzo", unit="kg", track_inventory=False, quantity_scale=1),
                 Material(id="hormigon", name="Hormigon", unit="m3", track_inventory=False)]
    rep.add(original_field="(no informado) despachos/lotes de acero", normalized_field="MaterialLot",
            assumption="sin lotes: inventario no restringe hasta integrar el modulo de abastecimiento",
            status=NC, confidence=0.0)
    project = Project(
        id="caso_base", name=data.get("nombre", "Caso base"), start=a.start, calendar=a.calendar,
        activities=acts, precedences=prec, resources=resources, materials=materials,
        budget=Budget(limit_clp=None, daily_avoidable_cost_clp=a.daily_avoidable_cost_clp),
        locations=sorted({x.location for x in acts if x.location}),
        metadata={"source": source_name, "fuente_general": src, "floors": F, "cycles": cycles,
                  "hours_per_day": h_day, "alt_waits_h": {f"{g}/{m}": v for (g, m), v in alt_waits.items()},
                  "mapping_status": rep.status.value,
                  "disclaimer": "Supuestos marcados NEEDS_CONFIRMATION en el informe de mapeo."})
    return project, rep, hyps


def _cranes(data: dict) -> int:
    return len(data.get("recursos", {}).get("gruas", []) or [])


def _concrete_modes(uses: list[ResourceUsage], d: int, m3: float, a: CasoBaseAssumptions) -> list[ExecutionMode]:
    def r(sup):
        return uses + [ResourceUsage(resource_id=f"despacho_{sup}")]
    return [
        ExecutionMode(id="CONV_A", name="Convencional proveedor A", duration_h=d, resources=r("A")),
        ExecutionMode(id="CONV_B", name="Convencional proveedor B", duration_h=d, resources=r("B"), enabled=False,
                      incremental_cost_clp=int(round(a.premium_supplier_b_clp_m3 * m3)),
                      evidence_required=["cotizacion_proveedor_B"]),
        ExecutionMode(id="ACEL_A", name="Con acelerante proveedor A", duration_h=d, resources=r("A"), enabled=False,
                      incremental_cost_clp=int(round(a.premium_accelerant_clp_m3 * m3)),
                      evidence_required=["curva_madurez_calibrada", "aprobacion_ingeniero_calculista"]),
        ExecutionMode(id="HRI_B", name="Alta resistencia inicial proveedor B", duration_h=d, resources=r("B"),
                      enabled=False, incremental_cost_clp=int(round(a.premium_hri_clp_m3 * m3)),
                      evidence_required=["cotizacion_proveedor_B", "curva_madurez_calibrada",
                                         "aprobacion_ingeniero_calculista"]),
    ]


def demo_events(project: Project, at_h: int, data: dict | None = None) -> list[DisruptionEvent]:
    """Eventos de demostracion derivados de ``imprevistos_reales_para_la_demo``.

    Las magnitudes NO vienen en el JSON: se declaran como supuestos y con confianza acorde.
    """
    evs = []
    labels = {i.get("tipo"): i for i in (data or {}).get("imprevistos_reales_para_la_demo", [])}
    if "despacho_A" in {r.id for r in project.resources}:
        evs.append(DisruptionEvent(id="EV-HORMIGON-A", type=EventType.RESOURCE_UNAVAILABLE, effective_h=at_h,
                                   source="caso_base.imprevistos.atraso_hormigon",
                                   magnitude={"resource_id": "despacho_A", "start_h": at_h, "end_h": at_h + 72},
                                   evidence=["SUPUESTO demo: proveedor A sin despacho 3 dias"], confidence=0.8,
                                   description=labels.get("atraso_hormigon", {}).get("detalle", "atraso hormigon")))
    evs.append(DisruptionEvent(id="EV-GRUA", type=EventType.RESOURCE_UNAVAILABLE, effective_h=at_h,
                               source="demo", magnitude={"resource_id": "grua", "start_h": at_h + 24,
                                                         "end_h": at_h + 48},
                               evidence=["SUPUESTO demo: mantencion correctiva"], confidence=0.9,
                               description="falla de grua"))
    if "falta_mano_de_obra" in labels:
        evs.append(DisruptionEvent(id="EV-MO", type=EventType.RESOURCE_UNAVAILABLE, effective_h=at_h,
                                   source="caso_base.imprevistos.falta_mano_de_obra",
                                   magnitude={"resource_id": "mol", "start_h": at_h, "end_h": at_h + 40},
                                   evidence=[], confidence=0.5,
                                   description=labels["falta_mano_de_obra"].get("detalle", "")))
    return evs


_KIND_ALIASES = {"enf": "enf", "enfierradura": "enf", "mol": "mol", "moldaje": "mol", "hor": "hor",
                 "hormigon": "hor", "hormigonado": "hor", "ret": "ret", "descimbre": "ret", "retiro": "ret"}


def _resolve_crews(override, from_json, kinds: list[str]) -> tuple[dict[str, int], str]:
    """Cuadrillas por especialidad y como se obtuvieron (para el informe de mapeo)."""
    def norm(d: dict) -> dict[str, int]:
        out = {}
        for k, v in d.items():
            kk = _KIND_ALIASES.get(str(k).lower())
            if kk is None:
                raise ValueError(f"especialidad de cuadrilla desconocida: {k}")
            if not isinstance(v, int) or v < 1:
                raise ValueError(f"cuadrillas de {k} debe ser un entero >= 1")
            out[kk] = v
        missing = [k for k in kinds if k not in out]
        if missing:
            raise ValueError(f"faltan cuadrillas para {missing}")
        return out

    if isinstance(override, dict):
        return norm(override), "cuadrillas por especialidad indicadas en los supuestos"
    if isinstance(override, int):
        return {k: override for k in kinds}, f"{override} cuadrilla(s) por especialidad (supuesto)"
    if isinstance(from_json, dict):
        return norm(from_json), "cuadrillas por especialidad informadas en el JSON"
    if isinstance(from_json, int) and kinds and from_json % len(kinds) == 0 and from_json > 0:
        n = from_json // len(kinds)
        return {k: n for k in kinds}, f"total {from_json} repartido: {n} por especialidad"
    return {k: 1 for k in kinds}, (f"total informado {from_json!r} no divisible entre {len(kinds)} "
                                   "especialidades: se usa 1 por especialidad (confirmar)")


def capacity_cycle_bound(project: Project) -> dict:
    """Cota inferior del intervalo medio sostenible entre pisos por capacidad de recursos
    (cuadrillas y equipos como la grua): T_min >= max_r W_r / C_r, con W_r las horas de uso del
    recurso r por piso. No incluye curado ni precedencias: el intervalo real solo puede ser mayor."""
    hpd = project.metadata.get("hours_per_day", 8)
    floors = sorted({a.floor for a in project.activities if a.floor is not None})
    caps = {r.id: r.capacity for r in project.resources if r.type in (ResourceType.CREW, ResourceType.EQUIPMENT)}
    work: dict[str, float] = {k: 0.0 for k in caps}
    for a in project.activities:
        if a.floor is None:
            continue
        m = a.modes[0]  # modo base (el mas barato): las hipotesis cambian la cota
        for u in m.resources:
            if u.resource_id in work:
                work[u.resource_id] += u.quantity * (u.duration_h or m.duration_h)
    nf = max(1, len(floors))
    per_floor = {k: v / nf / hpd for k, v in work.items()}
    bound = {k: per_floor[k] / caps[k] for k in caps}
    return {"work_days_per_floor": per_floor, "crews": caps, "bound_days_by_resource": bound,
            "t_min_days": max(bound.values()) if bound else None,
            "binding": max(bound, key=bound.get) if bound else None}


def crews_needed(project: Project, target_days: float) -> dict[str, int]:
    """Cuadrillas minimas por especialidad para que la cota de capacidad no supere target_days."""
    import math

    b = capacity_cycle_bound(project)
    return {k: max(1, math.ceil(w / target_days - 1e-9)) for k, w in b["work_days_per_floor"].items()}
    # (incluye equipos: si la grua necesita mas de 1, hay que validarlo con los mentores)


def floor_cycle_metrics(project: Project, schedule) -> dict:
    """Duracion de piso y desfase entre inicios de pisos, en dias laborales (no calibra nada)."""
    from constructiq.planning.calendar import WorkCalendar
    cal = WorkCalendar(project.calendar, project.start)
    hpd = project.metadata.get("hours_per_day", 8)
    by = schedule.by_id()
    floors: dict[int, list[int]] = {}
    for act in project.activities:
        if act.floor is None or act.id not in by:
            continue
        s = by[act.id]
        lo_hi = floors.setdefault(act.floor, [s.start_h, s.end_h])
        lo_hi[0] = min(lo_hi[0], s.start_h)
        if act.time_basis == TimeBasis.LABOR:
            lo_hi[1] = max(lo_hi[1], s.end_h)
    ks = sorted(floors)
    dur = {f: (cal.W(floors[f][1]) - cal.W(floors[f][0])) / hpd for f in ks}
    off = [(cal.W(floors[b][0]) - cal.W(floors[a_][0])) / hpd for a_, b in zip(ks, ks[1:])]
    total_days = (cal.W(schedule.makespan_h) - cal.W(0)) / hpd
    months = schedule.makespan_h / (24 * 30.44)
    return {"floor_duration_days": dur,
            "floor_duration_days_median": sorted(dur.values())[len(dur) // 2] if dur else None,
            "floor_start_offset_days": off,
            "floor_start_offset_days_median": sorted(off)[len(off) // 2] if off else None,
            "total_working_days": total_days,
            "floors_per_month": (len(ks) / months) if months else None}
