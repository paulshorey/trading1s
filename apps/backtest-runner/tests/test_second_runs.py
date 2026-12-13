import json
import os
import shutil
import subprocess
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
import pytest
from backtest_runner import second_data, second_runs, second_study
from backtest_runner.feature_archive import fingerprint
from backtest_runner.second_archive import FORMAT
from backtest_runner.session_pilot import digest
from strategy_core import reference_calendar as rc
from strategy_core.market import PX, SECOND


def _make_dataset(root, product, day_specs, features, *, tick, edition=None):
    prod_dir = root / product
    days = {}
    ordinal = 1
    for spec in day_specs:
        day = spec["day"]
        day_dir = prod_dir / day
        day_dir.mkdir(parents=True, exist_ok=True)
        raw = spec["raw"]
        cols = spec["cols"]
        file = day_dir / "rows.npz"
        np.savez(file, raw=raw, **cols)
        start_s = spec["start_s"]
        days[day] = dict(
            id=day,
            rows_sha=digest(file),
            segments=[[start_s * SECOND, (start_s + len(raw)) * SECOND]],
            first=ordinal,
            symbol=spec.get("symbol", f"{product}Z1"),
            delivery=spec.get("delivery", "2021-12"),
            status=spec.get("status", "active"),
            previous=spec.get("previous"),
            first_other_opens=spec.get("first_other_opens", {}),
            tick=tick,
        )
        ordinal += len(raw)
    seal = dict(
        format=FORMAT,
        product=product,
        edition=second_data.calendar_edition() if edition is None else edition,
        days=days,
        features={k: {} for k in features},
    )
    pin = fingerprint(seal)
    (prod_dir / (pin + ".json")).write_text(json.dumps(seal))
    (prod_dir / "current").write_text(pin)
    return pin


def _publish_bracket_replay(tmp_path, runs_root, *, product="GC", side=1, start_s=None):
    tick = int(0.1 * PX)
    if start_s is None:
        start_s = int(datetime(2021, 11, 23, 14, 0, 0, tzinfo=UTC).timestamp())
    n = 30
    base = int(1800 * PX)
    raw = np.zeros((n, 6), dtype=np.int64)
    raw[:, :4] = base
    raw[:, 4] = 2
    # Horizon=5, horizon vol = 2.0 ticks -> stop=2 ticks (0.2), target=4 ticks (0.4).
    vol = np.full(n, 2.0 * np.sqrt(60.0 / 5.0), dtype=np.float64)
    gate = np.zeros(n, dtype=np.float64)

    # Trade 1: signal at 0 -> enter bar 1 open (1800.0). Bar 2 hits target (+0.4).
    gate[0] = 1.0
    if side == 1:
        raw[2, 1] = base + 4 * tick
    else:
        raw[2, 2] = base - 4 * tick

    # Trade 2: signal at 5 -> enter bar 6 open (1800.0).
    # Bar 7 hits BOTH stop & target -> ambiguous stop.
    gate[5] = 1.0
    raw[7, 0] = base
    raw[7, 1] = base + 5 * tick
    raw[7, 2] = base - 5 * tick

    # Trade 3: signal at 12 -> enter bar 13 open (1800.0). Time exit at bar 18 open (+0.1).
    gate[12] = 1.0
    raw[18, :4] = base + side * tick

    store = tmp_path / f"store_{product}_{side}"
    pin = _make_dataset(
        store,
        product,
        [dict(day="2021-11-23", start_s=start_s, raw=raw, cols=dict(gate=gate, vol_ticks=vol))],
        ("gate", "vol_ticks"),
        tick=tick,
    )
    spec = dict(
        product=product,
        pins={product: pin},
        condition="gate = 1",
        inputs=["gate"],
        start="2021-11-23",
        end="2021-11-23",
        horizon_seconds=5,
        side=side,
        round_trip_ticks=0.5,
        stop_vol=1.0,
        target_vol=2.0,
    )
    cfg = tmp_path / f"spec_{product}_{side}.json"
    cfg.write_text(json.dumps(spec))
    run_path = second_study.run(store, cfg, runs_root, replay=True)
    return run_path.parent.name, start_s, pin


def test_list_runs_filters_sorts_newest_first_and_skips_invalid(tmp_path):
    runs_root = tmp_path / "second-runs"
    # Non-existent runs_root returns empty list cleanly.
    assert second_runs.list_runs(runs_root, "GC") == dict(product="GC", runs=[])

    run_old, _, pin_old = _publish_bracket_replay(tmp_path, runs_root, product="GC", side=1)
    run_new, _, pin_new = _publish_bracket_replay(tmp_path, runs_root, product="GC", side=-1)
    run_es, _, _ = _publish_bracket_replay(tmp_path, runs_root, product="ES", side=1)

    # Set explicit mtimes so run_new is strictly newer than run_old.
    os.utime(runs_root / run_old / "run.json", (1_700_000_000, 1_700_000_000))
    os.utime(runs_root / run_new / "run.json", (1_700_000_100, 1_700_000_100))

    # Add non-replay (study) run, missing trades.jsonl, confirmation-period run, and corrupt JSON.
    study_dir = runs_root / "study-ignored"
    study_dir.mkdir()
    (study_dir / "run.json").write_text(
        json.dumps(
            dict(
                format="second-rule.v1",
                mode="study",
                spec=dict(
                    product="GC",
                    condition="gate = 1",
                    start="2021-11-23",
                    end="2021-11-23",
                    horizon_seconds=5,
                ),
            )
        )
    )
    (study_dir / "trades.jsonl").write_text("")

    no_trades_dir = runs_root / "missing-trades"
    no_trades_dir.mkdir()
    (no_trades_dir / "run.json").write_text((runs_root / run_old / "run.json").read_text())

    conf_dir = runs_root / "confirmation-run"
    conf_dir.mkdir()
    conf_report = json.loads((runs_root / run_old / "run.json").read_text())
    conf_report["spec"]["start"] = "2023-02-01"
    conf_report["spec"]["end"] = "2023-02-02"
    (conf_dir / "run.json").write_text(json.dumps(conf_report))
    (conf_dir / "trades.jsonl").write_text("")

    corrupt_dir = runs_root / "corrupt-run"
    corrupt_dir.mkdir()
    (corrupt_dir / "run.json").write_text("{not json")
    (corrupt_dir / "trades.jsonl").write_text("")

    # Malformed summary fields (trades=None, empty pins) must not abort discovery of valid runs.
    null_trades_dir = runs_root / "null-trades-summary"
    null_trades_dir.mkdir()
    null_report = json.loads((runs_root / run_old / "run.json").read_text())
    null_report["trades"] = None
    (null_trades_dir / "run.json").write_text(json.dumps(null_report))
    (null_trades_dir / "trades.jsonl").write_text(
        (runs_root / run_old / "trades.jsonl").read_text()
    )

    bad_pins_dir = runs_root / "empty-pins-run"
    bad_pins_dir.mkdir()
    bad_pins_report = json.loads((runs_root / run_old / "run.json").read_text())
    bad_pins_report["spec"]["pins"] = {}
    (bad_pins_dir / "run.json").write_text(json.dumps(bad_pins_report))
    (bad_pins_dir / "trades.jsonl").write_text((runs_root / run_old / "trades.jsonl").read_text())

    # Valid run.json dates but tampered holdout exit_ns in trades.jsonl must be omitted.
    tampered_exit_dir = runs_root / "tampered-exit-run"
    tampered_exit_dir.mkdir()
    (tampered_exit_dir / "run.json").write_text((runs_root / run_old / "run.json").read_text())
    bad_exit_trade = json.loads((runs_root / run_old / "trades.jsonl").read_text().splitlines()[0])
    bad_exit_trade["exit_ns"] = int(datetime(2026, 9, 2, 14, 0, 0, tzinfo=UTC).timestamp()) * SECOND
    (tampered_exit_dir / "trades.jsonl").write_text(json.dumps(bad_exit_trade) + "\n")

    listed = second_runs.list_runs(runs_root, "GC")
    assert listed["product"] == "GC"
    assert [r["id"] for r in listed["runs"]] == [run_new, run_old]
    newest, older = listed["runs"]
    assert newest["side"] == -1
    assert newest["pins"] == {"GC": pin_new}
    assert older["side"] == 1
    assert older["pins"] == {"GC": pin_old}
    assert older["condition"] == "gate = 1"
    assert older["start"] == "2021-11-23"
    assert older["end"] == "2021-11-23"
    assert older["horizon_seconds"] == 5
    assert older["trades"] == 3
    assert older["gross_ticks"] == pytest.approx(3.0)
    assert older["net_ticks"] == pytest.approx(1.5)
    assert older["win_rate"] == pytest.approx(2 / 3)
    assert older["exit_reasons"]["target"] == 1
    assert older["exit_reasons"]["stop"] == 1
    assert older["exit_reasons"]["time"] == 1
    assert older["stop_vol"] == pytest.approx(1.0)
    assert older["target_vol"] == pytest.approx(2.0)

    es_listed = second_runs.list_runs(runs_root, "ES")
    assert [r["id"] for r in es_listed["runs"]] == [run_es]


