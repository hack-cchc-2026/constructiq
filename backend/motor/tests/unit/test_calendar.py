from datetime import datetime

from hypothesis import given, settings
from hypothesis import strategies as st

from constructiq.domain.models import CalendarSpec, WorkWindow
from constructiq.planning.calendar import WorkCalendar

MON8 = datetime(2027, 3, 1, 8)  # lunes 08:00


def cal(start=MON8, spec=None):
    return WorkCalendar(spec or CalendarSpec(), start)


def test_friday_noon_plus_8_productive_hours_ends_monday_noon():
    c = cal()
    fri_noon = 4 * 24 + 4  # desde lunes 08:00
    assert c.is_working(fri_noon)
    end = c.labor_end(fri_noon, 8)
    assert end == fri_noon + 72  # lunes 12:00


def test_physical_48h_from_friday_16_ends_sunday_16_next_labor_monday_8():
    c = cal()
    fri16 = 4 * 24 + 8
    e = fri16 + 48  # proceso fisico continuo
    assert e == 6 * 24 + 8  # domingo 16:00
    nxt = c.T_start(c.W(e))
    assert nxt == 7 * 24  # lunes 08:00


def test_indivisible_8h_only_starts_at_8am():
    c = cal()
    res = c.allowed_start_residues(8)
    assert len(res) == 5  # una por dia laboral
    assert all(c.T_start(r - c.w0 if r >= c.w0 else r - c.w0 + c.P) % 24 == 0 for r in res)


def test_continuous_calendar_is_identity():
    c = WorkCalendar(CalendarSpec.always(), datetime(2027, 1, 4))
    for t in range(0, 500, 7):
        assert c.W(t) == t and c.T_start(t) == t and c.T_end(t + 1) == t + 1


@settings(max_examples=200, deadline=None)
@given(st.integers(0, 3000), st.integers(1, 60), st.integers(0, 6), st.integers(0, 23))
def test_productive_duration_property(t, d, wd, hr):
    """sum_{t=s}^{e-1} A(t) = d, s laboral y e-1 laboral, para cualquier fase de inicio."""
    start = datetime(2027, 3, 1 + wd, hr)
    c = WorkCalendar(CalendarSpec(), start)
    s = c.T_start(c.W(t))
    e = c.T_end(c.W(t) + d)
    assert s >= t and c.is_working(s) and c.is_working(e - 1)
    assert sum(1 for h in range(s, e) if c.is_working(h)) == d


@settings(max_examples=100, deadline=None)
@given(st.integers(0, 5000))
def test_W_and_T_start_are_inverse(w):
    spec = CalendarSpec(weekly_windows={0: [WorkWindow(start_hour=7, end_hour=12), WorkWindow(start_hour=13, end_hour=17)],
                                        2: [WorkWindow(start_hour=22, end_hour=24)], 3: [WorkWindow(start_hour=0, end_hour=6)],
                                        5: [WorkWindow(start_hour=8, end_hour=13)]})
    c = WorkCalendar(spec, datetime(2027, 3, 3, 15))
    assert c.W(c.T_start(w)) == w
    assert c.W(c.T_end(w + 1)) == w + 1
