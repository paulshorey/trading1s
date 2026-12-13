import json
from datetime import date, timedelta

import numpy as np
import pytest
from backtest_runner import second_screen, second_study
from backtest_runner.feature_archive import fingerprint
from backtest_runner.second_archive import FORMAT
from backtest_runner.session_pilot import digest
from strategy_core.market import SECOND


def _make_dataset(root, product, day_specs, features, *, tick=1):
    prod_dir = root / product
    days = {}
    ordinal = 1
    for idx, spec in enumerate(day_specs):
        day = spec["day"]
        day_dir = prod_dir / day
        day_dir.mkdir(parents=True, exist_ok=True)
        raw = spec["raw"]
        cols = spec["cols"]
        file = day_dir / "rows.npz"
        np.savez(file, raw=raw, **cols)
        start_ns = idx * 86_400 * SECOND
        days[day] = dict(
            id=day,
            rows_sha=digest(file),
            segments=spec.get("segments", [[start_ns, start_ns + len(raw) * SECOND]]),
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


def test_bracket_replay_stop_target_ambiguous_time_and_breakeven(tmp_path):
    n = 30
    raw = np.zeros((n, 6), dtype=np.int64)
    raw[:, :4] = 1_000
    raw[:, 4] = 1
    # Horizon=5, vol_ticks chosen so horizon vol = 2.0 ticks -> stop=2, target=4
    vol = np.full(n, 2.0 * np.sqrt(60.0 / 5.0), dtype=np.float64)
    gate = np.zeros(n, dtype=np.float64)

    # Trade 1: signal at 0 -> enter at bar 1 open (1000). Bar 2 hits target (1004).
    gate[0] = 1.0
    raw[2, 1] = 1_004

    # Trade 2: signal at 5 -> enter at bar 6 open (1000). Bar 7 hits BOTH stop (998) & target (1004)
    # -> ambiguous=True, conservatively resolved as stop (-2 gross).
    gate[5] = 1.0
    raw[7, 0] = 1_000
    raw[7, 1] = 1_005
    raw[7, 2] = 997

    # Trade 3: signal at 10 -> enter at bar 11 open (1000). Neither stop nor target hit -> time exit
    # at bar 16 open (1001).
    gate[10] = 1.0
    raw[16, :4] = 1_001

    # Trade 4: signal at 18 -> enter at bar 19 open (1000). Bar 20 gaps open below stop (995)
    # -> conservative gap fill at open (995, -5 gross).
    gate[18] = 1.0
    raw[20, 0] = 995
    raw[20, 1] = 999
    raw[20, 2] = 995
    raw[20, 3] = 996

    pin = _make_dataset(
        tmp_path,
        "GC",
        [dict(day="2021-11-23", raw=raw, cols=dict(gate=gate, vol_ticks=vol))],
        ("gate", "vol_ticks"),
    )
    spec = dict(
        product="GC",
        pins={"GC": pin},
        condition="gate = 1",
        inputs=["gate"],
        start="2021-11-23",
        end="2021-11-23",
        horizon_seconds=5,
        round_trip_ticks=0.5,
        stop_vol=1.0,
        target_vol=2.0,
    )
    cfg = tmp_path / "bracket.json"
    cfg.write_text(json.dumps(spec))

    # Automatically adds vol_ticks to required inputs.
    strat = second_study.Strategy(tmp_path, cfg)
    assert "vol_ticks" in strat.required

    run_path = second_study.run(tmp_path, cfg, tmp_path / "runs", replay=True)
    report = json.loads(run_path.read_text())
    trades = [
        json.loads(line) for line in (run_path.parent / "trades.jsonl").read_text().splitlines()
    ]

    assert len(trades) == 4
    assert [t["exit_reason"] for t in trades] == ["target", "stop", "time", "stop"]
    assert [t["ambiguous"] for t in trades] == [False, True, False, False]
    assert [t["gross_ticks"] for t in trades] == [4.0, -2.0, 1.0, -5.0]
    assert [t["net_ticks"] for t in trades] == [3.5, -2.5, 0.5, -5.5]
    assert trades[0]["stop_price"] == pytest.approx(998.0)
    assert trades[0]["target_price"] == pytest.approx(1_004.0)

    assert report["trades"] == 4
    assert report["gross_ticks"] == pytest.approx(-2.0)
    assert report["net_ticks"] == pytest.approx(-4.0)
    assert report["win_rate"] == pytest.approx(0.5)
    assert report["ambiguous_count"] == 1
    assert report["exit_reasons"] == {
        "stop": 2,
        "target": 1,
        "time": 1,
        "session_end": 0,
        "roll_recovery": 0,
        "after_unknown": 0,
    }
    assert report["coverage_interrupted_trades"] == 0


def test_bracket_replay_breakeven_arms_causally_for_next_bar(tmp_path):
    n = 15
    raw = np.zeros((n, 6), dtype=np.int64)
    raw[:, :4] = 1_000
    raw[:, 4] = 1
    # Horizon=6, horizon vol = 2.0 ticks -> stop=2 (998), target=4 (1004), breakeven_vol=1.0 (1002)
    vol = np.full(n, 2.0 * np.sqrt(60.0 / 6.0), dtype=np.float64)
    gate = np.zeros(n, dtype=np.float64)
    gate[0] = 1.0

    # Enter at bar 1 open (1000).
    # Bar 2 touches 1002 (arms break-even) and dips to 999 (does NOT trigger break-even on bar 2!).
    raw[2, 0] = 1_000
    raw[2, 1] = 1_002
    raw[2, 2] = 999
    raw[2, 3] = 1_001
    # Bar 3 dips to 1000 -> stopped out at break-even (1000, gross_ticks == 0.0)!
    raw[3, 0] = 1_001
    raw[3, 1] = 1_001
    raw[3, 2] = 999
    raw[3, 3] = 999

    pin = _make_dataset(
        tmp_path,
        "GC",
        [dict(day="2021-11-23", raw=raw, cols=dict(gate=gate, vol_ticks=vol))],
        ("gate", "vol_ticks"),
    )
    spec = dict(
        product="GC",
        pins={"GC": pin},
        condition="gate = 1",
        inputs=["gate"],
        start="2021-11-23",
        end="2021-11-23",
        horizon_seconds=6,
        round_trip_ticks=0.25,
        stop_vol=1.0,
        target_vol=2.0,
        breakeven_vol=1.0,
    )
    cfg = tmp_path / "be.json"
    cfg.write_text(json.dumps(spec))
    run_path = second_study.run(tmp_path, cfg, tmp_path / "runs", replay=True)
    trades = [
        json.loads(line) for line in (run_path.parent / "trades.jsonl").read_text().splitlines()
    ]
    assert len(trades) == 1
    assert trades[0]["exit_reason"] == "stop"
    assert trades[0]["breakeven_armed"] is True
    assert trades[0]["active_stop_price"] == pytest.approx(1_000.0)
    assert trades[0]["exit_price"] == pytest.approx(1_000.0)
    assert trades[0]["gross_ticks"] == pytest.approx(0.0)
    assert trades[0]["net_ticks"] == pytest.approx(-0.25)


def test_bracket_replay_session_end_and_roll_recovery(tmp_path):
    n = 10
    vol = np.full(n, 2.0 * np.sqrt(60.0 / 6.0), dtype=np.float64)

    # Day 1: signal at 2 -> enter at bar 3 (due=10), bars 3..9 have no prints after bar 3,
    # so position stays open into day 2!
    raw1 = np.zeros((n, 6), dtype=np.int64)
    raw1[3, :4] = 1_000
    raw1[3, 4] = 1
    gate1 = np.zeros(n, dtype=np.float64)
    gate1[2] = 1.0

    # Day 2: roll to 2022-02 with first_other_opens recovering 2021-12 at bar 1 (1003).
    raw2 = np.zeros((n, 6), dtype=np.int64)
    raw2[:, :4] = 2_000
    raw2[:, 4] = 1
    gate2 = np.zeros(n, dtype=np.float64)

    pin = _make_dataset(
        tmp_path,
        "GC",
        [
            dict(
                day="2021-11-23",
                raw=raw1,
                cols=dict(gate=gate1, vol_ticks=vol),
                symbol="GCZ1",
                delivery="2021-12",
            ),
            dict(
                day="2021-11-24",
                raw=raw2,
                cols=dict(gate=gate2, vol_ticks=vol),
                symbol="GCG2",
                delivery="2022-02",
                first_other_opens={"2021-12": [1, 1_003]},
            ),
        ],
        ("gate", "vol_ticks"),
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
    run_path = second_study.run(tmp_path, cfg, tmp_path / "runs", replay=True)
    report = json.loads(run_path.read_text())
    trades = [
        json.loads(line) for line in (run_path.parent / "trades.jsonl").read_text().splitlines()
    ]
    assert len(trades) == 1
    assert trades[0]["exit_reason"] == "roll_recovery"
    assert trades[0]["crossed_unknown"] is True
    assert trades[0]["gross_ticks"] == pytest.approx(3.0)
    assert report["exit_reasons"]["roll_recovery"] == 1
    assert report["verified_trades"] == 0
    assert report["net_ticks"] == pytest.approx(0.0)
    assert report["coverage_interrupted_trades"] == 1
    assert report["coverage_interrupted_gross_ticks"] == pytest.approx(3.0)


def test_second_screen_and_what_followed_log_looks_and_enforce_development(tmp_path):
    store = tmp_path / "seconds"
    looks_path = tmp_path / "looks.jsonl"
    rng = np.random.default_rng(123)
    day_specs_gc = []
    day_specs_es = []
    cur = date(2021, 10, 1)
    while len(day_specs_gc) < 5:
        if cur.weekday() < 5:
            day = cur.isoformat()
            n = 120
            for specs in (day_specs_gc, day_specs_es):
                alpha = rng.normal(0.0, 1.0, size=n)
                noise = rng.normal(0.0, 1.0, size=n)
                close = np.full(n, 5_000, dtype=np.int64)
                # Make close[i + 5] strongly correlated with alpha[i].
                for i in range(n - 5):
                    close[i + 5] = close[i] + round(4.0 * float(alpha[i]))
                raw = np.zeros((n, 6), dtype=np.int64)
                raw[:, 0] = close
                raw[:, 1] = close + 1
                raw[:, 2] = close - 1
                raw[:, 3] = close
                raw[:, 4] = 1
                vol = np.full(n, 2.0, dtype=np.float64)
                specs.append(
                    dict(day=day, raw=raw, cols=dict(alpha=alpha, noise=noise, vol_ticks=vol))
                )
        cur += timedelta(days=1)

    _make_dataset(store, "GC", day_specs_gc, ("alpha", "noise", "vol_ticks"))
    _make_dataset(store, "ES", day_specs_es, ("alpha", "noise", "vol_ticks"))

    # 1. screen_features ranks true signal `alpha` above `noise` and logs look.
    screen = second_screen.screen_features(
        store,
        ["GC", "ES"],
        features=["alpha", "noise"],
        horizons=(5,),
        sample_seconds=1,
        min_rows=20,
        resamples=100,
        looks=looks_path,
    )
    assert screen["period"] == "development"
    assert screen["pairs_tested"] == 2
    assert screen["rows"][0]["feature"] == "alpha"
    assert screen["rows"][0]["ic"] > 0.5
    assert screen["rows"][0]["passed"] is True
    assert screen["look"]["number"] == 1
    json.dumps(screen, allow_nan=False)

    # 2. what_followed summarizes positive-alpha outcomes with date-resampled SEs & looks log.
    card1 = second_screen.what_followed(
        store,
        ["GC", "ES"],
        "alpha > 0.5; noise > -10",
        horizons=(5,),
        sample_seconds=1,
        cost_ticks=0.5,
        resamples=100,
        looks=looks_path,
    )
    assert card1["period"] == "development"
    assert card1["horizons"]["5"]["match"]["mean"] > 0
    assert card1["horizons"]["5"]["match"]["mean_se"] is not None
    assert card1["horizons"]["5"]["match"]["mean_ticks"] > 0
    assert card1["look"] == {"number": 2, "condition_looks": 1}
    json.dumps(card1, allow_nan=False)

    # Reordered clauses count as the same condition look!
    card2 = second_screen.what_followed(
        store,
        ["GC", "ES"],
        "noise > -10; alpha > 0.5",
        horizons=(5,),
        sample_seconds=1,
        cost_ticks=0.5,
        resamples=100,
        looks=looks_path,
    )
    assert card2["look"] == {"number": 3, "condition_looks": 2}

    # Temporal clauses evaluate on full clearing-date arrays before sampling.
    card_temporal = second_screen.what_followed(
        store,
        ["GC"],
        "was_true(alpha > 0.5, 3)",
        horizons=(5,),
        sample_seconds=5,
        cost_ticks=0.5,
        resamples=50,
        looks=looks_path,
    )
    assert card_temporal["decisions"] > 0
    assert card_temporal["matches"] > 0
    assert card_temporal["look"] == {"number": 4, "condition_looks": 1}

    logged = [json.loads(line) for line in looks_path.read_text().splitlines()]
    assert len(logged) == 4
    assert [r["kind"] for r in logged] == [
        "second_screen",
        "second_what_followed",
        "second_what_followed",
        "second_what_followed",
    ]

    # 3. Development-period enforcement: confirmation/holdout dates are refused before reading.
    bad_store = tmp_path / "bad_seconds"
    n = 20
    raw = np.ones((n, 6), dtype=np.int64)
    raw[:, 5] = 0
    _make_dataset(
        bad_store,
        "GC",
        [dict(day="2023-02-01", raw=raw, cols=dict(alpha=np.ones(n), vol_ticks=np.ones(n)))],
        ("alpha", "vol_ticks"),
    )
    with pytest.raises(ValueError, match="development"):
        second_screen.screen_features(
            bad_store, ["GC"], horizons=(5,), sample_seconds=1, looks=looks_path
        )
    with pytest.raises(ValueError, match="development"):
        second_screen.what_followed(
            bad_store, ["GC"], "alpha > 0", horizons=(5,), sample_seconds=1, looks=looks_path
        )
    # Refused confirmation reads did NOT append to looks.jsonl.
    assert len(looks_path.read_text().splitlines()) == 4


def test_second_screen_and_what_followed_cli(tmp_path, monkeypatch, capsys):
    import sys

    from backtest_runner.bar_cli import main

    store = tmp_path / "seconds"
    looks_path = tmp_path / "looks.jsonl"
    rng = np.random.default_rng(99)
    specs = []
    cur = date(2021, 10, 1)
    while len(specs) < 3:
        if cur.weekday() < 5:
            n = 80
            alpha = rng.normal(0.0, 1.0, size=n)
            close = np.full(n, 2_000, dtype=np.int64)
            for i in range(n - 5):
                close[i + 5] = close[i] + round(3.0 * float(alpha[i]))
            raw = np.zeros((n, 6), dtype=np.int64)
            raw[:, :4] = close[:, None]
            raw[:, 4] = 1
            specs.append(
                dict(
                    day=cur.isoformat(),
                    raw=raw,
                    cols=dict(alpha=alpha, vol_ticks=np.full(n, 2.0)),
                )
            )
        cur += timedelta(days=1)
    _make_dataset(store, "GC", specs, ("alpha", "vol_ticks"))

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "research",
            "second-screen",
            "GC",
            "--features",
            "alpha",
            "--horizons",
            "5",
            "--sample-seconds",
            "1",
            "--min-rows",
            "20",
            "--resamples",
            "50",
            "--store",
            str(store),
            "--looks",
            str(looks_path),
        ],
    )
    main()
    screen_out = json.loads(capsys.readouterr().out)
    assert screen_out["kind"] == "second_screen"
    assert screen_out["rows"][0]["feature"] == "alpha"
    assert screen_out["look"]["number"] == 1

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "research",
            "second-what-followed",
            "GC",
            "--where",
            "alpha > 0.5",
            "--horizons",
            "5",
            "--sample-seconds",
            "1",
            "--cost-ticks",
            "0.25",
            "--resamples",
            "50",
            "--store",
            str(store),
            "--looks",
            str(looks_path),
        ],
    )
    main()
    followed_out = json.loads(capsys.readouterr().out)
    assert followed_out["kind"] == "second_what_followed"
    assert followed_out["horizons"]["5"]["match"]["mean"] > 0
    assert followed_out["look"] == {"number": 2, "condition_looks": 1}
    assert len(looks_path.read_text().splitlines()) == 2