def test_load_trades_converts_px_brackets_filters_truncates_and_preserves_equity(tmp_path):
    runs_root = tmp_path / "second-runs"
    run_id, start_s, _ = _publish_bracket_replay(tmp_path, runs_root, product="GC", side=1)

    full = second_runs.load_trades(runs_root, run_id)
    assert full["run_id"] == run_id
    assert full["product"] == "GC"
    assert full["total_trades"] == 3
    assert full["truncated"] is False
    assert len(full["trades"]) == 3

    t1, t2, t3 = full["trades"]
    assert t1["decision_t"] == start_s + 1
    assert t1["entry_t"] == start_s + 1
    assert t1["exit_t"] == start_s + 3
    assert t1["side"] == 1
    assert t1["entry_price"] == pytest.approx(1800.0)
    assert t1["exit_price"] == pytest.approx(1800.4)
    assert t1["stop_price"] == pytest.approx(1799.8)
    assert t1["target_price"] == pytest.approx(1800.4)
    assert t1["gross_ticks"] == pytest.approx(4.0)
    assert t1["net_ticks"] == pytest.approx(3.5)
    assert t1["exit_reason"] == "target"
    assert t1["ambiguous"] is False
    assert t1["crossed_unknown"] is False
    assert t1["symbol"] == "GCZ1"
    assert t1["day"] == "2021-11-23"

    assert t2["exit_reason"] == "stop"
    assert t2["ambiguous"] is True
    assert t2["net_ticks"] == pytest.approx(-2.5)
    assert t3["exit_reason"] == "time"
    assert t3["net_ticks"] == pytest.approx(0.5)

    # Full cumulative equity curve: 3.5 -> 1.0 -> 1.5
    assert full["equity_t"] == [t1["exit_t"], t2["exit_t"], t3["exit_t"]]
    assert full["equity_net_ticks"] == pytest.approx([3.5, 1.0, 1.5])
    assert full["trade_entry_t"] == [t1["entry_t"], t2["entry_t"], t3["entry_t"]]

    # Window filtering `(start, end]` still returns the full-run cumulative equity curve.
    windowed = second_runs.load_trades(
        runs_root, run_id, start=start_s + 5, end=start_s + 10, limit=500
    )
    assert windowed["total_trades"] == 1
    assert windowed["truncated"] is False
    assert [t["exit_reason"] for t in windowed["trades"]] == ["stop"]
    assert windowed["equity_net_ticks"] == pytest.approx([3.5, 1.0, 1.5])
    assert len(windowed["trade_entry_t"]) == 3

    # Truncation cap reports total_trades and truncated=True cleanly.
    capped = second_runs.load_trades(runs_root, run_id, limit=2)
    assert capped["total_trades"] == 3
    assert capped["truncated"] is True
    assert len(capped["trades"]) == 2


def test_load_trades_non_bracket_replay_derives_exit_price_and_gross_ticks(tmp_path):
    tick = int(0.1 * PX)
    start_s = int(datetime(2021, 11, 23, 14, 0, 0, tzinfo=UTC).timestamp())
    n = 15
    base = int(1800 * PX)
    raw = np.zeros((n, 6), dtype=np.int64)
    raw[:, :4] = base
    raw[:, 4] = 2
    raw[6, :4] = base + 3 * tick
    gate = np.zeros(n, dtype=np.float64)
    gate[0] = 1.0

    store = tmp_path / "store"
    pin = _make_dataset(
        store,
        "GC",
        [dict(day="2021-11-23", start_s=start_s, raw=raw, cols=dict(gate=gate))],
        ("gate",),
        tick=tick,
    )
    cfg = tmp_path / "simple.json"
    cfg.write_text(
        json.dumps(
            dict(
                product="GC",
                pins={"GC": pin},
                condition="gate = 1",
                inputs=["gate"],
                start="2021-11-23",
                end="2021-11-23",
                horizon_seconds=5,
                side=1,
                round_trip_ticks=0.5,
            )
        )
    )
    runs_root = tmp_path / "runs"
    run_path = second_study.run(store, cfg, runs_root, replay=True)
    run_id = run_path.parent.name

    listed = second_runs.list_runs(runs_root, "GC")["runs"]
    assert len(listed) == 1
    assert listed[0]["gross_ticks"] == pytest.approx(3.0)
    assert listed[0]["net_ticks"] == pytest.approx(2.5)
    assert listed[0]["stop_vol"] is None
    assert listed[0]["target_vol"] is None

    loaded = second_runs.load_trades(runs_root, run_id)
    assert loaded["total_trades"] == 1
    tr = loaded["trades"][0]
    assert tr["entry_price"] == pytest.approx(1800.0)
    assert tr["exit_price"] == pytest.approx(1800.3)
    assert tr["stop_price"] is None
    assert tr["target_price"] is None
    assert tr["gross_ticks"] == pytest.approx(3.0)
    assert tr["net_ticks"] == pytest.approx(2.5)
    assert tr["exit_reason"] is None


