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
    }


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
    assert trades[0]["gross_ticks"] == pytest.approx(3.0)
    assert report["exit_reasons"]["roll_recovery"] == 1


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