def test_bracket_replay_tracks_coverage_interruptions_and_delayed_roll_recovery(tmp_path):
    n = 15
    vol = np.full(n, 2.0 * np.sqrt(60.0 / 6.0), dtype=np.float64)

    # Case 1: Entry -> unknown coverage -> subsequent bar touches target -> must exit at open
    # as `after_unknown` with crossed_unknown=True (never booking a verified target win).
    # Case 2: Entry -> unknown coverage -> no prints until roll day 2 (no recovery) -> recovery
    # on day 3 -> must carry crossed_unknown=True through roll_recovery, excluded from verified.
    raw1 = np.zeros((n, 6), dtype=np.int64)
    raw1[:, :4] = 1_000
    raw1[:, 4] = 1
    gate1 = np.zeros(n, dtype=np.float64)
    # Trade 1: signal at 0 -> enter at bar 1 open (1000). Bar 2 has unknown coverage (raw[:,5]=1).
    # Bar 3 opens at 1002 and spikes to 1006 (above target 1004): must exit at 1002 after_unknown.
    gate1[0] = 1.0
    raw1[2, :5] = 0
    raw1[2, 5] = 1
    raw1[3, 0] = 1_002
    raw1[3, 1] = 1_006
    raw1[3, 2] = 1_001
    raw1[3, 3] = 1_005

    # Trade 2: signal at 5 -> enter at bar 6 open (1000). Bars 7..14 have no prints, and bar 9
    # has unknown coverage. Position rolls into day 2 without recovery, then recovers on day 3.
    gate1[5] = 1.0
    raw1[7:, :5] = 0
    raw1[9, 5] = 1

    # Day 2: rolled to 2022-02 with NO recovery price for 2021-12.
    raw2 = np.zeros((n, 6), dtype=np.int64)
    raw2[:, :4] = 2_000
    raw2[:, 4] = 1
    gate2 = np.zeros(n, dtype=np.float64)

    # Day 3: still 2022-02, now recovers 2021-12 at bar 1 open (1003).
    raw3 = np.zeros((n, 6), dtype=np.int64)
    raw3[:, :4] = 2_005
    raw3[:, 4] = 1
    gate3 = np.zeros(n, dtype=np.float64)

    pin = _make_dataset(
        tmp_path,
        "GC",
        [
            dict(
                day="2021-11-23",
                raw=raw1,
                cols=dict(gate=gate1, vol_ticks=vol),
                symbol="GCZ1",
                delivery="2021-12",
            ),
            dict(
                day="2021-11-24",
                raw=raw2,
                cols=dict(gate=gate2, vol_ticks=vol),
                symbol="GCG2",
                delivery="2022-02",
                first_other_opens={},
            ),
            dict(
                day="2021-11-26",
                raw=raw3,
                cols=dict(gate=gate3, vol_ticks=vol),
                symbol="GCG2",
                delivery="2022-02",
                first_other_opens={"2021-12": [1, 1_003]},
            ),
        ],
        ("gate", "vol_ticks"),
    )
    spec = dict(
        product="GC",
        pins={"GC": pin},
        condition="gate = 1",
        inputs=["gate"],
        start="2021-11-23",
        end="2021-11-26",
        horizon_seconds=6,
        round_trip_ticks=0.5,
        stop_vol=1.0,
        target_vol=2.0,
    )
    cfg = tmp_path / "gap_roll.json"
    cfg.write_text(json.dumps(spec))
    run_path = second_study.run(tmp_path, cfg, tmp_path / "runs", replay=True)
    report = json.loads(run_path.read_text())
    trades = [
        json.loads(line) for line in (run_path.parent / "trades.jsonl").read_text().splitlines()
    ]
    assert len(trades) == 2
    assert trades[0]["exit_reason"] == "after_unknown"
    assert trades[0]["crossed_unknown"] is True
    assert trades[0]["exit_price"] == 1_002
    assert trades[0]["gross_ticks"] == pytest.approx(2.0)

    assert trades[1]["exit_reason"] == "roll_recovery"
    assert trades[1]["crossed_unknown"] is True
    assert trades[1]["exit_price"] == 1_003
    assert trades[1]["gross_ticks"] == pytest.approx(3.0)

    # Verified P&L must exclude both coverage-interrupted trades!
    assert report["verified_trades"] == 0
    assert report["trades"] == 0
    assert report["total_trades"] == 2
    assert report["gross_ticks"] == pytest.approx(0.0)
    assert report["net_ticks"] == pytest.approx(0.0)
    assert report["win_rate"] is None
    assert report["coverage_interrupted_trades"] == 2
    assert report["coverage_interrupted_gross_ticks"] == pytest.approx(5.0)
    assert report["coverage_interrupted_net_ticks"] == pytest.approx(4.0)
    assert report["exit_reasons"]["after_unknown"] == 1
    assert report["exit_reasons"]["roll_recovery"] == 1

    # Clean-coverage delayed roll recovery: clean Day 1 -> clean Day 2 (no recovery) ->
    # clean Day 3 (recovery). Because `first_other_opens` does not prove prior held-delivery
    # coverage, the trade must still be classified as coverage-interrupted and excluded from
    # verified P&L.
    clean_root = tmp_path / "clean_delayed_roll"
    raw_c1 = np.zeros((n, 6), dtype=np.int64)
    raw_c1[3, :4] = 1_000
    raw_c1[3, 4] = 1
    gate_c1 = np.zeros(n, dtype=np.float64)
    gate_c1[2] = 1.0
    pin_c = _make_dataset(
        clean_root,
        "GC",
        [
            dict(
                day="2021-11-23",
                raw=raw_c1,
                cols=dict(gate=gate_c1, vol_ticks=vol),
                symbol="GCZ1",
                delivery="2021-12",
            ),
            dict(
                day="2021-11-24",
                raw=raw2,
                cols=dict(gate=gate2, vol_ticks=vol),
                symbol="GCG2",
                delivery="2022-02",
                first_other_opens={},
            ),
            dict(
                day="2021-11-26",
                raw=raw3,
                cols=dict(gate=gate3, vol_ticks=vol),
                symbol="GCG2",
                delivery="2022-02",
                first_other_opens={"2021-12": [1, 1_003]},
            ),
        ],
        ("gate", "vol_ticks"),
    )
    cfg_c = clean_root / "clean_roll.json"
    cfg_c.write_text(
        json.dumps(
            dict(
                product="GC",
                pins={"GC": pin_c},
                condition="gate = 1",
                inputs=["gate"],
                start="2021-11-23",
                end="2021-11-26",
                horizon_seconds=6,
                round_trip_ticks=0.5,
                stop_vol=1.0,
                target_vol=2.0,
            )
        )
    )
    run_c = second_study.run(clean_root, cfg_c, clean_root / "runs", replay=True)
    rep_c = json.loads(run_c.read_text())
    trades_c = [
        json.loads(line) for line in (run_c.parent / "trades.jsonl").read_text().splitlines()
    ]
    assert len(trades_c) == 1
    assert trades_c[0]["exit_reason"] == "roll_recovery"
    assert trades_c[0]["crossed_unknown"] is True
    assert rep_c["verified_trades"] == 0
    assert rep_c["trades"] == 0
    assert rep_c["gross_ticks"] == pytest.approx(0.0)
    assert rep_c["net_ticks"] == pytest.approx(0.0)
    assert rep_c["coverage_interrupted_trades"] == 1
    assert rep_c["coverage_interrupted_gross_ticks"] == pytest.approx(3.0)
    assert rep_c["coverage_interrupted_net_ticks"] == pytest.approx(2.5)