def test_load_trades_rejects_non_development_and_invalid_runs(tmp_path):
    runs_root = tmp_path / "runs"
    run_id, start_s, _ = _publish_bracket_replay(tmp_path, runs_root, product="GC", side=1)

    # 1. Confirmation-period run.json must be rejected.
    conf_dir = runs_root / "conf-run"
    conf_dir.mkdir()
    conf_report = json.loads((runs_root / run_id / "run.json").read_text())
    conf_report["spec"]["start"] = "2023-01-03"
    conf_report["spec"]["end"] = "2023-01-04"
    (conf_dir / "run.json").write_text(json.dumps(conf_report))
    (conf_dir / "trades.jsonl").write_text("")
    with pytest.raises(ValueError, match="development"):
        second_runs.load_trades(runs_root, "conf-run")

    # 2. Holdout trade row inside a development-labeled run must also be rejected.
    tampered_dir = runs_root / "tampered-trade"
    tampered_dir.mkdir()
    (tampered_dir / "run.json").write_text((runs_root / run_id / "run.json").read_text())
    bad_trade = dict(
        symbol="GCZ6",
        delivery="2026-12",
        tick=int(0.1 * PX),
        day="2026-09-02",
        decision_ns=(start_s + 1) * SECOND,
        entry_ns=(start_s + 1) * SECOND,
        exit_ns=(start_s + 3) * SECOND,
        price=int(1800 * PX),
        exit_price=int(1800.2 * PX),
        net_ticks=2.0,
        gross_ticks=2.0,
        exit_reason="time",
    )
    (tampered_dir / "trades.jsonl").write_text(json.dumps(bad_trade) + "\n")
    with pytest.raises(ValueError, match="holdout"):
        second_runs.load_trades(runs_root, "tampered-trade")

    # 2b. Inverse tampered case: valid development `day`, but holdout `exit_ns` in Sep 2026.
    tampered_exit_dir = runs_root / "tampered-exit-ts"
    tampered_exit_dir.mkdir()
    (tampered_exit_dir / "run.json").write_text((runs_root / run_id / "run.json").read_text())
    bad_exit_trade = dict(
        symbol="GCZ1",
        delivery="2021-12",
        tick=int(0.1 * PX),
        day="2021-11-23",
        decision_ns=(start_s + 1) * SECOND,
        entry_ns=(start_s + 1) * SECOND,
        exit_ns=int(datetime(2026, 9, 2, 14, 0, 0, tzinfo=UTC).timestamp()) * SECOND,
        price=int(1800 * PX),
        exit_price=int(1800.2 * PX),
        net_ticks=2.0,
        gross_ticks=2.0,
        exit_reason="time",
    )
    (tampered_exit_dir / "trades.jsonl").write_text(json.dumps(bad_exit_trade) + "\n")
    with pytest.raises(ValueError, match="holdout"):
        second_runs.load_trades(runs_root, "tampered-exit-ts")
    assert all(
        r["id"] != "tampered-exit-ts" for r in second_runs.list_runs(runs_root, "GC")["runs"]
    )

    # 2c. Valid development `day` with `exit_ns` outside the run's declared range (next day).
    out_of_range_dir = runs_root / "out-of-range-exit"
    out_of_range_dir.mkdir()
    (out_of_range_dir / "run.json").write_text((runs_root / run_id / "run.json").read_text())
    oor_trade = dict(
        bad_exit_trade,
        exit_ns=int(datetime(2021, 11, 24, 14, 0, 0, tzinfo=UTC).timestamp()) * SECOND,
    )
    (out_of_range_dir / "trades.jsonl").write_text(json.dumps(oor_trade) + "\n")
    with pytest.raises(ValueError, match="scheduled development segments"):
        second_runs.load_trades(runs_root, "out-of-range-exit")

    # 2d. Development `day` outside the run's `[start, end]` range must be rejected.
    wrong_day_dir = runs_root / "wrong-day-trade"
    wrong_day_dir.mkdir()
    (wrong_day_dir / "run.json").write_text((runs_root / run_id / "run.json").read_text())
    day22_s = int(datetime(2021, 11, 22, 14, 0, 0, tzinfo=UTC).timestamp())
    wrong_day_trade = dict(
        bad_exit_trade,
        day="2021-11-22",
        decision_ns=(day22_s + 1) * SECOND,
        entry_ns=(day22_s + 1) * SECOND,
        exit_ns=(day22_s + 3) * SECOND,
    )
    (wrong_day_dir / "trades.jsonl").write_text(json.dumps(wrong_day_trade) + "\n")
    with pytest.raises(ValueError, match="outside replay run range"):
        second_runs.load_trades(runs_root, "wrong-day-trade")

    # 3. Path traversal and missing run IDs.
    with pytest.raises(ValueError, match="Invalid replay run id"):
        second_runs.load_trades(runs_root, "../escape")
    with pytest.raises(FileNotFoundError):
        second_runs.load_trades(runs_root, "does-not-exist")
    with pytest.raises(ValueError, match="Invalid trade range"):
        second_runs.load_trades(runs_root, run_id, start=start_s + 10, end=start_s + 5)
    with pytest.raises(ValueError, match="Invalid trade limit"):
        second_runs.load_trades(runs_root, run_id, limit=0)


def test_second_data_route_runs_and_trades(tmp_path):
    runs_root = tmp_path / "runs"
    run_id, start_s, _ = _publish_bracket_replay(tmp_path, runs_root, product="GC", side=1)
    store = tmp_path / "store_GC_1"

    runs_resp = second_data.route("runs", {"product": ["GC"]}, root=store, runs_root=runs_root)
    assert runs_resp["product"] == "GC"
    assert [r["id"] for r in runs_resp["runs"]] == [run_id]

    trades_resp = second_data.route(
        "trades",
        {
            "run": [run_id],
            "start": [str(start_s)],
            "end": [str(start_s + 30)],
            "limit": ["2"],
        },
        root=store,
        runs_root=runs_root,
    )
    assert trades_resp["run_id"] == run_id
    assert trades_resp["total_trades"] == 3
    assert trades_resp["truncated"] is True
    assert len(trades_resp["trades"]) == 2
    assert len(trades_resp["equity_t"]) == 3
    assert trades_resp["trade_symbols"] == ["GCZ1", "GCZ1", "GCZ1"]

    meta_resp = second_data.route(
        "trades",
        {"run": [run_id], "meta": ["1"]},
        root=store,
        runs_root=runs_root,
    )
    assert meta_resp["trades"] == []
    assert meta_resp["total_trades"] == 3
    assert len(meta_resp["equity_t"]) == 3
    assert len(meta_resp["trade_entry_t"]) == 3

    window_only_resp = second_data.route(
        "trades",
        {
            "run": [run_id],
            "start": [str(start_s)],
            "end": [str(start_s + 30)],
            "limit": ["2"],
            "meta": ["0"],
        },
        root=store,
        runs_root=runs_root,
    )
    assert len(window_only_resp["trades"]) == 2
    assert window_only_resp["equity_t"] == []
    assert window_only_resp["trade_entry_t"] == []

    with pytest.raises(ValueError, match="Invalid meta flag"):
        second_data.route(
            "trades", {"run": [run_id], "meta": ["2"]}, root=store, runs_root=runs_root
        )

    with pytest.raises(FileNotFoundError):
        second_data.route(
            "runs", {"product": ["GC"]}, root=store, method="POST", runs_root=runs_root
        )


