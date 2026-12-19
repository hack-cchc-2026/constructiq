"""Oraculo matematico minimo (verificable a mano).

Actividades (calendario continuo 24/7, Delta t = 1 h):
    A      4 h  Equipo  -
    B      4 h  Equipo  -
    Cola A 4 h  -       A
    Cola B 3 h  -       B
Un unico equipo. Programa original: A en 0, B en 4  -> termino 11 h.
Contingencia: el insumo de A llega en t=5. Despacho prioritario (modo EXPRESS de A)
lo deja disponible en t=2 por 100.000 CLP.

Demostracion (C = termino del proyecto):
* Original: A[0,4) B[4,8) ColaA[4,8) ColaB[8,11) -> C=11.
* Mantener orden con atraso: A[5,9) B[9,13) ColaA[9,13) ColaB[13,16) -> C=16.
* Optimo sin prima: el equipo es unario; si A va primero A>=5 => B>=9 => C>=16.
  Si B va primero: B[0,4), A>=max(5,4)=5, ColaA termina >=13, ColaB termina 7 -> C=13.
  Cota: ColaA termina >= 5+4+4 = 13 en cualquier programa => 13 es optimo.
* Optimo con prima: A>=2. B primero: B[0,4), A[4,8), ColaA[8,12) -> 12.
  A primero: A[2,6), B[6,10), ColaB[10,13) -> 13. Cota: si B primero A>=4 => C>=12;
  si A primero B>=6 => C>=13. Por lo tanto 12 es optimo (costo 100.000 CLP).
"""

from __future__ import annotations

from datetime import datetime

from constructiq.domain.models import (
    Activity,
    CalendarSpec,
    ExecutionMode,
    LotStatus,
    Material,
    MaterialLot,
    MaterialUsage,
    Precedence,
    Project,
    Resource,
    ResourceUsage,
)

START = datetime(2027, 1, 4, 0, 0)  # lunes 00:00


def oracle_project(contingency: bool = False, allow_express: bool = False,
                   budget_limit: int | None = None) -> Project:
    lot_time = 5 if contingency else 0
    a_modes = [ExecutionMode(id="NORMAL", duration_h=4,
                             resources=[ResourceUsage(resource_id="equipo")],
                             materials=[MaterialUsage(material_id="insumo_A", quantity=1)])]
    a_modes.append(ExecutionMode(id="EXPRESS", duration_h=4, enabled=allow_express,
                                 resources=[ResourceUsage(resource_id="equipo")],
                                 materials=[MaterialUsage(material_id="insumo_A_express", quantity=1)],
                                 incremental_cost_clp=100_000,
                                 notes="despacho prioritario: reduce 3 h la espera"))
    acts = [
        Activity(id="A", modes=a_modes),
        Activity(id="B", modes=[ExecutionMode(id="M", duration_h=4, resources=[ResourceUsage(resource_id="equipo")])]),
        Activity(id="ColaA", modes=[ExecutionMode(id="M", duration_h=4)]),
        Activity(id="ColaB", modes=[ExecutionMode(id="M", duration_h=3)]),
    ]
    lots = [MaterialLot(id="lote_A", material_id="insumo_A", quantity=1, status=LotStatus.IN_TRANSIT,
                        expected_arrival_h=lot_time)]
    if contingency:
        lots.append(MaterialLot(id="lote_A_express", material_id="insumo_A_express", quantity=1,
                                expected_arrival_h=lot_time - 3))
    return Project(
        id="oracle", name="Oraculo minimo", start=START, calendar=CalendarSpec.always(),
        activities=acts,
        precedences=[Precedence(pred="A", succ="ColaA"), Precedence(pred="B", succ="ColaB")],
        resources=[Resource(id="equipo", capacity=1)],
        materials=[Material(id="insumo_A", unit="u", quantity_scale=1),
                   Material(id="insumo_A_express", unit="u", quantity_scale=1)],
        lots=lots,
        metadata={"synthetic": True},
    ).model_copy(update={"budget": __import__("constructiq.domain.models", fromlist=["Budget"]).Budget(
        limit_clp=budget_limit)})


def oracle_reference_schedule():
    from constructiq.domain.models import Schedule, ScheduledActivity
    acts = [ScheduledActivity(activity_id="A", mode_id="NORMAL", start_h=0, end_h=4),
            ScheduledActivity(activity_id="B", mode_id="M", start_h=4, end_h=8),
            ScheduledActivity(activity_id="ColaA", mode_id="M", start_h=4, end_h=8),
            ScheduledActivity(activity_id="ColaB", mode_id="M", start_h=8, end_h=11)]
    return Schedule(project_id="oracle", project_version=1, method="reference", activities=acts, makespan_h=11)