def test_bracket_replay_same_delivery_time_and_session_end_after_unknown(tmp_path):
    n = 15
    vol = np.full(n, 2.0 * np.sqrt(60.0 / 5.0), dtype=np.float64)

    # Day 1 (same delivery 2021-12):
    # Trade 1: signal at 0 -> enter bar 1 open (1000, due=ordinal 7 -> bar 6). Bar 2 unknown
    # coverage, bars 3..5 no prints, first print arrives at bar 6 (expiry, open=1002).
    # Must close at bar 6 start (6*SECOND) with exit_reason="time", crossed_unknown=True.
    # Trade 2: signal at 7 -> enter bar 8 open (1000, due=ordinal 14). Bar 9 unknown coverage,
    # bars 10..14 no prints -> stays open into Day 2 (same delivery 2021-12).
    raw1 = np.zeros((n, 6), dtype=np.int64)
    raw1[1, :4] = 1_000
    raw1[1, 4] = 1
    raw1[2, 5] = 1
    raw1[6, :4] = 1_002
    raw1[6, 4] = 1
    raw1[8, :4] = 1_000
    raw1[8, 4] = 1
    raw1[9, 5] = 1
    gate1 = np.zeros(n, dtype=np.float64)
    gate1[0] = 1.0
    gate1[7] = 1.0

    # Day 2 (same delivery 2021-12): bar 0 opens at 997 -> session_end exit at 86400*SECOND.
    raw2 = np.zeros((n, 6), dtype=np.int64)
    raw2[:, :4] = 997
    raw2[:, 4] = 1
    gate2 = np.zeros(n, dtype=np.float64)

    pin = _make_dataset(
        tmp_path,
        "GC",
        [
            dict(
                day="2021-11-23",
                raw=raw1,
                cols=dict(gate=gate1, vol_ticks=vol),
                symbol="GCZ1",
                delivery="2021-12",
            ),
            dict(
                day="2021-11-24",
                raw=raw2,
                cols=dict(gate=gate2, vol_ticks=vol),
                symbol="GCZ1",
                delivery="2021-12",
            ),
        ],
        ("gate", "vol_ticks"),
    )
    cfg = tmp_path / "same_deliv_gap.json"
    cfg.write_text(
        json.dumps(
            dict(
                product="GC",
                pins={"GC": pin},
                condition="gate = 1",
                inputs=["gate"],
                start="2021-11-23",
                end="2021-11-24",
                horizon_seconds=5,
                round_trip_ticks=0.5,
                stop_vol=1.0,
                target_vol=2.0,
            )
        )
    )
    run_path = second_study.run(tmp_path, cfg, tmp_path / "runs", replay=True)
    report = json.loads(run_path.read_text())
    trades = [
        json.loads(line) for line in (run_path.parent / "trades.jsonl").read_text().splitlines()
    ]
    assert len(trades) == 2
    assert trades[0]["exit_reason"] == "time"
    assert trades[0]["crossed_unknown"] is True
    assert trades[0]["exit_ns"] == 6 * SECOND
    assert trades[0]["exit_price"] == 1_002
    assert trades[0]["gross_ticks"] == pytest.approx(2.0)

    assert trades[1]["exit_reason"] == "session_end"
    assert trades[1]["crossed_unknown"] is True
    assert trades[1]["exit_ns"] == 86_400 * SECOND
    assert trades[1]["exit_price"] == 997
    assert trades[1]["gross_ticks"] == pytest.approx(-3.0)

    assert report["verified_trades"] == 0
    assert report["trades"] == 0
    assert report["gross_ticks"] == pytest.approx(0.0)
    assert report["net_ticks"] == pytest.approx(0.0)
    assert report["coverage_interrupted_trades"] == 2
    assert report["coverage_interrupted_gross_ticks"] == pytest.approx(-1.0)
    assert report["coverage_interrupted_net_ticks"] == pytest.approx(-2.0)


