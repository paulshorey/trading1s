import hashlib
import json
import threading
from datetime import UTC, datetime

import numpy as np
import pytest
from backtest_runner import chart_overlays
from backtest_runner.signal_chart import PIVOT_LIMIT, Memo, coarsen, confirmed_events, groups
from strategy_core.market import PX, SECOND
from strategy_core.native_pivots import RECORD


def test_memo_shares_one_build_and_forgets_a_failure():
    memo = Memo(2)
    started, release, calls = threading.Event(), threading.Event(), []

    def build():
        calls.append(1)
        started.set()
        release.wait(5)
        return "value"

    results = []
    threads = [threading.Thread(target=lambda: results.append(memo.get("k", build)))]
    threads[0].start()
    started.wait(5)
    threads.append(threading.Thread(target=lambda: results.append(memo.get("k", build))))
    threads[1].start()
    release.set()
    for thread in threads:
        thread.join(5)
    assert results == ["value", "value"] and len(calls) == 1

    def fail():
        raise ValueError("unreadable")

    with pytest.raises(ValueError, match="unreadable"):
        memo.get("bad", fail)
    assert memo.get("bad", lambda: 1) == 1
    memo.get("third", lambda: 3)
    assert list(memo.items) == ["bad", "third"]  # the oldest entry was evicted


def test_memo_never_evicts_a_build_in_progress():
    memo = Memo(1)
    started, release, calls = threading.Event(), threading.Event(), []

    def slow():
        calls.append("slow")
        started.set()
        release.wait(5)
        return "slow"

    first = threading.Thread(target=lambda: memo.get("a", slow))
    first.start()
    started.wait(5)
    memo.get("b", lambda: "b")
    memo.get("c", lambda: "c")  # finished entries beyond the bound are evicted
    waiter = []
    second = threading.Thread(target=lambda: waiter.append(memo.get("a", slow)))
    second.start()
    release.set()
    first.join(5)
    second.join(5)
    assert waiter == ["slow"] and calls == ["slow"] and list(memo.items) == ["a"]


def test_buckets_align_to_utc_and_restart_at_each_segment():
    seconds = np.array([58, 59, 60, 61, 62, 120, 121, 122])
    segment = np.array([0, 0, 0, 0, 0, 0, 1, 1])
    # Seconds 1..60 share a minute. A new segment starts a bucket even inside one.
    assert groups(seconds, segment, 60).tolist() == [0, 3, 6]
    assert groups(seconds, segment, 86400).tolist() == [0]
    assert groups(seconds[:0], segment[:0], 60).tolist() == []


def test_coarsen_takes_edge_prices_and_the_last_inputs():
    from backtest_runner.signal_chart import Table

    nan = np.nan
    table = Table(
        t=np.array([60, 120, 180, 240]),
        seg=np.zeros(4, dtype=np.int64),
        o=np.array([nan, 5.0, nan, nan]),
        h=np.array([nan, 7.0, nan, nan]),
        l=np.array([nan, 4.0, nan, nan]),
        c=np.array([nan, 6.0, nan, nan]),
        v=np.array([nan, 9.0, nan, nan]),
        quality=np.array([1, 0, 1, 2], dtype=np.int8),
        features=np.arange(4, dtype=np.float32).reshape(4, 1, 1),
        age=np.zeros((4, 1), dtype=np.float32),
        atr=np.ones((4, 1)),
        levels=np.ones((4, 1, 4)),
        clocks=np.zeros((4, 4), dtype=np.float32),
        structure=None,
        eligible=None,
    )
    merged = coarsen(table, 120)
    assert merged.t.tolist() == [120, 240]
    assert merged.o.tolist()[0] == 5 and merged.c.tolist()[0] == 6 and merged.v.tolist()[0] == 9
    # A bucket without a print stays empty, and unknown coverage anywhere marks the whole bucket.
    assert np.isnan([merged.o[1], merged.c[1], merged.v[1]]).all()
    assert merged.quality.tolist() == [0, 2]
    assert merged.features[:, 0, 0].tolist() == [1, 3]

    # A print under degraded coverage keeps its volume when merged.
    table.c[3] = table.o[3] = table.h[3] = table.l[3] = 8.0
    table.v[3] = 4.0
    degraded = coarsen(table, 120)
    assert degraded.v.tolist()[1] == 4 and degraded.c.tolist()[1] == 8
    assert degraded.quality.tolist() == [0, 2]


