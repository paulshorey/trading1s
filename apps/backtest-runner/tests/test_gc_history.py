from datetime import date

import numpy as np
from backtest_runner.calendars import load_sessions
from backtest_runner.databento_common import to_ns
from backtest_runner.gc_roll import DELIVERIES, front_table
from strategy_core.market import PRODUCTS


def test_gc_hours_are_effective_dated_and_holiday_specific():
    cal, _, sessions = load_sessions(PRODUCTS["GC"], date(2010, 7, 1), date(2015, 9, 21), 0, True)
    by_date = {str(s.trade_date): s.close for s in sessions}
    for day, end in [
        ("2010-07-01", "21:15"),
        ("2010-07-02", "20:15"),
        ("2010-07-05", "17:15"),
        ("2015-09-18", "21:15"),
        ("2015-09-21", "21:00"),
    ]:
        assert by_date[day] == to_ns(day + "T" + end + "Z")
    assert np.all(cal.opens[1:] >= cal.closes[:-1])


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
    from datetime import timedelta

    for m, (intent, notice, last, _) in DELIVERIES.items():
        assert str(date.fromisoformat(m) - timedelta(days=7)) <= intent <= notice < last