def test_bracket_replay_open_first_mirrored_and_tick_grid_quantization(tmp_path):
    n = 12
    # Fractional horizon_vol=1.4 -> stop_vol=1.0 => 1 tick, target_vol=1.15 => round(1.61)=2 ticks.
    vol = np.full(n, 1.4 * np.sqrt(60.0 / 4.0), dtype=np.float64)

    for side, open_bar, high_bar, low_bar, expected_stop, expected_target, expected_fill in (
        (1, 1_003, 1_003, 998, 999, 1_002, 1_003),
        (-1, 997, 1_002, 997, 1_001, 998, 997),
    ):
        raw = np.zeros((n, 6), dtype=np.int64)
        raw[:, :4] = 1_000
        raw[:, 4] = 1
        gate = np.zeros(n, dtype=np.float64)
        gate[0] = 1.0
        # Enter at bar 1 open (1000). Bar 2 opens past target and trades through stop.
        raw[2, 0] = open_bar
        raw[2, 1] = high_bar
        raw[2, 2] = low_bar
        raw[2, 3] = open_bar

        sub = tmp_path / f"side_{side}"
        pin = _make_dataset(
            sub,
            "GC",
            [dict(day="2021-11-23", raw=raw, cols=dict(gate=gate, vol_ticks=vol))],
            ("gate", "vol_ticks"),
        )
        spec = dict(
            product="GC",
            pins={"GC": pin},
            condition="gate = 1",
            inputs=["gate"],
            start="2021-11-23",
            end="2021-11-23",
            horizon_seconds=4,
            side=side,
            round_trip_ticks=0.0,
            stop_vol=1.0,
            target_vol=1.15,
        )
        cfg = sub / "spec.json"
        cfg.write_text(json.dumps(spec))
        run_path = second_study.run(sub, cfg, sub / "runs", replay=True)
        trades = [
            json.loads(line) for line in (run_path.parent / "trades.jsonl").read_text().splitlines()
        ]
        assert len(trades) == 1
        assert trades[0]["stop_price"] == expected_stop
        assert trades[0]["target_price"] == expected_target
        assert trades[0]["exit_reason"] == "target"
        assert trades[0]["ambiguous"] is False
        assert trades[0]["exit_price"] == expected_fill
        assert trades[0]["gross_ticks"] == pytest.approx(3.0)
        # Open-triggered exit on bar 2 (spanning [2*SECOND, 3*SECOND]) is timestamped at bar start.
        assert trades[0]["exit_ns"] == 2 * SECOND

    # Intrabar touch (open strictly inside barriers) retains bar-end observation timestamp.
    raw_intra = np.zeros((n, 6), dtype=np.int64)
    raw_intra[:, :4] = 1_000
    raw_intra[:, 4] = 1
    gate_intra = np.zeros(n, dtype=np.float64)
    gate_intra[0] = 1.0
    raw_intra[2, 1] = 1_002
    sub_i = tmp_path / "intrabar_ts"
    pin_i = _make_dataset(
        sub_i,
        "GC",
        [dict(day="2021-11-23", raw=raw_intra, cols=dict(gate=gate_intra, vol_ticks=vol))],
        ("gate", "vol_ticks"),
    )
    cfg_i = sub_i / "spec.json"
    cfg_i.write_text(
        json.dumps(
            dict(
                product="GC",
                pins={"GC": pin_i},
                condition="gate = 1",
                inputs=["gate"],
                start="2021-11-23",
                end="2021-11-23",
                horizon_seconds=4,
                side=1,
                round_trip_ticks=0.0,
                stop_vol=1.0,
                target_vol=1.15,
            )
        )
    )
    run_i = second_study.run(sub_i, cfg_i, sub_i / "runs", replay=True)
    trades_i = [
        json.loads(line) for line in (run_i.parent / "trades.jsonl").read_text().splitlines()
    ]
    assert len(trades_i) == 1
    assert trades_i[0]["exit_reason"] == "target"
    assert trades_i[0]["exit_ns"] == 3 * SECOND

    # Boolean JSON `"side": true` must be rejected consistently across study, replay, and bracket
    # fit (not coerced to +1 in study/replay and rejected only in forward_bracket).
    from backtest_runner import second_fit

    bad_side_cfg = sub_i / "bool_side.json"
    bad_side_cfg.write_text(
        json.dumps(
            dict(
                product="GC",
                pins={"GC": pin_i},
                condition="gate = 1",
                inputs=["gate"],
                start="2021-11-23",
                end="2021-11-23",
                horizon_seconds=4,
                side=True,
                round_trip_ticks=0.0,
                stop_vol=1.0,
                target_vol=1.15,
            )
        )
    )
    with pytest.raises(ValueError, match="side"):
        second_study.run(sub_i, bad_side_cfg, sub_i / "runs_bool_study", replay=False)
    with pytest.raises(ValueError, match="side"):
        second_study.run(sub_i, bad_side_cfg, sub_i / "runs_bool_replay", replay=True)
    with pytest.raises(ValueError, match="side"):
        second_fit.run(
            sub_i,
            bad_side_cfg,
            sub_i / "runs_bool_fit",
            test_start=date(2021, 11, 23),
            model_type="ridge",
            target="bracket",
        )


def test_screen_rejects_missing_product_coverage_and_what_followed_uses_common_unit(tmp_path):
    store = tmp_path / "seconds"
    looks_path = tmp_path / "looks.jsonl"
    rng = np.random.default_rng(321)
    gc_days, es_days = [], []
    cur = date(2021, 10, 1)
    while len(gc_days) < 5:
        if cur.weekday() < 5:
            day = cur.isoformat()
            n = 100
            alpha_gc = rng.normal(0.0, 1.0, size=n)
            close_gc = np.full(n, 5_000, dtype=np.int64)
            for i in range(n - 5):
                close_gc[i + 5] = close_gc[i] + round(4.0 * float(alpha_gc[i]))
            raw_gc = np.zeros((n, 6), dtype=np.int64)
            raw_gc[:, :4] = close_gc[:, None]
            raw_gc[:, 4] = 1
            gc_days.append(
                dict(day=day, raw=raw_gc, cols=dict(alpha=alpha_gc, vol_ticks=np.full(n, 4.0)))
            )

            # ES has a constant feature (undefined rank correlation) and NO vol_ticks column.
            close_es = np.full(n, 4_000, dtype=np.int64)
            raw_es = np.zeros((n, 6), dtype=np.int64)
            raw_es[:, :4] = close_es[:, None]
            raw_es[:, 4] = 1
            es_days.append(dict(day=day, raw=raw_es, cols=dict(alpha=np.ones(n))))
        cur += timedelta(days=1)

    _make_dataset(store, "GC", gc_days, ("alpha", "vol_ticks"))
    _make_dataset(store, "ES", es_days, ("alpha",))

    # 1. Multi-product screen with ES undefined must NOT pass on GC alone.
    screen = second_screen.screen_features(
        store,
        ["GC", "ES"],
        features=["alpha"],
        horizons=(5,),
        sample_seconds=1,
        min_rows=20,
        resamples=100,
        looks=looks_path,
    )
    row = screen["rows"][0]
    assert row["products"]["GC"] is not None and row["products"]["GC"] > 0.5
    assert row["products"]["ES"] is None
    assert row["requested_products"] == 2
    assert row["defined_products"] == 1
    assert row["required_agreement"] == 2
    assert row["missing_products"] == ["ES"]
    assert row["insufficient_coverage"] is True
    assert row["passed"] is False

    # 2. what_followed with GC having vol_ticks=4.0 and ES lacking vol_ticks must use raw ticks
    # for BOTH products (not normalize GC to 1.0 and leave ES at 4.0).
    store_u = tmp_path / "seconds_units"
    n = 20
    # Both GC and ES move +4 ticks over horizon=2 on every decision row.
    close_drift = 1_000 + 2 * np.arange(n, dtype=np.int64)
    raw_drift = np.zeros((n, 6), dtype=np.int64)
    raw_drift[:, :4] = close_drift[:, None]
    raw_drift[:, 4] = 1
    _make_dataset(
        store_u,
        "GC",
        [
            dict(
                day="2021-10-01",
                raw=raw_drift,
                cols=dict(flag=np.ones(n), vol_ticks=np.full(n, 4.0)),
            ),
            dict(
                day="2021-10-04",
                raw=raw_drift,
                cols=dict(flag=np.ones(n), vol_ticks=np.full(n, 4.0)),
            ),
        ],
        ("flag", "vol_ticks"),
    )
    _make_dataset(
        store_u,
        "ES",
        [
            dict(day="2021-10-01", raw=raw_drift, cols=dict(flag=np.ones(n))),
            dict(day="2021-10-04", raw=raw_drift, cols=dict(flag=np.ones(n))),
        ],
        ("flag",),
    )
    card = second_screen.what_followed(
        store_u,
        ["GC", "ES"],
        "flag = 1",
        horizons=(2,),
        sample_seconds=1,
        resamples=50,
        looks=looks_path,
    )
    assert card["units"] == "ticks"
    assert card["horizons"]["2"]["match"]["mean"] == pytest.approx(4.0)
    assert card["by_product"]["2"][0]["match"]["mean"] == pytest.approx(4.0)
    assert card["by_product"]["2"][1]["match"]["mean"] == pytest.approx(4.0)