def test_a_session_without_structure_joins_as_missing_rows():
    from backtest_runner.signal_chart import Table, join

    def table(t, structure):
        n = len(t)
        return Table(
            t=np.array(t),
            seg=np.zeros(n, dtype=np.int64),
            **{key: np.zeros(n) for key in ("o", "h", "l", "c", "v")},
            quality=np.zeros(n, dtype=np.int8),
            features=np.zeros((n, 3, 2), dtype=np.float32),
            age=np.zeros((n, 3), dtype=np.float32),
            atr=np.zeros((n, 3)),
            levels=np.zeros((n, 3, 4)),
            clocks=np.zeros((n, 4), dtype=np.float32),
            structure=np.ones((n, 5), dtype=np.float32) if structure else None,
            eligible=np.ones(n, dtype=bool) if structure else None,
        )

    mixed = join([table([1, 2], True), table([3], False)])
    assert mixed.t.tolist() == [1, 2, 3] and mixed.structure.shape == (3, 5)
    assert mixed.structure[:2].tolist() == [[1] * 5] * 2 and np.isnan(mixed.structure[2]).all()
    assert mixed.eligible[:2].tolist() == [1, 1] and np.isnan(mixed.eligible[2])
    neither = join([table([1], False), table([2], False)])
    assert neither.structure is None and neither.eligible is None


def test_signal_routes_reject_an_unknown_name_before_reading_anything():
    from backtest_runner.bar_cli import signals_route

    with pytest.raises(FileNotFoundError, match="Unknown signal route"):
        signals_route("windows", {"product": ["GC"]})


def test_confirmations_are_withheld_past_the_drawing_limit():
    def records(times):
        out = np.zeros(len(times), dtype=RECORD)
        out["confirmed_ns"] = out["asof_ns"] = np.asarray(times) * SECOND
        out["extreme_ns"] = out["confirmed_ns"] - SECOND
        out["level"] = 2 * PX
        out["threshold"] = PX
        out["classification"] = 1
        return out

    day = {
        ("f", "price_high"): records([10, 20, 30]),
        ("f", "price_low"): records([15]),
    }
    found = confirmed_events([day], "f", "price", 10, 20)
    # The range is open at its start, and levels come back in price units.
    assert found == dict(count=2, events=[[15, 14, -1, 2.0, 1, 1.0], [20, 19, 1, 2.0, 1, 1.0]])
    many = {
        ("f", "price_high"): records(range(1, PIVOT_LIMIT + 2)),
        ("f", "price_low"): records([]),
    }
    assert confirmed_events([many], "f", "price", 0, 10**6) == dict(
        count=PIVOT_LIMIT + 1, events=None
    )


