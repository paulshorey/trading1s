import json
import os
from datetime import UTC, datetime

import numpy as np
import pytest
from backtest_runner import second_data, second_runs, second_study
from backtest_runner.feature_archive import fingerprint
from backtest_runner.second_archive import FORMAT
from backtest_runner.session_pilot import digest
from strategy_core.market import PX, SECOND


def _make_dataset(root, product, day_specs, features, *, tick):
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
        edition="fixture",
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
    assert tr["exit_reason"] == "time"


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

    runs_resp = second_data.route("runs", {"product": ["GC"]}, runs_root=runs_root)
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
        runs_root=runs_root,
    )
    assert trades_resp["run_id"] == run_id
    assert trades_resp["total_trades"] == 3
    assert trades_resp["truncated"] is True
    assert len(trades_resp["trades"]) == 2
    assert len(trades_resp["equity_t"]) == 3

    with pytest.raises(FileNotFoundError):
        second_data.route("runs", {"product": ["GC"]}, method="POST", runs_root=runs_root)
