from datetime import date, datetime

import numpy as np
import pytest
from backtest_runner.gc_roll import front_table
from backtest_runner.reference_source import source_editions
from backtest_runner.session_pilot import mark_unobserved
from backtest_runner.source_edition import validate_edition
from strategy_core import calendar_features as cf
from strategy_core import reference_calendar as rc


def ns(value):
    return int(datetime.fromisoformat(value).timestamp()) * rc.NS


def test_calendar_features_keep_precision_scope_and_single_step_parity():
    events = ["fomc_statement", "first_notice_gc", "metals_halt"]
    ends = np.array(
        [
            ns(t)
            for t in (
                "2020-03-15T20:59:59Z",
                "2020-03-15T21:00:00Z",
                "2021-01-29T06:00:00Z",
                "2021-11-03T18:00:00Z",
                "2026-02-25T18:00:02Z",
            )
        ]
    )
    tables = {"segments": np.array([[ends[0], ends[-1]]])}
    bounds = {}
    for event in events:
        bounds[event], tables[event] = cf.event_table(event)
    clocks = cf.evaluate(ends, tables, bounds, events)
    for event in events:
        since, until = rc.distances(ends, event)
        np.testing.assert_equal(clocks[event + ".since"], since)
        np.testing.assert_equal(clocks[event + ".until"], until)
    assert clocks["first_notice_gc.since_approx"][2] == 1
    assert clocks["fomc_statement.until"][0] > 86400
    assert clocks["fomc_statement.since"][1] == 0
    assert clocks["metals_halt.since"][-1] == 0
    assert np.isnan(clocks["metals_halt.until"]).all()
    assert rc.applies("metals_halt", "GC") and not rc.applies("metals_halt", "CL")
    for i in range(len(ends)):
        one = cf.evaluate(ends[i : i + 1], tables, bounds, events)
        for key, values in one.items():
            np.testing.assert_equal(values, clocks[key][i : i + 1])


def test_calendar_entry_rule_preserves_missing_and_approximate_releases():
    clocks = {name: np.full(5, np.nan) for name in cf.columns(cf.RELEASES)}
    clocks["close_until"] = np.array([300, 301, 301, 301, np.nan])
    clocks["us_cpi.until"] = np.array([np.nan, 0, 0, np.nan, np.nan])
    clocks["us_cpi.until_approx"] = np.array([np.nan, 1, 0, np.nan, np.nan])
    assert cf.entry_allowed(clocks).tolist() == [False, True, False, True, False]


def test_reference_shards_anchor_tick_changes_and_coverage():
    first, second = list(source_editions("6E", date(2016, 1, 8), date(2016, 1, 11)))
    assert first["tick_size_fixed"] == 100000 and second["tick_size_fixed"] == 50000
    assert second["previous_trade_date"] == "2016-01-08"
    _, _, cal, sessions = validate_edition(first)
    session = sessions[0]
    ends = cal.slot_ends(session.open, session.close, rc.NS)
    assert second["first_ordinal"] == first["first_ordinal"] + len(ends)
    gc = next(source_editions("GC", date(2021, 1, 4), date(2021, 1, 4)))
    assert gc["first_ordinal"] == 235107901
    ends = np.arange(1, 7, dtype=np.int64) * rc.NS
    rows = np.zeros((6, 6), dtype=np.int64)
    mark_unobserved(rows, ends, {"unknown_intervals": [[2 * rc.NS, 4 * rc.NS]]})
    assert rows[:, 5].tolist() == [0, 0, 1, 1, 0, 0]
    info = {"intervals": [[0, 6 * rc.NS]], "utc_conditions": {"1970-01-01": "available"}}
    table = front_table(
        {"1970-01-01": dict(info, unknown_intervals=[[0, 2 * rc.NS]]), "1970-01-02": info}, [], {}
    )
    assert table["sessions"][1]["reason"] == "incomplete_prior_coverage"
    with pytest.raises(ValueError, match="No scheduled"):
        list(source_editions("RTY", date(2010, 6, 7), date(2010, 6, 8)))


def test_clock_dataset_pins_source_sessions_and_rejects_mutation(tmp_path, monkeypatch):
    from backtest_runner import reference_clocks
    from backtest_runner.session_pilot import digest

    source = tmp_path / "source"
    source.mkdir()
    (source / "manifest.json").write_text("fixture")
    d = date(2021, 11, 26)
    segments = rc.segments("GC", d, d)
    pairs = [[int(t.timestamp()) * rc.NS for t in (s.open, s.close)] for s in segments]
    meta = {"sessions": {str(d): {"intervals": pairs}}}
    monkeypatch.setattr(
        reference_clocks, "verified_source", lambda _: (meta, {"product": "GC"}, {}, {})
    )
    original_types = rc.event_types()
    monkeypatch.setattr(
        rc, "event_types", lambda: {"fomc_statement": original_types["fomc_statement"]}
    )
    out = tmp_path / "clocks"
    publication = reference_clocks.publish(source, out)
    assert reference_clocks.publish(source, out) == publication
    path = next(out.glob("*/manifest.json"))
    clocks = reference_clocks.ClockDataset(path, digest(source / "manifest.json"), "GC")
    end = np.array([pairs[0][1]])
    assert clocks.at(str(d), end)["close_until"][0] == 0
    with pytest.raises(ValueError, match="break"):
        clocks.at(str(d), end + rc.NS)
    with pytest.raises(ValueError, match="Incompatible"):
        reference_clocks.ClockDataset(path, "wrong", "GC")
    path.with_name("events.npz").write_text("corrupt")
    with pytest.raises(ValueError, match="modified"):
        reference_clocks.ClockDataset(path, digest(source / "manifest.json"), "GC")