def test_events_keep_the_rarest_types_within_the_limit():
    start = int(datetime(2021, 1, 25, tzinfo=UTC).timestamp())
    end = int(datetime(2021, 1, 30, tzinfo=UTC).timestamp())
    everything = chart_overlays.events("GC", start, end, limit=10_000)
    assert not everything["omitted"]
    rows = everything["events"]
    assert rows == sorted(rows) and all(start <= row[0] <= end for row in rows)
    statement = int(datetime(2021, 1, 27, 19, tzinfo=UTC).timestamp())
    assert [statement, "fomc_statement", "scheduled", "2021-01-27T14:00"] in rows
    assert everything["types"]["fomc_statement"]["category"] == "central_bank"
    assert "eia_petroleum" not in everything["types"]  # an energy report does not apply to gold

    # Nothing after the dates open for review, whatever range is asked for.
    late = int(datetime(2023, 1, 25, tzinfo=UTC).timestamp())
    assert chart_overlays.events("GC", late, late + 10 * 86400)["events"] == []
    straddle = chart_overlays.events("GC", late - 40 * 86400, late + 10 * 86400, limit=10_000)
    assert straddle["events"] and max(row[0] for row in straddle["events"]) < late - 24 * 86400

    few = chart_overlays.events("GC", start, end, limit=12)
    assert 0 < len(few["events"]) <= 12 and few["omitted"]
    kept = {row[1] for row in few["events"]}
    assert "fomc_statement" in kept and not kept & few["omitted"].keys()
    counts = {name: sum(row[1] == name for row in rows) for name in everything["types"]}
    assert max(counts[name] for name in kept) <= min(few["omitted"].values())
    assert few["omitted"] == {name: counts[name] for name in few["omitted"]}


def trade(variant, day, entry, net, **extra):
    return dict(
        variant=variant,
        day=day,
        exit_day=day,
        symbol="GCG1",
        side=1,
        signal_ns=(entry - 1) * SECOND,
        entry_bar_start_ns=entry * SECOND,
        exit_bar_start_ns=(entry + 30) * SECOND,
        entry_ticks=19551,
        entry_reference_ticks=19550,
        exit_ticks=19561,
        exit_reference_ticks=19562,
        net_cents=net,
        gross_cents=net + 2500,
        exit_reason="time",
        exit_phase="open",
        ambiguous=False,
        crossed_unknown=False,
        **extra,
    )


