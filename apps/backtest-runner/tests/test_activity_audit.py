import json
from datetime import date, timedelta
from types import SimpleNamespace

import numpy as np
import pytest
from backtest_runner import activity_audit as audit
from backtest_runner.databento_common import to_ns
from strategy_core.market import SECOND


def test_observed_gaps_cross_midnight_and_preserve_empty_and_degraded_days(tmp_path, monkeypatch):
    first = date(2021, 1, 4)
    next_day = first + timedelta(days=1)
    last = first + timedelta(days=3)
    start = to_ns(str(first))
    job = dict(
        product="GC",
        job_id="fixture",
        file=str(tmp_path / "data"),
        start=str(first),
        end_exclusive=str(last),
    )
    (tmp_path / "manifest.json").write_text(json.dumps({"files": []}))
    (tmp_path / "condition.json").write_text(
        json.dumps(
            [
                {"date": str(first), "condition": "available"},
                {"date": str(next_day), "condition": "degraded"},
            ]
        )
    )
    monkeypatch.setattr(audit, "jobs", lambda: [job])
    monkeypatch.setattr(audit, "read_job", lambda path, verify: job if verify else None)
    store = SimpleNamespace(
        mappings={
            "GCG1": [dict(start_date=first, end_date=last, symbol="1")],
            "GCJ1": [dict(start_date=first, end_date=next_day, symbol="2")],
            "GCG1-GCJ1": [dict(start_date=next_day, end_date=last, symbol="2")],
        }
    )
    monkeypatch.setattr(audit, "open_job", lambda j: store)
    dtype = [("ts_event", "i8"), ("instrument_id", "i8"), ("volume", "i8")]
    rows = np.array(
        [
            (start + offset * SECOND, i, 1)
            for offset, i in [
                (86340, 1),
                (86340, 2),
                (86399, 2),
                (86430, 1),
                (86460, 2),
                (86461, 1),
            ]
        ],
        dtype=dtype,
    )
    store.to_ndarray = lambda count: iter([rows[:2], rows[2:4], rows[4:]])
    edition = dict(
        product="GC",
        source="fixture",
        calendar_source="fixture",
        known_at="2020-01-01",
        first_ordinal=1,
        tick_size_fixed=1,
        multiplier=1,
        deliveries={},
        observed_delivery_months={},
        sessions={
            str(next_day): [
                ["2021-01-04T23:59Z", "2021-01-05T00:01Z"],
                ["2021-01-05T00:02Z", "2021-01-05T00:03Z"],
            ]
        },
    )
    path = tmp_path / "edition.json"
    path.write_text(json.dumps(edition))
    records = list(audit.activity_report("GC", first, last, 30, path))
    days = [r for r in records if r["kind"] == "utc_day"]
    assert [d["outright_bars"] for d in days] == [3, 2, 0]
    assert [d["observed_seconds"] for d in days] == [2, 2, 0]
    assert days[-1]["first_bar_utc"] is None and days[-1]["dataset_condition"] == "unknown"
    gaps = [r for r in records if r["kind"] == "no_record_gap"]
    assert [r["seconds"] for r in gaps] == [86340, 58, 30, 30, 172738]
    assert gaps[0]["touches_range_start"] and gaps[-1]["touches_range_end"]
    assert gaps[-1]["dataset_conditions"] == ["degraded", "unknown"]
    segments = [r for r in records if r["kind"] == "scheduled_segment"]
    assert segments[0]["first_bar_utc"] == "2021-01-04T23:59:00Z"
    assert segments[0]["last_bar_utc"] == "2021-01-05T00:00:30Z"
    assert segments[1]["observed_seconds"] == 0 and segments[1]["last_bar_utc"] is None
    assert records[-1] == dict(
        kind="complete", observed_seconds=4, observed_seconds_between_segments=1
    )
    store.to_ndarray = lambda count: iter([])
    records = list(audit.activity_report("GC", first, last))
    [empty] = [r for r in records if r["kind"] == "no_record_gap"]
    assert (
        empty["seconds"] == 3 * 86400
        and empty["touches_range_start"]
        and empty["touches_range_end"]
    )


def test_duplicate_or_ambiguous_product_activity_fails_closed():
    today = date(2021, 1, 5)
    interval = (today, today + timedelta(days=1), "GCG1")
    row = np.array(
        [(0, 1, 1)], dtype=[("ts_event", "i8"), ("instrument_id", "i8"), ("volume", "i8")]
    )
    with pytest.raises(ValueError, match="Duplicate"):
        audit.outright_seconds("GC", today, np.repeat(row, 2), {1: [interval]})
    for intervals in [[], [interval, (*interval[:2], "GCJ1")]]:
        with pytest.raises(ValueError, match="dated mapping"):
            audit.outright_seconds("GC", today, row, {1: intervals})
