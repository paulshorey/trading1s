from datetime import date, timedelta

import numpy as np
from backtest_runner.calendars import load_sessions
from backtest_runner.databento_common import to_ns
from backtest_runner.gc_roll import DELIVERIES, front_table
from strategy_core.market import PRODUCTS, SECOND


def test_gc_hours_are_effective_dated_and_holiday_specific():
    cal, _, sessions = load_sessions(PRODUCTS["GC"], date(2010, 7, 1), date(2015, 9, 21), 0, True)
    by_date = {str(s.trade_date): s.close for s in sessions}
    for day, end in [
        ("2010-07-01", "21:15"),
        ("2010-07-02", "20:15"),
        ("2010-07-06", "21:15"),
        ("2015-09-18", "21:15"),
        ("2015-09-21", "21:00"),
    ]:
        assert by_date[day] == to_ns(day + "T" + end + "Z")
    assert np.all(cal.opens[1:] >= cal.closes[:-1])
    holiday = next(s for s in sessions if s.trade_date == date(2010, 7, 6))
    assert holiday.holiday_segment_date == date(2010, 7, 5)
    assert to_ns("2010-07-05T17:15:00Z") in cal.closes


def test_gc_2021_holiday_intervals_belong_to_tuesday_in_year_and_month():
    product = PRODUCTS["GC"]
    cal, _, year = load_sessions(product, date(2021, 1, 1), date(2021, 12, 31), 0, True)
    by_date = {s.trade_date: s for s in year}
    for sunday, monday, tuesday, offset in [
        ("2021-01-17", "2021-01-18", "2021-01-19", 6),
        ("2021-02-14", "2021-02-15", "2021-02-16", 6),
        ("2021-05-30", "2021-05-31", "2021-06-01", 5),
        ("2021-07-04", "2021-07-05", "2021-07-06", 5),
        ("2021-09-05", "2021-09-06", "2021-09-07", 5),
    ]:
        assert date.fromisoformat(monday) not in by_date
        session = by_date[date.fromisoformat(tuesday)]
        assert session.holiday_segment_date == date.fromisoformat(monday)
        ends = cal.slot_ends(session.open, session.close, SECOND)
        early, late = np.split(ends, np.where(np.diff(ends) != SECOND)[0] + 1)
        assert early[0] - SECOND == to_ns(f"{sunday}T{17 + offset}:00:00Z")
        assert early[-1] == to_ns(f"{monday}T{12 + offset}:00:00Z")
        assert late[0] - SECOND == to_ns(f"{monday}T{17 + offset}:00:00Z")
        assert late[-1] == to_ns(f"{tuesday}T{16 + offset}:00:00Z")
    may_start, may_end = date(2021, 5, 1), date(2021, 5, 31)
    june_end = date(2021, 6, 30)
    _, _, may = load_sessions(product, may_start, may_end, 0, True)
    june_cal, _, june = load_sessions(product, may_end + timedelta(days=1), june_end, 0, True)
    assert may + june == [s for s in year if may_start <= s.trade_date <= june_end]
    early_june = june_cal.slot_ends(june[0].open, june[0].close, SECOND)
    np.testing.assert_array_equal(early_june, cal.slot_ends(june[0].open, june[0].close, SECOND))
    np.testing.assert_array_equal(
        june_cal.slot_ordinals(early_june, SECOND), cal.slot_ordinals(early_june, SECOND)
    )


def test_prior_volume_buffer_and_missing_evidence():
    dates = ["2021-11-22", "2021-11-23", "2021-11-24", "2021-11-26", "2021-11-29", "2021-11-30"]
    sessions = {
        d: dict(intervals=[[to_ns(d), to_ns(d) + 1]], utc_conditions={d: "available"})
        for d in dates
    }
    sessions[dates[-2]]["utc_conditions"][dates[-2]] = "degraded"
    parts = [
        dict(trade_date=d, symbol=s, delivery_month=m, volume=v)
        for d in dates
        for s, m, v in [("GCZ1", "2021-12-01", 1000), ("GCG2", "2022-02-01", 20)]
    ]
    mappings = {
        s: [dict(start_date=date(2021, 1, 1), end_date=date(2022, 1, 1), symbol=str(i))]
        for i, s in enumerate(("GCZ1", "GCG2"), 1)
    }
    rows = front_table(sessions, parts, mappings)["sessions"]
    assert rows[0]["selected"] is None
    assert [r["selected"]["symbol"] for r in rows[1:-1]] == ["GCZ1", "GCG2", "GCG2", "GCG2"]
    assert rows[-1]["reason"] == "incomplete_prior_coverage"
    for m, (intent, notice, last, _) in DELIVERIES.items():
        assert str(date.fromisoformat(m) - timedelta(days=7)) <= intent <= notice < last