def test_overnight_entry_cross_session_roll_recovery_and_overlay_delivery_identity(tmp_path):
    tick = int(0.1 * PX)
    n = 10
    vol = np.full(n, 2.0 * np.sqrt(60.0 / 6.0), dtype=np.float64)

    # Day 1 (2021-11-23): genuine overnight open (2021-11-22 23:05 UTC belongs to 2021-11-23).
    # Signal at bar 2 -> enter at bar 3 (1000.0); no later prints, so trade stays open into day 2.
    day1_s = int(datetime(2021, 11, 22, 23, 5, 0, tzinfo=UTC).timestamp())
    raw1 = np.zeros((n, 6), dtype=np.int64)
    raw1[3, :4] = int(1000.0 * PX)
    raw1[3, 4] = 1
    gate1 = np.zeros(n, dtype=np.float64)
    gate1[2] = 1.0

    # Day 2 (2021-11-24): rolled to GCG2 trading at 2000.0, recovering GCZ1 at bar 1 for 1003.0.
    day2_s = int(datetime(2021, 11, 24, 14, 0, 0, tzinfo=UTC).timestamp())
    raw2 = np.zeros((n, 6), dtype=np.int64)
    raw2[:, :4] = int(2000.0 * PX)
    raw2[:, 4] = 1
    gate2 = np.zeros(n, dtype=np.float64)

    store = tmp_path / "store_roll"
    pin = _make_dataset(
        store,
        "GC",
        [
            dict(
                day="2021-11-23",
                start_s=day1_s,
                raw=raw1,
                cols=dict(gate=gate1, vol_ticks=vol),
                symbol="GCZ1",
                delivery="2021-12",
            ),
            dict(
                day="2021-11-24",
                start_s=day2_s,
                raw=raw2,
                cols=dict(gate=gate2, vol_ticks=vol),
                symbol="GCG2",
                delivery="2022-02",
                first_other_opens={"2021-12": [1, int(1003.0 * PX)]},
            ),
        ],
        ("gate", "vol_ticks"),
        tick=tick,
    )
    spec = dict(
        product="GC",
        pins={"GC": pin},
        condition="gate = 1",
        inputs=["gate"],
        start="2021-11-23",
        end="2021-11-24",
        horizon_seconds=6,
        round_trip_ticks=0.0,
        stop_vol=1.0,
        target_vol=2.0,
    )
    cfg = tmp_path / "roll.json"
    cfg.write_text(json.dumps(spec))
    runs_root = tmp_path / "runs"
    run_path = second_study.run(store, cfg, runs_root, replay=True)
    run_id = run_path.parent.name

    listed = second_runs.list_runs(runs_root, "GC", store_root=store)["runs"]
    assert [r["id"] for r in listed] == [run_id]

    loaded = second_runs.load_trades(runs_root, run_id, store_root=store)
    assert loaded["total_trades"] == 1
    assert loaded["trade_symbols"] == ["GCZ1"]
    assert loaded["version"] == listed[0]["version"]
    assert loaded["run_start"] == "2021-11-23"
    assert loaded["run_end"] == "2021-11-24"
    tr = loaded["trades"][0]
    assert tr["day"] == "2021-11-23"
    assert tr["symbol"] == "GCZ1"
    assert tr["exit_reason"] == "roll_recovery"
    assert tr["crossed_unknown"] is True
    assert tr["entry_price"] == pytest.approx(1000.0)
    assert tr["exit_price"] == pytest.approx(1003.0)
    assert loaded["equity_t"] == []

    # Truncating the bracket roll-recovery ledger to empty must fail, and removing `total_trades`
    # from run.json must NOT let the empty ledger pass by falling back to verified `trades=0`.
    report_path = runs_root / run_id / "run.json"
    ledger_path = runs_root / run_id / "trades.jsonl"
    orig_report = report_path.read_text()
    orig_ledger = ledger_path.read_text()
    ledger_path.write_text("")
    assert (
        second_data.route("runs", {"product": ["GC"]}, root=store, runs_root=runs_root)["runs"]
        == []
    )
    with pytest.raises(ValueError, match="Trade ledger count does not match"):
        second_data.route("trades", {"run": [run_id]}, root=store, runs_root=runs_root)

    stripped = json.loads(orig_report)
    stripped.pop("total_trades", None)
    report_path.write_text(json.dumps(stripped))
    assert (
        second_data.route("runs", {"product": ["GC"]}, root=store, runs_root=runs_root)["runs"]
        == []
    )
    with pytest.raises(ValueError, match="missing total_trades"):
        second_data.route("trades", {"run": [run_id]}, root=store, runs_root=runs_root)

    report_path.write_text(orig_report)
    ledger_path.write_text(orig_ledger)
    assert [
        r["id"]
        for r in second_data.route("runs", {"product": ["GC"]}, root=store, runs_root=runs_root)[
            "runs"
        ]
    ] == [run_id]
    assert (
        second_data.route("trades", {"run": [run_id]}, root=store, runs_root=runs_root)[
            "total_trades"
        ]
        == 1
    )

    # Verify overlay layer behavior on this roll-recovery trade, an incoming-delivery pivot across
    # the roll, causal pivot cutoffs, and replay pin checks using the actual TypeScript module.
    repo_root = Path(__file__).resolve().parents[3]
    overlays_ts = repo_root / "apps/research-web/src/seconds/overlays.ts"
    payload = dict(
        sessions=[
            dict(day="2021-11-23", symbol="GCZ1", segments=[[day1_s, day1_s + n]]),
            dict(day="2021-11-24", symbol="GCG2", segments=[[day2_s, day2_s + n]]),
        ],
        trade=tr,
        same_delivery_trade=dict(
            decision_t=day2_s + 2,
            entry_t=day2_s + 2,
            exit_t=day2_s + 5,
            side=1,
            entry_price=2050.0,
            exit_price=2060.0,
            stop_price=2045.0,
            target_price=2060.0,
            net_ticks=99.5,
            gross_ticks=100.0,
            exit_reason="target",
            ambiguous=False,
            crossed_unknown=False,
            symbol="GCG2",
            day="2021-11-24",
        ),
        incoming_pivot=dict(
            side="high",
            day="2021-11-24",
            symbol="GCG2",
            extreme_t=day1_s + 5,
            confirmed_t=day2_s + 4,
            level=2001.5,
            threshold=0.5,
            classification=1,
        ),
        same_day_pivot=dict(
            side="low",
            day="2021-11-24",
            symbol="GCG2",
            extreme_t=day2_s + 2,
            confirmed_t=day2_s + 6,
            level=1999.0,
            threshold=0.5,
            classification=-1,
        ),
        pin=pin,
    )
    script = """
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import ts from "typescript";

const [overlaysPath, rawPayload] = process.argv.slice(1);
const payload = JSON.parse(rawPayload);
const transpiled = ts.transpileModule(readFileSync(overlaysPath, "utf8"), {
  compilerOptions: {
    module: ts.ModuleKind.ESNext,
    target: ts.ScriptTarget.ES2022,
  },
}).outputText;
const dataUrl =
  "data:text/javascript;base64," + Buffer.from(transpiled, "utf8").toString("base64");
const mod = await import(dataUrl);
const spans = mod.buildSymbolSpans(payload.sessions);

// 1. Roll-recovery trade: GCZ1 enters on day1 (matches GCZ1) and exits on day2 (GCG2 displayed).
//    Entry triangle stays on GCZ1 with symbol tag; no exit marker, path, or boxes leak onto GCG2.
const tradeLayers = mod.replayTradeLayers([payload.trade], spans);
assert.equal(tradeLayers.some((l) => l.type === "boxes"), false, "boxes leaked across roll");
assert.equal(tradeLayers.some((l) => l.type === "segments"), false, "path leaked across roll");
const markLayer = tradeLayers.find((l) => l.type === "markers");
assert.ok(markLayer, "missing entry marker layer");
assert.equal(markLayer.scale, true, "replay fill markers must participate in y-scale");
assert.equal(markLayer.items.length, 1, "expected only entry marker, not mismatched GCG2 exit");
assert.equal(markLayer.items[0].t, payload.trade.entry_t);
assert.equal(markLayer.items[0].y, payload.trade.entry_price);
assert.equal(markLayer.items[0].text, "GCZ1→");

// 1b. Same-delivery trade with fills outside sampled candle range keeps both fills in a
//     scale-enabled marker layer so TimeChart never clips them out of the Price pane.
const sameLayers = mod.replayTradeLayers([payload.same_delivery_trade], spans);
const sameMarks = sameLayers.find((l) => l.type === "markers");
assert.ok(sameMarks, "missing same-delivery marker layer");
assert.equal(sameMarks.scale, true, "same-delivery fill markers must set scale: true");
assert.equal(sameMarks.items.length, 2, "expected both entry and exit fill markers");
assert.equal(sameMarks.items[0].y, 2050.0);
assert.equal(sameMarks.items[1].y, 2060.0);

// 2. Incoming delivery pivot: extreme occurred on GCZ1, confirmed on GCG2.
//    Extreme and lead must not leak onto GCZ1; confirmation marker + HH label stay on GCG2.
const pivLayers = mod.pivotOverlayLayers(
  [payload.incoming_pivot, payload.same_day_pivot],
  payload.same_day_pivot.confirmed_t,
  spans,
);
const leadLayer = pivLayers.find((l) => l.type === "segments");
assert.equal(leadLayer.items.length, 1, "cross-roll lead leaked onto GCZ1");
assert.equal(leadLayer.items[0].t0, payload.same_day_pivot.extreme_t);
const markerLayers = pivLayers.filter((l) => l.type === "markers");
assert.equal(markerLayers[0].scale, true, "confirmations layer must participate in y-scale");
assert.equal(markerLayers[1].scale, true, "extremes layer must participate in y-scale");
const confirmations = markerLayers[0].items;
const extremes = markerLayers[1].items;
assert.equal(confirmations.length, 2, "both GCG2 confirmations should be visible");
assert.equal(confirmations[0].t, payload.incoming_pivot.confirmed_t);
assert.equal(confirmations[0].knownAt, payload.incoming_pivot.confirmed_t);
assert.equal(confirmations[0].text, "HH");
assert.equal(extremes.length, 1, "cross-roll extreme leaked onto GCZ1");
assert.equal(extremes[0].t, payload.same_day_pivot.extreme_t);
assert.equal(extremes[0].knownAt, payload.same_day_pivot.confirmed_t);

// 3. Causal cutoff floors fractional right edges and hides unconfirmed pivots.
assert.equal(
  mod.countConfirmedAt(
    [payload.incoming_pivot, payload.same_day_pivot],
    payload.same_day_pivot.confirmed_t - 0.1,
  ),
  1,
);
assert.equal(
  mod.countConfirmedAt(
    [payload.incoming_pivot, payload.same_day_pivot],
    payload.same_day_pivot.confirmed_t,
  ),
  2,
);

// 4. Replay compatibility checks product and every pin used by the run.
const runMeta = { product: "GC", pins: { GC: payload.pin } };
assert.equal(
  mod.isReplayCompatible(runMeta, "GC", { GC: payload.pin, ES: "b".repeat(64) }),
  true,
);
assert.equal(
  mod.isReplayCompatible(runMeta, "GC", { GC: "0".repeat(64) }),
  false,
);
assert.equal(
  mod.isReplayCompatible(runMeta, "ES", { GC: payload.pin }),
  false,
);
assert.equal(
  mod.isReplayCompatible({ product: "GC", pins: {} }, "GC", { GC: payload.pin }),
  false,
);

// 5. Single-day replay equity curve is bounded to its declared clearing dates (day 1 only)
//    on a multi-day timeline, carrying flat balance within day 1 and showing no balance on day 2.
const runBounds = mod.replayRunBounds(payload.sessions, "2021-11-23", "2021-11-23");
assert.deepEqual(runBounds, { start: spans[0].start, end: spans[0].end });
const day1Exit = spans[0].start + 4;
const eqPane = mod.replayEquityPane(
  { equity_t: [day1Exit], equity_net_ticks: [3.5] },
  runBounds,
);
assert.ok(eqPane, "expected equity pane");
const eqLine = eqPane.layers.find((l) => l.type === "line");
assert.equal(eqLine.t[0], spans[0].start);
assert.equal(eqLine.y[0], 0);
assert.equal(eqLine.t[eqLine.t.length - 1], spans[0].end);
assert.equal(eqLine.y[eqLine.y.length - 1], 3.5);
const insideLegend = eqPane.legend(null, spans[0].end - 1);
assert.deepEqual(
  insideLegend.map((item) => [item.label, item.value]),
  [["verified", "1"], ["cumulative", "+3.5t"]],
);
const outsideLegend = eqPane.legend(null, spans[1].start + 2);
assert.deepEqual(
  outsideLegend.map((item) => [item.label, item.value]),
  [["replay", "outside run dates"]],
);
"""
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script, str(overlays_ts), json.dumps(payload)],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"overlay unit check failed:\n{proc.stdout}\n{proc.stderr}"


