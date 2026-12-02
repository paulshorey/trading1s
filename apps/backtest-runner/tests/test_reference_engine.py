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