def test_ledgers_list_runs_and_return_one_portfolio_in_entry_order(tmp_path):
    run = tmp_path / "gc-simulations" / "abc"
    run.mkdir(parents=True)
    rows = [
        trade("price", "2021-01-06", 200, -2500),
        trade("price", "2021-01-06", 100, 7500),
        trade("price_rsi", "2021-01-06", 150, 500),
        trade("price", "2023-01-03", 300, 9900),  # outside the dates open for review
    ]
    text = "".join(json.dumps(row) + "\n" for row in rows)
    (run / "trades.jsonl").write_text(text)
    summary = dict(
        contract=dict(
            product="GC",
            format="ohlcv-1s.gc-simulator.v1",
            start="2021-01-01",
            end="2023-06-30",  # reaches past the dates open for review
            tick_size_fixed=100_000_000,
            assumptions=dict(stop_ticks=10, target_ticks=20),
            inputs=["1m@1s.ret_atr"],
        ),
        portfolios=dict(
            price=dict(trades=3, net_cents=14900, net_wins=2),  # includes the 2023 trade
            price_rsi=dict(trades=1, net_cents=500, net_wins=1),
        ),
        hashes={"trades.jsonl": hashlib.sha256(text.encode()).hexdigest()},
    )
    (run / "summary.json").write_text(json.dumps(summary))
    nested = tmp_path / "gc-continuous" / "runs" / "def"
    nested.mkdir(parents=True)
    (nested / "trades.jsonl").write_text(
        json.dumps(trade("rsi_change", "2020-01-03", 50, 100, cost="base", year=2020)) + "\n"
    )
    one = dict(trades=1, net_cents=100, net_wins=1)
    # The comparison writes each year and a pooled group that already sums them.
    by_year = {"2020": {"base.rsi_change": one}, "pooled": {"base.rsi_change": one}}
    columns = {"rsi_change": "rsi_points"}
    (nested / "summary.json").write_text(
        json.dumps(dict(contract=dict(years=["2020", "2022"], columns=columns), portfolios=by_year))
    )
    late = tmp_path / "gc-simulations" / "late"
    late.mkdir()
    (late / "trades.jsonl").write_text(json.dumps(trade("price", "2023-02-01", 70, 100)) + "\n")
    (late / "summary.json").write_text(
        json.dumps(dict(contract=dict(product="GC", start="2023-01-01", end="2023-12-31")))
    )
    (tmp_path / "gc-simulations" / "empty").mkdir()
    (tmp_path / "gc-simulations" / "empty" / "summary.json").write_text("{}")

    ledgers = chart_overlays.Ledgers(tmp_path)
    assert ledgers.catalog("CL") == []
    listed = {entry["id"]: entry for entry in ledgers.catalog("GC")}
    assert listed.keys() == {"abc", "def"} and "path" not in listed["abc"]
    assert (
        listed["abc"]["family"] == "gc-simulations" and listed["def"]["family"] == "gc-continuous"
    )
    # Totals and span stop where the open dates stop; a wholly later run is not listed.
    assert listed["abc"]["variants"]["price"] == dict(trades=2, net_cents=5000, net_wins=1)
    assert listed["abc"]["span"] == ["2021-01-01", "2022-12-31"]
    assert listed["def"]["span"] == ["2020-01-01", "2022-12-31"]
    assert listed["def"]["variants"] == {"base.rsi_change": one}
    assert listed["def"]["inputs"] == ["rsi_change (rsi_points)"]

    found = ledgers.trades("abc", "price")
    assert found["entry"] == [100, 200] and found["signal"] == [99, 199]
    assert found["net"] == [75.0, -25.0] and found["gross"] == [100.0, 0.0]
    assert found["entry_price"] == [1955.1, 1955.1] and found["exit_reference"] == [1956.2] * 2
    assert found["assumptions"] == dict(stop_ticks=10, target_ticks=20) and found["tick"] == 0.1
    # Without a recorded tick the product's dated term supplies it.
    assert ledgers.trades("def", "base.rsi_change")["entry_price"] == [1955.1]
    with pytest.raises(ValueError, match="Choose a portfolio"):
        ledgers.trades("abc", "missing")
    # A portfolio the run lists but without open rows is an empty ledger.
    ledgers.runs["abc"]["variants"]["quiet"] = dict(trades=0, net_cents=0, net_wins=0)
    assert ledgers.trades("abc", "quiet")["entry"] == []
    with pytest.raises(ValueError, match="published simulation run"):
        ledgers.trades("../abc", "price")

    # A ledger altered before the catalog is first read is rejected there too.
    (run / "trades.jsonl").write_text(text.replace("7500", "7501"))
    with pytest.raises(ValueError, match="checksum mismatch"):
        chart_overlays.Ledgers(tmp_path).catalog("GC")
    (run / "trades.jsonl").write_text(text)

    # The same instance reads a replaced ledger again, rejects it, and recovers once restored.
    (run / "trades.jsonl").write_text(text.replace("7500", "7501"))
    with pytest.raises(ValueError, match="checksum mismatch"):
        ledgers.trades("abc", "price")
    (run / "trades.jsonl").write_text(text)
    assert ledgers.trades("abc", "price")["entry"] == [100, 200]


def test_structure_attaches_only_to_the_feature_session_it_was_built_from(tmp_path):
    from backtest_runner.signal_chart import ChartArchive

    chart = ChartArchive(tmp_path)
    meta = dict(source_manifest="src")
    chart.__dict__.update(
        datasets={"GC": {"d": (tmp_path, "day-sha", "schema", frozenset({"seal-a", "seal-b"}))}},
        structure_days={("src", "d"): (tmp_path, {"file": "d.npz"}, "seal-b")},
    )
    chart.session = lambda product, day: (None, meta, None, None, None)
    assert chart.structure_for("GC", "d") == (tmp_path, {"file": "d.npz"})
    chart.__dict__["structure_days"] = {("src", "d"): (tmp_path, {"file": "d.npz"}, "seal-c")}
    assert chart.structure_for("GC", "d") is None