def test_cached_validation_expires_when_report_or_ledger_changes(tmp_path):
    runs_root = tmp_path / "runs"
    run_id, _, _ = _publish_bracket_replay(tmp_path, runs_root, product="GC", side=1)
    run_dir = runs_root / run_id

    first = second_runs.load_trades(runs_root, run_id)
    assert first["total_trades"] == 3

    # Mutate trades.jsonl to inject a holdout exit timestamp -> cache must expire immediately.
    ledger_path = run_dir / "trades.jsonl"
    orig_ledger = ledger_path.read_text()
    rows = [json.loads(line) for line in orig_ledger.splitlines() if line.strip()]
    rows[0]["exit_ns"] = int(datetime(2026, 9, 2, 14, 0, 0, tzinfo=UTC).timestamp()) * SECOND
    ledger_path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    with pytest.raises(ValueError, match="holdout"):
        second_runs.load_trades(runs_root, run_id)

    # Restore valid ledger, then mutate run.json to confirmation dates -> cache must expire too.
    ledger_path.write_text(orig_ledger)
    assert second_runs.load_trades(runs_root, run_id)["total_trades"] == 3
    report_path = run_dir / "run.json"
    report = json.loads(report_path.read_text())
    report["spec"]["start"] = "2023-02-01"
    report["spec"]["end"] = "2023-02-02"
    report_path.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="development"):
        second_runs.load_trades(runs_root, run_id)