def test_screen_and_what_followed_record_and_replay_peer_pins(tmp_path, monkeypatch, capsys):
    import sys

    from backtest_runner.bar_cli import main

    store = tmp_path / "seconds"
    looks_path = tmp_path / "looks.jsonl"
    rng = np.random.default_rng(77)
    gc_days, zn_days_v1, zn_days_v2 = [], [], []
    cur = date(2021, 10, 1)
    while len(gc_days) < 4:
        if cur.weekday() < 5:
            day = cur.isoformat()
            n = 80
            zn_mom_v1 = rng.normal(0.0, 1.0, size=n)
            zn_mom_v2 = -zn_mom_v1  # Opposite sign in v2 revision!
            close_gc = np.full(n, 3_000, dtype=np.int64)
            for i in range(n - 5):
                close_gc[i + 5] = close_gc[i] + round(4.0 * float(zn_mom_v1[i]))
            raw_gc = np.zeros((n, 6), dtype=np.int64)
            raw_gc[:, :4] = close_gc[:, None]
            raw_gc[:, 4] = 1
            raw_zn = np.zeros((n, 6), dtype=np.int64)
            raw_zn[:, :4] = 1_000
            raw_zn[:, 4] = 1
            gc_days.append(dict(day=day, raw=raw_gc, cols=dict(vol_ticks=np.full(n, 2.0))))
            zn_days_v1.append(dict(day=day, raw=raw_zn, cols=dict(mom_60=zn_mom_v1)))
            zn_days_v2.append(dict(day=day, raw=raw_zn, cols=dict(mom_60=zn_mom_v2)))
        cur += timedelta(days=1)

    pin_gc = _make_dataset(store, "GC", gc_days, ("vol_ticks", "peer_ZN_mom_60"))
    pin_zn_v1 = _make_dataset(store, "ZN", zn_days_v1, ("mom_60",))
    # ES v1 lacks `peer_ZN_mom_60` so `what_followed(["GC", "ES"], ...)` skips ES.
    pin_es_v1 = _make_dataset(store, "ES", gc_days, ("vol_ticks",))

    # 1. Run GC-only screen and GC+ES what-followed with non-default options against ZN v1 & ES v1.
    screen1 = second_screen.screen_features(
        store,
        ["GC"],
        features=["peer_ZN_mom_60"],
        horizons=(5,),
        sample_seconds=1,
        min_rows=20,
        resamples=50,
        seed=777,
        looks=looks_path,
    )
    assert screen1["pins"] == {"GC": pin_gc, "ZN": pin_zn_v1}
    assert screen1["rows"][0]["ic"] > 0.5

    card1 = second_screen.what_followed(
        store,
        ["GC", "ES"],
        "peer_ZN_mom_60 > 0.5",
        horizons=(5,),
        sample_seconds=1,
        cost_ticks=0.25,
        resamples=50,
        seed=777,
        looks=looks_path,
    )
    assert card1["skipped"] == {"ES": ["peer_ZN_mom_60"]}
    assert card1["requested_products"] == ["GC", "ES"]
    assert card1["pins"] == {"ES": pin_es_v1, "GC": pin_gc, "ZN": pin_zn_v1}
    assert card1["horizons"]["5"]["match"]["mean"] > 0

    # 2. Advance ZN's `current` to v2 (opposite sign) and ES's `current` to v2 (adds peer feature).
    prod_zn = store / "ZN"
    days_v2 = {}
    ordinal = 1
    for idx, spec in enumerate(zn_days_v2):
        day = spec["day"]
        day_dir = prod_zn / f"{day}_v2"
        day_dir.mkdir(parents=True, exist_ok=True)
        file = day_dir / "rows.npz"
        np.savez(file, raw=spec["raw"], **spec["cols"])
        start_ns = idx * 86_400 * SECOND
        days_v2[day] = dict(
            id=f"{day}_v2",
            rows_sha=digest(file),
            segments=[[start_ns, start_ns + len(spec["raw"]) * SECOND]],
            first=ordinal,
            symbol="ZNZ1",
            delivery="2021-12",
            status="active",
            first_other_opens={},
            tick=1,
        )
        ordinal += len(spec["raw"])
    seal_v2 = dict(
        format=FORMAT, product="ZN", edition="fixture", days=days_v2, features={"mom_60": {}}
    )
    pin_zn_v2 = fingerprint(seal_v2)
    (prod_zn / (pin_zn_v2 + ".json")).write_text(json.dumps(seal_v2))
    (prod_zn / "current").write_text(pin_zn_v2)
    assert pin_zn_v2 != pin_zn_v1

    pin_es_v2 = _make_dataset(store, "ES", gc_days, ("vol_ticks", "peer_ZN_mom_60"))
    assert pin_es_v2 != pin_es_v1

    # 3. Reconstruct BOTH CLI retries purely from the saved `looks.jsonl` records and verify
    # exact digest reproduction even after peer & skipped-product `current` pointers advanced.
    initial_logged = [json.loads(line) for line in looks_path.read_text().splitlines()]
    assert len(initial_logged) == 2
    rec_screen, rec_card = initial_logged[0]["request"], initial_logged[1]["request"]

    screen_argv = [
        "research",
        "second-screen",
        *rec_screen["products"],
        "--features",
        ",".join(rec_screen["features"]),
        "--horizons",
        ",".join(str(h) for h in rec_screen["horizons"]),
        "--sample-seconds",
        str(rec_screen["sample_seconds"]),
        "--min-rows",
        str(rec_screen["min_rows"]),
        "--resamples",
        str(rec_screen["resamples"]),
        "--seed",
        str(rec_screen["seed"]),
        "--pins",
        json.dumps(rec_screen["pins"]),
        "--store",
        str(store),
        "--looks",
        str(looks_path),
    ]
    if not rec_screen["common_rows"]:
        screen_argv.append("--per-feature")
    monkeypatch.setattr(sys, "argv", screen_argv)
    main()
    screen2 = json.loads(capsys.readouterr().out)
    assert screen2["rows"][0]["ic"] == pytest.approx(screen1["rows"][0]["ic"])

    card_argv = [
        "research",
        "second-what-followed",
        *rec_card["requested_products"],
        "--where",
        rec_card["condition"],
        "--horizons",
        ",".join(str(h) for h in rec_card["horizons"]),
        "--sample-seconds",
        str(rec_card["sample_seconds"]),
        "--cost-ticks",
        str(rec_card["cost_ticks"]),
        "--resamples",
        str(rec_card["resamples"]),
        "--seed",
        str(rec_card["seed"]),
        "--pins",
        json.dumps(rec_card["pins"]),
        "--store",
        str(store),
        "--looks",
        str(looks_path),
    ]
    monkeypatch.setattr(sys, "argv", card_argv)
    main()
    card2 = json.loads(capsys.readouterr().out)
    assert card2["skipped"] == {"ES": ["peer_ZN_mom_60"]}
    assert card2["horizons"]["5"]["match"]["mean"] == pytest.approx(
        card1["horizons"]["5"]["match"]["mean"]
    )

    logged = [json.loads(line) for line in looks_path.read_text().splitlines()]
    assert len(logged) == 4
    assert logged[0]["pins"] == {"GC": pin_gc, "ZN": pin_zn_v1}
    assert logged[1]["pins"] == {"ES": pin_es_v1, "GC": pin_gc, "ZN": pin_zn_v1}
    assert logged[0]["provenance"]["code"]["research_stats.py"]
    assert logged[0]["provenance"]["code"]["decision_view.py"]
    assert logged[0]["provenance"]["code"]["second_archive.py"]
    assert logged[0]["provenance"]["code"]["calendar_features.py"]
    assert logged[0]["provenance"]["uv_lock_sha"]
    assert logged[1]["provenance"]["code"]["conditions.py"]
    assert logged[1]["horizon_rows"]["5"]["match"] > 0
    assert logged[1]["horizon_rows"]["5"]["base"] > 0
    assert logged[2]["digest"] == logged[0]["digest"]
    assert logged[3]["digest"] == logged[1]["digest"]