def test_stream_splits_one_utc_day_and_preserves_the_native_reconciliation_input(tmp_path):
    from backtest_runner.native_shards import NativeShards, staged_days

    reader = NativeShards.__new__(NativeShards)
    dtype = [("ts_event", "i8"), ("volume", "i8")]
    rows = np.array([(2, 1), (5, 4), (8, 9)], dtype=dtype)
    d = date(2021, 1, 4)
    reader.days = iter([(date(2021, 1, 5), np.array([(12, 3)], dtype=dtype))])
    reader.pending = (d, rows)
    reader.through = 0
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir()
    two.mkdir()
    first = reader.stage(one, 0, 5)
    second = reader.stage(two, 5, 15)
    assert [p["volume"].tolist() for _, p in staged_days(first, 0)] == [[1]]
    assert [p["volume"].tolist() for _, p in staged_days(second, 6)] == [[9], [3]]
    assert sum(len(p) for _, p in staged_days(second, 5)) == 3
    with pytest.raises(ValueError, match="Nonconsecutive"):
        reader.stage(two, 5, 15)


def test_incomplete_listing_time_does_not_discard_verified_prior_volume():
    one, two = "2021-01-04", "2021-01-05"
    lo = ns("2021-01-04T00:00:00Z")
    sessions = {
        d: dict(intervals=[[start, start + 60 * rc.NS]], utc_conditions={d: "available"})
        for d, start in ((one, lo), (two, lo + 86400 * rc.NS))
    }
    month = "2021-02-01"
    edition = {
        "product": "GC",
        "deliveries": {
            "GCG1": {"delivery_month": month, "listed": one, "exclude_from": "2021-01-25"}
        },
    }
    parts = [
        {
            "trade_date": one,
            "delivery_month": month,
            "symbol": "GCG1",
            "volume": 200,
            "unproven_before_ns": lo + rc.NS,
        }
    ]
    mapping = {
        "GCG1": [{"start_date": date(2020, 12, 1), "end_date": date(2021, 2, 2), "symbol": "42"}]
    }
    result = front_table(sessions, parts, mapping, edition=edition)["sessions"][-1]
    assert result["selected"]["symbol"] == "GCG1"
    edition["deliveries"]["GCJ1"] = dict(edition["deliveries"]["GCG1"], delivery_month="2021-04-01")
    mapping["GCJ1"] = [dict(mapping["GCG1"][0], symbol="43")]
    parts.append(dict(trade_date=one, delivery_month="2021-04-01", symbol="GCJ1", volume=1000))
    result = front_table(sessions, parts, mapping, edition=edition)["sessions"][-1]
    assert result["selected"]["symbol"] == "GCJ1"


def test_late_delivery_identity_is_resolved_independently_of_formal_listing():
    edition = next(source_editions("6L", date(2026, 11, 30), date(2026, 11, 30)))
    delivery = edition["deliveries"]["6LF7"]
    assert delivery["delivery_month"] == "2027-01-01"
    assert delivery["listed"] == "2026-10-28"
    assert delivery["listing_basis"] == "listed_by_first_observed_utc_date"
    assert edition["last_trade_instants"]["6LF7"].startswith("2026-12-30T")
    launch = next(source_editions("RTY", date(2017, 7, 10), date(2017, 7, 10)))
    assert len(launch["deliveries"]) == 5
    assert {v["listing_basis"] for v in launch["deliveries"].values()} == {"cme-rty-launch"}


def test_native_research_reserves_holdout_even_for_mixed_shards():
    from backtest_runner.periods import check_bar_dates

    days = ["2026-08-31", "2026-09-01"]
    check_bar_dates(days, through=days[0])
    with pytest.raises(ValueError, match="reserved"):
        check_bar_dates(days)


def test_listing_proof_also_covers_ineligible_observed_delivery():
    edition = next(source_editions("GC", date(2010, 6, 7), date(2010, 6, 7)))
    assert "GCM0" in edition["observed_delivery_months"] and "GCM0" not in edition["deliveries"]
    assert edition["listing_evidence"]["GCM0"] == {
        "date": "2010-06-06",
        "basis": "listed_by_first_observed_utc_date",
    }


def test_future_first_print_cannot_veto_a_completed_front_decision():
    prior, current = "2021-01-04", "2021-01-05"
    sessions = {
        prior: dict(
            intervals=[[ns("2021-01-03T23:00Z"), ns("2021-01-04T22:00Z")]],
            utc_conditions={"2021-01-03": "available", prior: "available"},
        ),
        current: dict(
            intervals=[[ns("2021-01-04T23:00Z"), ns("2021-01-05T22:00Z")]],
            utc_conditions={prior: "available", current: "available"},
        ),
    }
    refs = {
        s: dict(delivery_month=m, listed=prior, exclude_from="2021-01-25")
        for s, m in (("GCG1", "2021-02-01"), ("GCJ1", "2021-04-01"))
    }
    mapping = {
        s: [dict(start_date=date.fromisoformat(a), end_date=date(2021, 2, 1), symbol=i)]
        for s, a, i in (("GCG1", "2021-01-03", "1"), ("GCJ1", prior, "2"))
    }
    parts = [
        dict(
            trade_date=prior,
            delivery_month=ref["delivery_month"],
            symbol=s,
            volume=100 if s == "GCG1" else 0,
        )
        for s, ref in refs.items()
    ]
    edition = {"product": "GC", "deliveries": refs}

    def choice(parts):
        return front_table(sessions, parts, mapping, edition=edition)["sessions"][-1]

    assert choice(parts)["reason"] == "incomplete_prior_mapping"
    parts[-1]["unproven_before_ns"] = ns("2021-01-05T00:00Z")
    assert choice(parts) == choice(parts[:1])
    assert choice(parts)["selected"]["symbol"] == "GCG1"