def test_manifest_required_on_route_and_replacement_revalidated(tmp_path):
    runs_root = tmp_path / "runs"
    run_id, start_s, pin = _publish_bracket_replay(tmp_path, runs_root, product="GC", side=1)
    store = tmp_path / "store_GC_1"
    run_dir = runs_root / run_id
    manifest_path = store / "GC" / f"{pin}.json"
    orig_manifest = manifest_path.read_text()
    ledger_path = run_dir / "trades.jsonl"
    orig_ledger = ledger_path.read_text()

    # 1. Warm caches on the valid run.
    assert second_data.route("runs", {"product": ["GC"]}, root=store, runs_root=runs_root)["runs"]
    assert (
        second_data.route("trades", {"run": [run_id]}, root=store, runs_root=runs_root)[
            "total_trades"
        ]
        == 3
    )

    # 2. Tamper exit_ns to stay inside CME scheduled hours (+5 min) but outside the pinned
    #    dataset's 30s segment -> must fail while manifest exists AND stay rejected if manifest
    #    is subsequently removed.
    rows = [json.loads(line) for line in orig_ledger.splitlines() if line.strip()]
    rows[2]["exit_ns"] = (start_s + 300) * SECOND
    ledger_path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    with pytest.raises(ValueError, match="pinned dataset segments"):
        second_data.route("trades", {"run": [run_id]}, root=store, runs_root=runs_root)
    assert (
        second_data.route("runs", {"product": ["GC"]}, root=store, runs_root=runs_root)["runs"]
        == []
    )

    manifest_path.unlink()
    with pytest.raises(FileNotFoundError, match="Pinned dataset manifest not found"):
        second_data.route("trades", {"run": [run_id]}, root=store, runs_root=runs_root)
    assert (
        second_data.route("runs", {"product": ["GC"]}, root=store, runs_root=runs_root)["runs"]
        == []
    )

    # 3. Restore valid ledger, but replace manifest in-place with altered content -> inner
    #    second_data.manifest() cache must detect replacement and reject fingerprint mismatch.
    ledger_path.write_text(orig_ledger)
    bad_manifest = json.loads(orig_manifest)
    bad_manifest["edition"] = "tampered-edition"
    manifest_path.write_text(json.dumps(bad_manifest))
    with pytest.raises(ValueError, match="Invalid decision dataset"):
        second_data.route("trades", {"run": [run_id]}, root=store, runs_root=runs_root)
    assert (
        second_data.route("runs", {"product": ["GC"]}, root=store, runs_root=runs_root)["runs"]
        == []
    )

    # 4. Only restoring the original manifest allows both endpoints to succeed again.
    manifest_path.write_text(orig_manifest)
    assert [
        r["id"]
        for r in second_data.route("runs", {"product": ["GC"]}, root=store, runs_root=runs_root)[
            "runs"
        ]
    ] == [run_id]
    assert (
        second_data.route("trades", {"run": [run_id]}, root=store, runs_root=runs_root)[
            "total_trades"
        ]
        == 3
    )


def test_truncated_or_mismatched_ledger_rejected_and_recovers(tmp_path):
    runs_root = tmp_path / "runs"
    run_id, _, _ = _publish_bracket_replay(tmp_path, runs_root, product="GC", side=1)
    store = tmp_path / "store_GC_1"
    ledger_path = runs_root / run_id / "trades.jsonl"
    orig_lines = ledger_path.read_text().splitlines()
    assert len(orig_lines) == 3

    # Drop final complete trade line -> both discovery and trades must reject the discrepancy.
    ledger_path.write_text("\n".join(orig_lines[:2]) + "\n")
    assert (
        second_data.route("runs", {"product": ["GC"]}, root=store, runs_root=runs_root)["runs"]
        == []
    )
    with pytest.raises(ValueError, match="Trade ledger count does not match"):
        second_data.route("trades", {"run": [run_id]}, root=store, runs_root=runs_root)

    # Keep 3 rows but alter verified net_ticks -> rejected by net-ticks reconciliation.
    rows = [json.loads(line) for line in orig_lines]
    rows[0]["net_ticks"] += 5.0
    ledger_path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    with pytest.raises(ValueError, match="Verified net ticks do not match"):
        second_data.route("trades", {"run": [run_id]}, root=store, runs_root=runs_root)

    # Removing or nulling required aggregate fields (`net_ticks`, `trades`) on run.json while
    # the ledger is altered must NEVER bypass reconciliation.
    report_path = runs_root / run_id / "run.json"
    orig_report_text = report_path.read_text()
    for mutated in (
        lambda r: r.pop("net_ticks", None),
        lambda r: r.__setitem__("net_ticks", None),
        lambda r: r.pop("trades", None),
    ):
        report_obj = json.loads(orig_report_text)
        mutated(report_obj)
        report_path.write_text(json.dumps(report_obj))
        assert (
            second_data.route("runs", {"product": ["GC"]}, root=store, runs_root=runs_root)["runs"]
            == []
        )
        with pytest.raises(ValueError, match=r"missing|invalid"):
            second_data.route("trades", {"run": [run_id]}, root=store, runs_root=runs_root)

    # Removing `price` or `symbol` from one row of an otherwise intact ledger must fail BOTH
    # discovery and trades so navigation can never land on an undrawable trade.
    report_path.write_text(orig_report_text)
    for bad_key in ("price", "symbol"):
        bad_rows = [json.loads(line) for line in orig_lines]
        bad_rows[0].pop(bad_key, None)
        ledger_path.write_text("".join(json.dumps(r) + "\n" for r in bad_rows))
        assert (
            second_data.route("runs", {"product": ["GC"]}, root=store, runs_root=runs_root)["runs"]
            == []
        )
        with pytest.raises(ValueError, match=f"missing {bad_key}"):
            second_data.route("trades", {"run": [run_id]}, root=store, runs_root=runs_root)

    # Wrong nonempty contract symbol on the entry clearing date must also fail both endpoints.
    wrong_sym_rows = [json.loads(line) for line in orig_lines]
    wrong_sym_rows[0]["symbol"] = "GCG2"
    ledger_path.write_text("".join(json.dumps(r) + "\n" for r in wrong_sym_rows))
    assert (
        second_data.route("runs", {"product": ["GC"]}, root=store, runs_root=runs_root)["runs"]
        == []
    )
    with pytest.raises(ValueError, match="does not match pinned clearing date contract"):
        second_data.route("trades", {"run": [run_id]}, root=store, runs_root=runs_root)

    # Restore original report and ledger -> both endpoints succeed again.
    report_path.write_text(orig_report_text)
    ledger_path.write_text("\n".join(orig_lines) + "\n")
    assert [
        r["id"]
        for r in second_data.route("runs", {"product": ["GC"]}, root=store, runs_root=runs_root)[
            "runs"
        ]
    ] == [run_id]
    assert (
        second_data.route("trades", {"run": [run_id]}, root=store, runs_root=runs_root)[
            "total_trades"
        ]
        == 3
    )