def test_screen_passes_repeated_dates_with_zero_bootstrap_se_but_not_single_date(tmp_path):
    store = tmp_path / "seconds_zero_se"
    looks_path = tmp_path / "looks.jsonl"
    n = 40
    # Identical perfect monotonic relationship on every clearing date -> ic=1.0, se=0.0,
    # and 100% of bootstrap draws are finite.
    alpha = np.arange(n, dtype=np.float64)
    close = 1_000 + np.cumsum(np.arange(n, dtype=np.int64))
    raw = np.zeros((n, 6), dtype=np.int64)
    raw[:, :4] = close[:, None]
    raw[:, 4] = 1
    day_specs = [
        dict(day=d, raw=raw, cols=dict(alpha=alpha, vol_ticks=np.full(n, 2.0)))
        for d in ("2021-10-01", "2021-10-04", "2021-10-05")
    ]
    _make_dataset(store, "GC", day_specs, ("alpha", "vol_ticks"))

    rep_multi = second_screen.screen_features(
        store,
        ["GC"],
        features=["alpha"],
        horizons=(2,),
        sample_seconds=1,
        min_rows=10,
        resamples=50,
        looks=looks_path,
    )
    row_multi = rep_multi["rows"][0]
    assert row_multi["dates"] == 3
    assert row_multi["ic"] == pytest.approx(1.0)
    assert row_multi["se"] == pytest.approx(0.0)
    assert row_multi["finite_bootstrap_draws"] == 50
    assert row_multi["insufficient_bootstrap"] is False
    assert row_multi["t_stat"] is None
    assert row_multi["passed"] is True

    # Verified zero-SE pass (JSON-safe t_stat=None) must rank ahead of finite-t failures and
    # undefined features when screened together.
    store_rank = tmp_path / "seconds_zero_se_rank"
    rng_r = np.random.default_rng(19)
    rank_days = []
    for d in ("2021-10-01", "2021-10-04", "2021-10-05"):
        rank_days.append(
            dict(
                day=d,
                raw=raw,
                cols=dict(
                    perfect=alpha,
                    weak_noise=rng_r.normal(0.0, 1.0, size=n),
                    const_undef=np.ones(n, dtype=np.float64),
                    vol_ticks=np.full(n, 2.0),
                ),
            )
        )
    _make_dataset(
        store_rank, "GC", rank_days, ("perfect", "weak_noise", "const_undef", "vol_ticks")
    )
    rep_rank = second_screen.screen_features(
        store_rank,
        ["GC"],
        features=["weak_noise", "const_undef", "perfect"],
        horizons=(2,),
        sample_seconds=1,
        min_rows=10,
        resamples=50,
        common_rows=False,
        looks=looks_path,
    )
    ranked_names = [r["feature"] for r in rep_rank["rows"]]
    assert ranked_names == ["perfect", "weak_noise", "const_undef"]
    assert rep_rank["rows"][0]["passed"] is True and rep_rank["rows"][0]["t_stat"] is None
    assert rep_rank["rows"][1]["t_stat"] is not None and rep_rank["rows"][1]["passed"] is False
    assert rep_rank["rows"][2]["t_stat"] is None and rep_rank["rows"][2]["passed"] is False

    # Single date cannot estimate SE -> se is None -> must NOT pass.
    rep_one = second_screen.screen_features(
        store,
        ["GC"],
        features=["alpha"],
        horizons=(2,),
        sample_seconds=1,
        start="2021-10-01",
        end="2021-10-01",
        min_rows=10,
        resamples=50,
        looks=looks_path,
    )
    row_one = rep_one["rows"][0]
    assert row_one["dates"] == 1
    assert row_one["ic"] == pytest.approx(1.0)
    assert row_one["se"] is None
    assert row_one["insufficient_bootstrap"] is True
    assert row_one["t_stat"] is None
    assert row_one["passed"] is False

    # Two dates where each date individually has constant feature & outcome (low vs high):
    # single-date bootstrap draws are undefined (NaN), leaving ~50% incomplete draws ->
    # must withhold pass even though remaining finite draws all have ic=1.0 (zero spread).
    store_deg = tmp_path / "seconds_degenerate_boot"
    raw_lo = np.zeros((n, 6), dtype=np.int64)
    raw_lo[:, :4] = 1_000
    raw_lo[:, 4] = 1
    raw_hi = np.zeros((n, 6), dtype=np.int64)
    raw_hi[:, :4] = (1_000 + np.arange(n, dtype=np.int64))[:, None]
    raw_hi[:, 4] = 1
    _make_dataset(
        store_deg,
        "GC",
        [
            dict(
                day="2021-10-01",
                raw=raw_lo,
                cols=dict(alpha=np.zeros(n), vol_ticks=np.full(n, 2.0)),
            ),
            dict(
                day="2021-10-04",
                raw=raw_hi,
                cols=dict(alpha=np.ones(n), vol_ticks=np.full(n, 2.0)),
            ),
        ],
        ("alpha", "vol_ticks"),
    )
    rep_deg = second_screen.screen_features(
        store_deg,
        ["GC"],
        features=["alpha"],
        horizons=(2,),
        sample_seconds=1,
        min_rows=10,
        resamples=100,
        looks=looks_path,
    )
    row_deg = rep_deg["rows"][0]
    assert row_deg["ic"] == pytest.approx(1.0)
    assert row_deg["finite_bootstrap_draws"] < 100
    assert row_deg["insufficient_bootstrap"] is True
    assert row_deg["passed"] is False

    # Heterogeneous two-date fixture with resamples=2 where both draws pick the same date
    # composition by chance: measured draw spread is 0, but per-date correlations differ ->
    # must withhold pass rather than treating a chance repeated draw as zero uncertainty.
    store_het = tmp_path / "seconds_het_zero_se"
    rng_h = np.random.default_rng(7)
    alpha_h1 = np.arange(n, dtype=np.float64)
    close_h1 = 1_000 + np.cumsum(np.arange(n, dtype=np.int64))  # day 1: perfect +1.0 IC
    raw_h1 = np.zeros((n, 6), dtype=np.int64)
    raw_h1[:, :4] = close_h1[:, None]
    raw_h1[:, 4] = 1
    alpha_h2 = rng_h.normal(0.0, 1.0, size=n)
    close_h2 = 1_000 + rng_h.integers(-3, 4, size=n).cumsum()  # day 2: noisy different IC
    raw_h2 = np.zeros((n, 6), dtype=np.int64)
    raw_h2[:, :4] = close_h2[:, None]
    raw_h2[:, 4] = 1
    _make_dataset(
        store_het,
        "GC",
        [
            dict(
                day="2021-10-01", raw=raw_h1, cols=dict(alpha=alpha_h1, vol_ticks=np.full(n, 2.0))
            ),
            dict(
                day="2021-10-04", raw=raw_h2, cols=dict(alpha=alpha_h2, vol_ticks=np.full(n, 2.0))
            ),
        ],
        ("alpha", "vol_ticks"),
    )
    # Find a seed where both 2-date draws have identical composition (sum of indices equal).
    dup_seed = next(
        s
        for s in range(100)
        if len({tuple(sorted(r.tolist())) for r in np.random.default_rng(s).integers(0, 2, (2, 2))})
        == 1
    )
    rep_het = second_screen.screen_features(
        store_het,
        ["GC"],
        features=["alpha"],
        horizons=(2,),
        sample_seconds=1,
        min_rows=10,
        resamples=2,
        seed=dup_seed,
        looks=looks_path,
    )
    row_het = rep_het["rows"][0]
    assert row_het["se"] is None
    assert row_het["insufficient_bootstrap"] is True
    assert row_het["passed"] is False

    # Simpson's-paradox opposite-offset two-date fixture: each clearing date individually has
    # within-date correlation +1 ([(1,3),(2,4)] vs [(3,1),(4,2)]), yet pooled IC is -0.6.
    # Even when resamples=2 repeats the same draw composition, per-date moments differ ->
    # must withhold pass (se is None, insufficient_bootstrap is True).
    store_simp = tmp_path / "seconds_simpson_zero_se"
    raw_s1 = np.zeros((4, 6), dtype=np.int64)
    raw_s1[:, :4] = np.array([1_000, 1_000, 1_003, 1_004])[:, None]
    raw_s1[:, 4] = 1
    raw_s2 = np.zeros((4, 6), dtype=np.int64)
    raw_s2[:, :4] = np.array([1_000, 1_000, 1_001, 1_002])[:, None]
    raw_s2[:, 4] = 1
    _make_dataset(
        store_simp,
        "GC",
        [
            dict(
                day="2021-10-01",
                raw=raw_s1,
                cols=dict(alpha=np.array([1.0, 2.0, 0.0, 0.0]), vol_ticks=np.full(4, 2.0)),
            ),
            dict(
                day="2021-10-04",
                raw=raw_s2,
                cols=dict(alpha=np.array([3.0, 4.0, 0.0, 0.0]), vol_ticks=np.full(4, 2.0)),
            ),
        ],
        ("alpha", "vol_ticks"),
    )
    rep_simp = second_screen.screen_features(
        store_simp,
        ["GC"],
        features=["alpha"],
        horizons=(2,),
        sample_seconds=1,
        min_rows=2,
        resamples=2,
        seed=dup_seed,
        looks=looks_path,
    )
    row_simp = rep_simp["rows"][0]
    assert row_simp["ic"] == pytest.approx(-0.6)
    assert row_simp["se"] is None
    assert row_simp["insufficient_bootstrap"] is True
    assert row_simp["passed"] is False

    # Genuine invariant correlation across different-mean dates (`x=y` on [0,0,0,1] vs [0,1,1,1]):
    # every single-date, leave-one-out, and bootstrap resample has IC=1.0 -> must pass.
    store_inv = tmp_path / "seconds_inv_diff_mean"
    raw_i1 = np.zeros((6, 6), dtype=np.int64)
    raw_i1[:, :4] = np.array([1_000, 1_000, 1_000, 1_000, 1_000, 1_001])[:, None]
    raw_i1[:, 4] = 1
    raw_i2 = np.zeros((6, 6), dtype=np.int64)
    raw_i2[:, :4] = np.array([1_000, 1_000, 1_000, 1_001, 1_001, 1_002])[:, None]
    raw_i2[:, 4] = 1
    _make_dataset(
        store_inv,
        "GC",
        [
            dict(
                day="2021-10-01",
                raw=raw_i1,
                cols=dict(
                    alpha=np.array([0.0, 0.0, 0.0, 1.0, 0.0, 0.0]), vol_ticks=np.full(6, 2.0)
                ),
            ),
            dict(
                day="2021-10-04",
                raw=raw_i2,
                cols=dict(
                    alpha=np.array([0.0, 1.0, 1.0, 1.0, 0.0, 0.0]), vol_ticks=np.full(6, 2.0)
                ),
            ),
        ],
        ("alpha", "vol_ticks"),
    )
    rep_inv = second_screen.screen_features(
        store_inv,
        ["GC"],
        features=["alpha"],
        horizons=(2,),
        sample_seconds=1,
        min_rows=2,
        resamples=40,
        looks=looks_path,
    )
    row_inv = rep_inv["rows"][0]
    assert row_inv["ic"] == pytest.approx(1.0)
    assert row_inv["se"] == pytest.approx(0.0)
    assert row_inv["insufficient_bootstrap"] is False
    assert row_inv["passed"] is True
    assert "2019-2022" in row_inv["eras"]

    # Unequal-size constant-date fixture (Date A has [0,1,1,1], Date B has six 1s, x = y):
    # Date B alone is constant, so resampling [B, B] has undefined correlation even though
    # float64 rounding in sum(x^2) - sum(x)^2/n can leave a tiny positive residual. Exact
    # per-date min/max tracking must flag [B, B] draws as NaN and withhold pass.
    store_const_b = tmp_path / "seconds_unequal_const_b"
    raw_cb1 = np.zeros((6, 6), dtype=np.int64)
    raw_cb1[:, :4] = np.array([1_000, 1_000, 1_000, 1_001, 1_001, 1_002])[:, None]
    raw_cb1[:, 4] = 1
    raw_cb2 = np.zeros((8, 6), dtype=np.int64)
    raw_cb2[:, :4] = np.array([1_000, 1_000, 1_001, 1_001, 1_002, 1_002, 1_003, 1_003])[:, None]
    raw_cb2[:, 4] = 1
    _make_dataset(
        store_const_b,
        "GC",
        [
            dict(
                day="2021-10-01",
                raw=raw_cb1,
                cols=dict(
                    alpha=np.array([0.0, 1.0, 1.0, 1.0, 0.0, 0.0]), vol_ticks=np.full(6, 2.0)
                ),
            ),
            dict(
                day="2021-10-04",
                raw=raw_cb2,
                cols=dict(alpha=np.ones(8, dtype=np.float64), vol_ticks=np.full(8, 2.0)),
            ),
        ],
        ("alpha", "vol_ticks"),
    )
    rep_cb = second_screen.screen_features(
        store_const_b,
        ["GC"],
        features=["alpha"],
        horizons=(2,),
        sample_seconds=1,
        min_rows=2,
        resamples=50,
        looks=looks_path,
    )
    row_cb = rep_cb["rows"][0]
    assert row_cb["finite_bootstrap_draws"] < 50
    assert row_cb["insufficient_bootstrap"] is True
    assert row_cb["passed"] is False

    # Four-date zero-correlation counterexample: every single-date, pooled, and leave-one-out
    # correlation is 0, yet mixed pairs like (d0, d2) have correlation -1/15. Two distinct draws
    # that both yield 0 must NOT produce se=0 / insufficient_bootstrap=False.
    from strategy_core import research_stats

    d_parts = []
    for d_code, (mx, my) in (
        (20211001, (0.5, 0.0)),
        (20211004, (-0.5, 0.0)),
        (20211005, (0.0, 0.5)),
        (20211006, (0.0, -0.5)),
    ):
        xs = np.array([mx - 1.0, mx - 1.0, mx + 1.0, mx + 1.0])
        ys = np.array([my - 1.0, my + 1.0, my - 1.0, my + 1.0])
        d_parts.append(research_stats.date_sums(xs, ys, np.full(4, d_code, dtype=np.int64)))
    # Find a seed with 2 distinct draws whose correlations are both 0 (e.g. single-date draws).
    zero_seed = next(
        s
        for s in range(2000)
        if len({tuple(sorted(r.tolist())) for r in np.random.default_rng(s).integers(0, 4, (2, 4))})
        == 2
        and all(
            abs(research_stats.correlation(sum(d_parts[i][1][:, 0] for i in r))) < 1e-12
            for r in np.random.default_rng(s).integers(0, 4, (2, 4))
        )
    )
    res_four = research_stats.pooled_rank_corr(d_parts, min_rows=2, resamples=2, seed=zero_seed)
    assert res_four["ic"] == pytest.approx(0.0)
    assert res_four["se"] is None
    assert res_four["insufficient_bootstrap"] is True

    # Negative seed is rejected BEFORE reading outcomes or logging in both screen commands.
    looks_before_seed = len(looks_path.read_text().splitlines())
    with pytest.raises(ValueError, match="non-negative"):
        second_screen.screen_features(
            store, ["GC"], features=["alpha"], horizons=(2,), seed=-1, looks=looks_path
        )
    with pytest.raises(ValueError, match="non-negative"):
        second_screen.what_followed(
            store, ["GC"], "alpha >= 0", horizons=(2,), seed=-1, looks=looks_path
        )
    assert len(looks_path.read_text().splitlines()) == looks_before_seed
    # Valid retry succeeds and logs exactly one look.
    ok_seed = second_screen.screen_features(
        store,
        ["GC"],
        features=["alpha"],
        horizons=(2,),
        sample_seconds=1,
        min_rows=10,
        resamples=20,
        seed=42,
        looks=looks_path,
    )
    assert ok_seed["rows"][0]["passed"] is True
    assert len(looks_path.read_text().splitlines()) == looks_before_seed + 1

    # what_followed with resamples=1 must NOT report bogus 0.0 SE on multi-date means.
    card_one_draw = second_screen.what_followed(
        store,
        ["GC"],
        "alpha >= 0",
        horizons=(2,),
        sample_seconds=1,
        resamples=1,
        looks=looks_path,
    )
    assert card_one_draw["horizons"]["2"]["match"]["mean_se"] is None
    assert card_one_draw["horizons"]["2"]["match"]["up_se"] is None
    assert card_one_draw["horizons"]["2"]["match"]["mean_ticks_se"] is None


