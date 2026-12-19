"""Validacion de eventos: entrega vencida no es recepcion; version del evento."""
import pytest

from constructiq.domain.models import DataStatus, DisruptionEvent, EventType, LotStatus
from constructiq.examples.synthetic_building import BuildingParams, build_project
from constructiq.planning.compiled import compile_project
from constructiq.planning.events import overdue_lots, validate_event
from constructiq.planning.heuristic import best_of, run_portfolio, to_schedule


@pytest.fixture(scope="module")
def case():
    p = build_project(BuildingParams(floors=2, floors_per_steel_lot=1))
    cp = compile_project(p)
    s = to_schedule(cp, best_of(run_portfolio(cp, n_orders=2)), "h")
    lot = p.lots[-1]
    uses = sorted((x.start_h, sum(u.quantity for u in p.activity(x.activity_id).mode(x.mode_id).materials
                                  if u.material_id == lot.material_id)) for x in s.activities)
    others = sum(x.quantity for x in p.lots if x.id != lot.id and x.material_id == lot.material_id)
    # primer instante en que el consumo acumulado ya no se cubre sin este lote
    acc, first_use = 0.0, None
    for t, q in uses:
        acc += q
        if acc > others + 1e-9:
            first_use = t
            break
    assert first_use is not None and lot.expected_arrival_h < first_use
    return p, s, lot, first_use


def ev(lot, cut, **mag):
    return DisruptionEvent(id="E", type=EventType.SUPPLY_DELAY, effective_h=cut,
                           magnitude={"lot_id": lot.id, **mag}, evidence=["guia"], confidence=0.9)


def test_overdue_in_transit_lot_can_be_delayed(case):
    p, s, lot, first_use = case
    cut = lot.expected_arrival_h + 1  # fecha prevista vencida, material aun sin consumir
    assert cut < first_use and lot.id in overdue_lots(p, cut)
    v = validate_event(p, ev(lot, cut, new_arrival_h=cut + 48), s)
    assert v.status == DataStatus.READY, v.issues


def test_overdue_lot_new_arrival_must_be_after_cut(case):
    p, s, lot, _ = case
    cut = lot.expected_arrival_h + 10
    v = validate_event(p, ev(lot, cut, delay_h=2), s)
    assert v.status == DataStatus.INVALID_INPUT and "posterior al corte" in v.issues[0]


def test_overdue_lot_already_consumed_needs_confirmation_of_receipt(case):
    p, s, lot, first_use = case
    cut = first_use + 1
    v = validate_event(p, ev(lot, cut, new_arrival_h=cut + 48), s)
    assert v.status == DataStatus.INVALID_INPUT and "ya consumio" in v.issues[0]


def test_lot_on_site_cannot_be_dispatch_delayed(case):
    p, s, lot, _ = case
    q = p.model_copy(deep=True)
    next(x for x in q.lots if x.id == lot.id).status = LotStatus.RECEIVED
    v = validate_event(q, ev(lot, 0, delay_h=24), s)
    assert v.status == DataStatus.INVALID_INPUT and "en obra" in v.issues[0]


def test_event_from_previous_version_needs_confirmation(case):
    p, s, lot, _ = case
    e = ev(lot, 0, delay_h=24).model_copy(update={"base_version": p.version - 1 if p.version > 1 else 99})
    v = validate_event(p, e, s)
    assert v.status == DataStatus.NEEDS_CONFIRMATION and "version" in v.issues[0]
    ok = ev(lot, 0, delay_h=24).model_copy(update={"base_version": p.version})
    assert validate_event(p, ok, s).status == DataStatus.READY