def test_calendar_edition_shared_across_events_and_replay_routes(tmp_path, monkeypatch):
    def _clear_process_calendar_caches():
        second_data.calendar_edition.cache_clear()
        for fn in (
            rc.products,
            rc.product_term,
            rc._templates,
            rc._exceptions,
            rc._year_segments,
            rc.event_types,
            rc._rules,
            rc._dated,
            rc._venue_days,
            rc._scope_segments,
            rc._event_year,
            rc._instants,
            rc.contracts,
        ):
            fn.cache_clear()

    ref_copy = tmp_path / "reference"
    shutil.copytree(rc.DATA, ref_copy)
    monkeypatch.setattr(rc, "DATA", ref_copy)
    _clear_process_calendar_caches()
    try:
        runs_root = tmp_path / "runs"
        # Build two edition-A runs on 2021-11-23:
        # - run_mid at 14:00 UTC (inside BOTH the regular 22:00 UTC and early 18:00 UTC closes)
        # - run_late at 19:00 UTC (valid under 22:00 UTC, outside 18:00 UTC)
        mid_s = int(datetime(2021, 11, 23, 14, 0, 0, tzinfo=UTC).timestamp())
        late_s = int(datetime(2021, 11, 23, 19, 0, 0, tzinfo=UTC).timestamp())
        edition_a = second_data.calendar_edition()
        run_mid, _, pin_mid = _publish_bracket_replay(
            tmp_path, runs_root, product="GC", side=1, start_s=mid_s
        )
        store_mid = tmp_path / "store_GC_1"
        run_late, _, _ = _publish_bracket_replay(
            tmp_path, runs_root, product="GC", side=-1, start_s=late_s
        )

        # Warm /events and both replay routes under edition A.
        ev_a = second_data.route(
            "events",
            {
                "product": ["GC"],
                "start": [str(mid_s)],
                "end": [str(mid_s + 60)],
                "pins": [json.dumps({"GC": pin_mid})],
            },
            root=store_mid,
        )
        assert ev_a["edition"] == edition_a
        assert [
            r["id"]
            for r in second_data.route(
                "runs", {"product": ["GC"]}, root=store_mid, runs_root=runs_root
            )["runs"]
        ] == [run_mid]
        assert (
            second_data.route("trades", {"run": [run_mid]}, root=store_mid, runs_root=runs_root)[
                "total_trades"
            ]
            == 3
        )
        assert second_runs.load_trades(runs_root, run_late)["total_trades"] == 3

        # Edit session_exceptions.csv on disk while process is running: replay discovery/trades
        # stay pinned to the same process calendar edition and do NOT clear rc caches behind
        # /events's back.
        exc_path = ref_copy / "session_exceptions.csv"
        exc_path.write_text(
            exc_path.read_text()
            + "metals,2021-11-23,0,2021-11-22T17:00,2021-11-23T12:00,America/Chicago,"
            "holiday,document,test-early-close,test\n"
        )
        assert [
            r["id"]
            for r in second_data.route(
                "runs", {"product": ["GC"]}, root=store_mid, runs_root=runs_root
            )["runs"]
        ] == [run_mid]
        assert second_runs.load_trades(runs_root, run_late)["total_trades"] == 3
        assert second_data.calendar_edition() == edition_a
        assert rc.segments("GC", date(2021, 11, 23), date(2021, 11, 23))[0].close.hour == 22
        ev_still_a = second_data.route(
            "events",
            {
                "product": ["GC"],
                "start": [str(mid_s)],
                "end": [str(mid_s + 60)],
                "pins": [json.dumps({"GC": pin_mid})],
            },
            root=store_mid,
        )
        assert ev_still_a["events"] == ev_a["events"]

        # After a process restart (caches cleared -> edition B), /events AND BOTH replay routes
        # reject the older-edition manifest explicitly even though run_mid's 14:00 UTC trades fall
        # inside both schedules; standalone run_late is also rejected by the new 18:00 UTC close.
        _clear_process_calendar_caches()
        with pytest.raises(ValueError, match="current reference calendar"):
            second_data.route(
                "events",
                {
                    "product": ["GC"],
                    "start": [str(mid_s)],
                    "end": [str(mid_s + 60)],
                    "pins": [json.dumps({"GC": pin_mid})],
                },
                root=store_mid,
            )
        assert (
            second_data.route("runs", {"product": ["GC"]}, root=store_mid, runs_root=runs_root)[
                "runs"
            ]
            == []
        )
        with pytest.raises(ValueError, match="current reference calendar"):
            second_data.route("trades", {"run": [run_mid]}, root=store_mid, runs_root=runs_root)
        with pytest.raises(ValueError, match="scheduled development segments"):
            second_runs.load_trades(runs_root, run_late)
    finally:
        monkeypatch.undo()
        _clear_process_calendar_caches()


def test_version_hashes_exact_parsed_ledger_bytes(tmp_path, monkeypatch):
    runs_root = tmp_path / "runs"
    run_id, _, _ = _publish_bracket_replay(tmp_path, runs_root, product="GC", side=1)
    run_dir = runs_root / run_id
    ledger_path = run_dir / "trades.jsonl"
    orig_bytes = ledger_path.read_bytes()

    # Build a second distinct valid ledger B with identical aggregates (extra trailing newline).
    ledger_b_bytes = orig_bytes + b"\n"
    orig_read_bytes = Path.read_bytes
    swapped = {"done": False}

    def _swap_after_ledger_read(self):
        data = orig_read_bytes(self)
        if not swapped["done"] and self == ledger_path:
            swapped["done"] = True
            ledger_path.write_bytes(ledger_b_bytes)
        return data

    second_runs._load_validated_run_cached.cache_clear()
    monkeypatch.setattr(Path, "read_bytes", _swap_after_ledger_read)
    resp_a = second_runs.load_trades(runs_root, run_id, include_trades=False, include_summary=True)
    monkeypatch.undo()
    assert swapped["done"] is True

    # Subsequent window load reads ledger B; its version MUST differ from A's version.
    resp_b = second_runs.load_trades(runs_root, run_id, include_trades=True, include_summary=False)
    assert resp_a["version"] != resp_b["version"]