def test_screen_joint_mask_vs_per_feature_availability(tmp_path):
    store = tmp_path / "seconds_joint"
    looks_path = tmp_path / "looks.jsonl"
    rng = np.random.default_rng(11)
    n = 60
    day_specs = []
    for day in ("2021-10-01", "2021-10-04", "2021-10-05"):
        full_sig = rng.normal(0.0, 1.0, size=n)
        partial_sig = full_sig.copy()
        # Missing on the first half of every session (like a post-confirmation pivot).
        partial_sig[: n // 2] = np.nan
        close = np.full(n, 2_000, dtype=np.int64)
        for i in range(n - 2):
            close[i + 2] = close[i] + round(4.0 * float(full_sig[i]))
        raw = np.zeros((n, 6), dtype=np.int64)
        raw[:, :4] = close[:, None]
        raw[:, 4] = 1
        day_specs.append(
            dict(
                day=day,
                raw=raw,
                cols=dict(full_sig=full_sig, partial_sig=partial_sig, vol_ticks=np.full(n, 2.0)),
            )
        )
    _make_dataset(store, "GC", day_specs, ("full_sig", "partial_sig", "vol_ticks"))

    # Default common_rows=True evaluates both features on identical joint rows and reports cost.
    joint_rep = second_screen.screen_features(
        store,
        ["GC"],
        features=["full_sig", "partial_sig"],
        horizons=(2,),
        sample_seconds=1,
        min_rows=10,
        resamples=50,
        looks=looks_path,
    )
    assert joint_rep["common_rows"] is True
    by_feat = {r["feature"]: r for r in joint_rep["rows"]}
    assert by_feat["full_sig"]["rows"] == by_feat["partial_sig"]["rows"]
    assert by_feat["full_sig"]["ic"] == pytest.approx(by_feat["partial_sig"]["ic"])
    cov = joint_rep["joint_coverage"]["2"]["GC"]
    assert cov["dropped_rows"] == 3 * (n // 2)
    assert cov["joint_rows"] == by_feat["full_sig"]["rows"]

    # Discovery mode (common_rows=False) allows each feature its own finite rows.
    per_rep = second_screen.screen_features(
        store,
        ["GC"],
        features=["full_sig", "partial_sig"],
        horizons=(2,),
        sample_seconds=1,
        min_rows=10,
        resamples=50,
        common_rows=False,
        looks=looks_path,
    )
    assert per_rep["common_rows"] is False
    per_by_feat = {r["feature"]: r for r in per_rep["rows"]}
    assert per_by_feat["full_sig"]["rows"] > per_by_feat["partial_sig"]["rows"]


def test_screen_catalog_default_handles_all_nan_column_and_joint_uses_common_products(tmp_path):
    store = tmp_path / "seconds_catalog"
    looks_path = tmp_path / "looks.jsonl"
    rng = np.random.default_rng(55)
    n = 60
    products = ("GC", "ES", "NQ", "CL", "ZN")
    for prod in products:
        specs = []
        for day in ("2021-10-01", "2021-10-04", "2021-10-05"):
            feat_b = rng.normal(0.0, 1.0, size=n)
            # Feature A matches B on 4 products but is finite & constant on ES.
            feat_a = np.ones(n, dtype=np.float64) if prod == "ES" else feat_b.copy()
            close = np.full(n, 3_000, dtype=np.int64)
            for i in range(n - 2):
                close[i + 2] = close[i] + round(4.0 * float(feat_b[i]))
            raw = np.zeros((n, 6), dtype=np.int64)
            raw[:, :4] = close[:, None]
            raw[:, 4] = 1
            specs.append(
                dict(
                    day=day,
                    raw=raw,
                    cols=dict(
                        feat_a=feat_a,
                        feat_b=feat_b,
                        globex_halt_until=np.full(n, np.nan),
                        vol_ticks=np.full(n, 2.0),
                    ),
                )
            )
        _make_dataset(store, prod, specs, ("feat_a", "feat_b", "globex_halt_until", "vol_ticks"))

    # 1. Default catalog discovery (`features=None`) must NOT zero out observed features even
    # when an all-NaN feature (like `globex_halt.until`) is in the common catalog.
    cat_rep = second_screen.screen_features(
        store,
        ["GC", "ES"],
        horizons=(2,),
        sample_seconds=1,
        min_rows=10,
        resamples=40,
        looks=looks_path,
    )
    assert cat_rep["common_rows"] is False
    cat_by_feat = {r["feature"]: r for r in cat_rep["rows"]}
    assert cat_by_feat["feat_b"]["rows"] > 0 and cat_by_feat["feat_b"]["passed"] is True
    assert cat_by_feat["feat_b"]["pooled_products"] == ["GC", "ES"]
    assert cat_by_feat["feat_b"]["excluded_from_pool"] == []
    # In catalog per-feature mode, feat_a is constant on ES -> pooled_products lists GC only.
    assert cat_by_feat["feat_a"]["pooled_products"] == ["GC"]
    assert cat_by_feat["feat_a"]["excluded_from_pool"] == ["ES"]
    assert cat_by_feat["globex_halt_until"]["rows"] == 0
    assert cat_by_feat["globex_halt_until"]["pooled_products"] == []
    assert cat_by_feat["globex_halt_until"]["excluded_from_pool"] == ["GC", "ES"]

    # 2. Explicit joint mode without `--features` is refused before reading outcomes or logging.
    looks_before = len(looks_path.read_text().splitlines())
    with pytest.raises(ValueError, match="explicit features"):
        second_screen.screen_features(
            store,
            ["GC", "ES"],
            horizons=(2,),
            sample_seconds=1,
            common_rows=True,
            looks=looks_path,
        )
    assert len(looks_path.read_text().splitlines()) == looks_before

    # Explicit joint mode with an all-NaN feature returns a logged zero-row report identifying
    # the responsible feature (never disappearing from looks.jsonl before a narrower retry).
    empty_rep = second_screen.screen_features(
        store,
        ["GC", "ES"],
        features=["feat_b", "globex_halt_until"],
        horizons=(2,),
        sample_seconds=1,
        looks=looks_path,
    )
    assert empty_rep["empty_joint_intersection"] is True
    assert empty_rep["empty_intersection_features"] == ["globex_halt_until"]
    assert empty_rep["passed"] == []
    assert all(r["rows"] == 0 for r in empty_rep["rows"])

    narrow_rep = second_screen.screen_features(
        store,
        ["GC", "ES"],
        features=["feat_b"],
        horizons=(2,),
        sample_seconds=1,
        min_rows=10,
        resamples=40,
        looks=looks_path,
    )
    assert narrow_rep["empty_joint_intersection"] is False
    assert narrow_rep["rows"][0]["passed"] is True
    # Both the zero-row attempt and the narrower retry are recorded in looks.jsonl with
    # compact per-horizon coverage summaries on the persisted records.
    after_logs = [json.loads(line) for line in looks_path.read_text().splitlines()]
    assert len(after_logs) == looks_before + 2
    first_rec, second_rec = after_logs[-2], after_logs[-1]
    assert first_rec["features"] == ["feat_b", "globex_halt_until"]
    assert first_rec["empty_joint_intersection"] is True
    assert first_rec["empty_intersection_features"] == ["globex_halt_until"]
    assert first_rec["horizon_coverage"]["2"]["target_rows"] > 0
    assert first_rec["horizon_coverage"]["2"]["joint_rows"] == 0
    assert first_rec["horizon_coverage"]["2"]["empty_joint_intersection"] is True
    assert first_rec["horizon_coverage"]["2"]["pooled_products"] == []
    assert second_rec["features"] == ["feat_b"]
    assert second_rec["empty_joint_intersection"] is False
    assert second_rec["horizon_coverage"]["2"]["joint_rows"] > 0
    assert second_rec["horizon_coverage"]["2"]["pooled_products"] == ["GC", "ES"]

    # 3. Five-product joint comparison: feat_a is constant on ES while feat_b varies on all 5.
    # Joint mode must pool BOTH features over the same 4-product set while keeping per-product ICs.
    joint_5 = second_screen.screen_features(
        store,
        list(products),
        features=["feat_a", "feat_b"],
        horizons=(2,),
        sample_seconds=1,
        min_rows=10,
        resamples=40,
        looks=looks_path,
    )
    assert joint_5["common_rows"] is True
    j5 = {r["feature"]: r for r in joint_5["rows"]}
    expected_pool = ["GC", "NQ", "CL", "ZN"]
    assert j5["feat_a"]["pooled_products"] == expected_pool
    assert j5["feat_b"]["pooled_products"] == expected_pool
    assert j5["feat_a"]["excluded_from_pool"] == ["ES"]
    assert j5["feat_b"]["excluded_from_pool"] == ["ES"]
    assert j5["feat_a"]["rows"] == j5["feat_b"]["rows"]
    assert j5["feat_a"]["ic"] == pytest.approx(j5["feat_b"]["ic"])
    assert j5["feat_a"]["products"]["ES"] is None
    assert j5["feat_b"]["products"]["ES"] is not None
    # Persisted look record distinguishes pre-exclusion joint_rows from pooled_rows.
    j5_rec = json.loads(looks_path.read_text().splitlines()[-1])
    hc = j5_rec["horizon_coverage"]["2"]
    assert hc["joint_rows"] == 5 * 3 * (n - 2)
    assert hc["pooled_rows"] == j5["feat_a"]["rows"] == 4 * 3 * (n - 2)
    assert hc["pooled_products"] == expected_pool

    # 4. Malformed date bound (e.g. `--end 2021-2-01`) must be rejected before reading or logging.
    import sys

    from backtest_runner.bar_cli import main

    looks_count_before = len(looks_path.read_text().splitlines())
    orig_argv = sys.argv
    try:
        sys.argv = [
            "research",
            "second-screen",
            "GC",
            "--features",
            "feat_b",
            "--horizons",
            "2",
            "--sample-seconds",
            "1",
            "--end",
            "2021-2-01",
            "--store",
            str(store),
            "--looks",
            str(looks_path),
        ]
        with pytest.raises(SystemExit):
            main()
        assert len(looks_path.read_text().splitlines()) == looks_count_before

        # Valid YYYY-MM-DD bound succeeds and logs the bounded end date.
        sys.argv = [
            "research",
            "second-screen",
            "GC",
            "--features",
            "feat_b",
            "--horizons",
            "2",
            "--sample-seconds",
            "1",
            "--min-rows",
            "10",
            "--resamples",
            "20",
            "--end",
            "2021-10-04",
            "--store",
            str(store),
            "--looks",
            str(looks_path),
        ]
        main()
        bounded_rec = json.loads(looks_path.read_text().splitlines()[-1])
        assert bounded_rec["end"] == "2021-10-04"
    finally:
        sys.argv = orig_argv


def test_temporal_condition_rejects_degraded_source_second_across_study_fit_replay_and_summary(
    tmp_path,
):
    from backtest_runner import second_fit

    store = tmp_path / "seconds_temporal"
    looks_path = tmp_path / "looks.jsonl"
    n = 15
    # gate is finite & positive ONLY on degraded second 3 (raw[3, 5] = 1), and 0 everywhere else.
    # `was_true(gate > 0, 1)` MUST NOT match eligible second 4 because source second 3 is degraded.
    day_specs = []
    for day in ("2021-10-01", "2021-10-04"):
        raw = np.zeros((n, 6), dtype=np.int64)
        raw[:, :4] = (1_000 + np.arange(n, dtype=np.int64))[:, None]
        raw[:, 4] = 1
        raw[3, 5] = 1  # degraded coverage on second 3
        gate = np.zeros(n, dtype=np.float64)
        gate[3] = 5.0  # finite positive value on degraded second 3!
        gate[8] = 5.0  # valid positive value on eligible second 8 (matches rows 8 and 9)
        day_specs.append(
            dict(
                day=day,
                raw=raw,
                cols=dict(gate=gate, sig=np.arange(n, dtype=np.float64), vol_ticks=np.full(n, 2.0)),
            )
        )
    pin = _make_dataset(store, "GC", day_specs, ("gate", "sig", "vol_ticks"))
    spec = dict(
        product="GC",
        pins={"GC": pin},
        condition="was_true(gate > 0, 1)",
        inputs=["sig"],
        start="2021-10-01",
        end="2021-10-04",
        horizon_seconds=2,
        round_trip_ticks=0.0,
    )
    cfg = tmp_path / "temporal.json"
    cfg.write_text(json.dumps(spec))

    # 1. Study & Replay: only rows 8 and 9 match per day (NOT row 4!).
    study_path = second_study.run(store, cfg, tmp_path / "study", replay=False)
    study_rep = json.loads(study_path.read_text())
    assert study_rep["counts"]["matched"] == 4  # 2 per day (rows 8 and 9)
    day1_ends = np.load(study_path.parent / "2021-10-01.npz")["end_ns"]
    assert day1_ends.tolist() == [9 * SECOND, 10 * SECOND]

    replay_path = second_study.run(store, cfg, tmp_path / "replay", replay=True)
    trades = [
        json.loads(line) for line in (replay_path.parent / "trades.jsonl").read_text().splitlines()
    ]
    assert all(t["decision_ns"] != 5 * SECOND for t in trades)

    # 2. Fit (ridge & GBDT): both train and test see only rows 8 and 9 (2 per day).
    fit_ridge = json.loads(
        second_fit.run(
            store,
            cfg,
            tmp_path / "fit_r",
            test_start=date(2021, 10, 4),
            model_type="ridge",
            target="ticks",
        ).read_text()
    )
    fit_gbdt = json.loads(
        second_fit.run(
            store,
            cfg,
            tmp_path / "fit_g",
            test_start=date(2021, 10, 4),
            model_type="gbdt",
            target="ticks",
        ).read_text()
    )
    assert fit_ridge["train_examples"] == fit_gbdt["train_examples"] == 2
    assert fit_ridge["test_examples"] == fit_gbdt["test_examples"] == 2

    # 3. what_followed: matches only rows 8 and 9 per day (4 total, NOT row 4!).
    card = second_screen.what_followed(
        store,
        ["GC"],
        "was_true(gate > 0, 1)",
        horizons=(2,),
        sample_seconds=1,
        resamples=40,
        looks=looks_path,
    )
    assert card["matches"] == 4

    # 4. Explorer entry points (find, point inspection, window inspection, chart shading)
    # agree with research and also reject row 4 (t = 5) whose lookback crosses degraded row 3.
    from backtest_runner import second_data, second_find, second_inspect

    found = second_find.find_condition(
        store, "GC", "was_true(gate > 0, 1)", pins={"GC": pin}, start_day="2021-10-01"
    )
    assert found["matched_seconds"] == 4
    assert all(m["start"] != 5 for m in found["stretches"])

    pt = second_inspect.read_point(
        store,
        "GC",
        5,
        ["gate"],
        candle="display",
        pins={"GC": pin},
        where="was_true(gate > 0, 1)",
    )
    assert pt["where_defined"] is False and pt["where_match"] is None

    win_rep = second_inspect.inspect_window(
        store,
        "GC",
        0,
        15,
        ["gate"],
        candle="display",
        pins={"GC": pin},
        where="was_true(gate > 0, 1)",
    )
    assert win_rep["condition"]["matched_seconds"] == 2
    assert all(s["start"] != 5 for s in win_rep["condition"]["stretches"])

    ds = second_data.Dataset(store, "GC", {"GC": pin})
    shaded = ds.window(0, 15, 1, ["gate"], where="was_true(gate > 0, 1)")["blocks"][0]
    # Index 4 corresponds to t=5 (row 4): must NOT be shaded (match is None because undefined).
    assert shaded["t"][4] == 5 and shaded["match"][4] is None
    assert shaded["match"][8] == 1.0 and shaded["match"][9] == 1.0