def test_armed_breakeven_trade_exposes_flag_and_initial_bracket_overlay(tmp_path):
    tick = int(0.1 * PX)
    start_s = int(datetime(2021, 11, 23, 14, 0, 0, tzinfo=UTC).timestamp())
    n = 15
    base = int(1800.0 * PX)
    raw = np.zeros((n, 6), dtype=np.int64)
    raw[:, :4] = base
    raw[:, 4] = 2
    # Horizon=8, horizon vol = 2.0 ticks -> stop=4t (0.4), target=8t (0.8), be=2t (0.2).
    vol = np.full(n, 2.0 * np.sqrt(60.0 / 8.0), dtype=np.float64)
    gate = np.zeros(n, dtype=np.float64)
    # Trade 1: enter bar 1 open (1800.0), bar 2 arms BE (+0.2), bar 3 stops at entry (1800.0).
    gate[0] = 1.0
    raw[2, 1] = base + 3 * tick
    raw[3, 2] = base - 1 * tick
    # Trade 2: enter bar 6 open (1800.0), bar 7 arms BE (+0.2), bar 8 rises above entry to target.
    gate[5] = 1.0
    raw[7, 1] = base + 3 * tick
    raw[8, 0] = base + 2 * tick
    raw[8, 2] = base + 2 * tick
    raw[8, 1] = base + 9 * tick
    raw[8, 3] = base + 8 * tick

    store = tmp_path / "store_be"
    pin = _make_dataset(
        store,
        "GC",
        [dict(day="2021-11-23", start_s=start_s, raw=raw, cols=dict(gate=gate, vol_ticks=vol))],
        ("gate", "vol_ticks"),
        tick=tick,
    )
    cfg = tmp_path / "be.json"
    cfg.write_text(
        json.dumps(
            dict(
                product="GC",
                pins={"GC": pin},
                condition="gate = 1",
                inputs=["gate"],
                start="2021-11-23",
                end="2021-11-23",
                horizon_seconds=8,
                side=1,
                round_trip_ticks=0.25,
                stop_vol=2.0,
                target_vol=4.0,
                breakeven_vol=1.0,
            )
        )
    )
    runs_root = tmp_path / "runs_be"
    run_path = second_study.run(store, cfg, runs_root, replay=True)
    run_id = run_path.parent.name

    loaded = second_data.route("trades", {"run": [run_id]}, root=store, runs_root=runs_root)
    assert loaded["total_trades"] == 2
    tr_be_stop, tr_be_target = loaded["trades"]
    assert tr_be_stop["breakeven_armed"] is True
    assert tr_be_stop["exit_reason"] == "stop"
    assert tr_be_stop["entry_price"] == pytest.approx(1800.0)
    assert tr_be_stop["exit_price"] == pytest.approx(1800.0)
    assert tr_be_stop["stop_price"] == pytest.approx(1799.6)

    assert tr_be_target["breakeven_armed"] is True
    assert tr_be_target["exit_reason"] == "target"
    assert tr_be_target["exit_price"] == pytest.approx(1800.8)

    repo_root = Path(__file__).resolve().parents[3]
    overlays_ts = repo_root / "apps/research-web/src/seconds/overlays.ts"
    payload = dict(
        sessions=[dict(day="2021-11-23", symbol="GCZ1", segments=[[start_s, start_s + n]])],
        trades=[tr_be_stop, tr_be_target],
    )
    script = """
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import ts from "typescript";

const [overlaysPath, rawPayload] = process.argv.slice(1);
const payload = JSON.parse(rawPayload);
const transpiled = ts.transpileModule(readFileSync(overlaysPath, "utf8"), {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText;
const mod = await import(
  "data:text/javascript;base64," + Buffer.from(transpiled, "utf8").toString("base64")
);
const spans = mod.buildSymbolSpans(payload.sessions);
const layers = mod.replayTradeLayers(payload.trades, spans);
const boxes = layers.find((l) => l.type === "boxes");
const marks = layers.find((l) => l.type === "markers");
assert.ok(boxes && boxes.items.length === 4, "expected initial target/stop boxes for both trades");
assert.ok(
  boxes.items.some((b) => Math.abs(b.y1 - payload.trades[0].stop_price) < 1e-9),
  "stop box must reflect initial stop_price",
);
const exitMarks = marks.items.filter((m) => m.shape === "cross");
assert.equal(exitMarks.length, 2);
assert.equal(exitMarks[0].y, payload.trades[0].exit_price);
assert.equal(exitMarks[0].text, "BE", "armed break-even stop exit must be labeled BE");
assert.equal(exitMarks[1].y, payload.trades[1].exit_price);
assert.equal(exitMarks[1].text, undefined, "profitable target exit must NOT be labeled BE");
"""
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script, str(overlays_ts), json.dumps(payload)],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"breakeven overlay check failed:\n{proc.stdout}\n{proc.stderr}"


def test_non_bracket_roll_recovery_preserves_unknown_exit_reason(tmp_path):
    tick = int(0.1 * PX)
    n = 10
    day1_s = int(datetime(2021, 11, 22, 23, 5, 0, tzinfo=UTC).timestamp())
    raw1 = np.zeros((n, 6), dtype=np.int64)
    raw1[3, :4] = int(1000.0 * PX)
    raw1[3, 4] = 1
    gate1 = np.zeros(n, dtype=np.float64)
    gate1[2] = 1.0

    day2_s = int(datetime(2021, 11, 24, 14, 0, 0, tzinfo=UTC).timestamp())
    raw2 = np.zeros((n, 6), dtype=np.int64)
    raw2[:, :4] = int(2000.0 * PX)
    raw2[:, 4] = 1
    gate2 = np.zeros(n, dtype=np.float64)

    store = tmp_path / "store_nb_roll"
    pin = _make_dataset(
        store,
        "GC",
        [
            dict(
                day="2021-11-23",
                start_s=day1_s,
                raw=raw1,
                cols=dict(gate=gate1),
                symbol="GCZ1",
                delivery="2021-12",
            ),
            dict(
                day="2021-11-24",
                start_s=day2_s,
                raw=raw2,
                cols=dict(gate=gate2),
                symbol="GCG2",
                delivery="2022-02",
                first_other_opens={"2021-12": [1, int(1003.0 * PX)]},
            ),
        ],
        ("gate",),
        tick=tick,
    )
    cfg = tmp_path / "nb_roll.json"
    cfg.write_text(
        json.dumps(
            dict(
                product="GC",
                pins={"GC": pin},
                condition="gate = 1",
                inputs=["gate"],
                start="2021-11-23",
                end="2021-11-24",
                horizon_seconds=6,
                side=1,
                round_trip_ticks=0.0,
            )
        )
    )
    runs_root = tmp_path / "runs_nb"
    run_path = second_study.run(store, cfg, runs_root, replay=True)
    run_id = run_path.parent.name

    loaded = second_data.route("trades", {"run": [run_id]}, root=store, runs_root=runs_root)
    assert loaded["total_trades"] == 1
    tr = loaded["trades"][0]
    assert tr["symbol"] == "GCZ1"
    assert tr["entry_price"] == pytest.approx(1000.0)
    assert tr["exit_price"] == pytest.approx(1003.0)
    assert tr["exit_reason"] is None


def test_causal_view_end_fractional_and_session_boundaries():
    """Verify causalViewEnd across fractional intraday edges and compressed session closures."""
    repo_root = Path(__file__).resolve().parents[3]
    overlays_ts = repo_root / "apps/research-web/src/seconds/overlays.ts"
    axis_ts = repo_root / "lib/research-charts/src/timechart/axis.ts"
    script = """
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import ts from "typescript";

const [overlaysPath, axisPath] = process.argv.slice(1);
const loadTs = async (p) => {
  const js = ts.transpileModule(readFileSync(p, "utf8"), {
    compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  return import("data:text/javascript;base64," + Buffer.from(js, "utf8").toString("base64"));
};
const [{ restoreTimelineView }, { TradingAxis }] = await Promise.all([
  loadTs(overlaysPath),
  loadTs(axisPath),
]);
const axis = new TradingAxis([
  { start: 1000, end: 1060, label: "day1" },
  { start: 2000, end: 2060, label: "day2" },
]);
assert.equal(axis.causalEnd(44.6), 1044);
assert.equal(axis.causalEnd(45.0), 1045);
assert.equal(axis.causalEnd(59.9), 1059);
assert.equal(axis.causalEnd(60.0), 1060);
assert.equal(axis.causalEnd(60.6), 1060);
assert.equal(axis.causalEnd(61.0), 2001);
assert.equal(axis.causalEnd(61.8), 2001);
assert.equal(axis.causalEnd(120.0), 2060);
assert.equal(axis.causalEnd(125.0), 2060);
assert.deepEqual(restoreTimelineView(axis, 1000, 1001, 10), { u0: -9, u1: 1 });
assert.deepEqual(restoreTimelineView(axis, 1000, 1003, 10), { u0: -7, u1: 3 });
assert.deepEqual(restoreTimelineView(axis, 1000, 1005, 10), { u0: -5, u1: 5 });
assert.deepEqual(restoreTimelineView(axis, 1000, 1007, 10), { u0: -3, u1: 7 });
assert.deepEqual(restoreTimelineView(axis, 1030, 1035, 10), { u0: 25, u1: 35 });
assert.deepEqual(restoreTimelineView(axis, 1000, 1050, 10), { u0: 0, u1: 50 });
"""
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script, str(overlays_ts), str(axis_ts)],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"causalViewEnd check failed:\n{proc.stdout}\n{proc.stderr}"
