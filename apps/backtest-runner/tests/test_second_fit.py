import json
import sys
from pathlib import Path

import numpy as np
import pytest
from backtest_runner.bar_cli import main
from backtest_runner.feature_archive import fingerprint
from backtest_runner.second_archive import FORMAT
from backtest_runner.session_pilot import digest
from strategy_core import second_model
from strategy_core.market import SECOND


@pytest.fixture
def strategy(tmp_path):
    days = {}
    product = tmp_path / "GC"
    x = np.arange(12)
    for i, (day, status) in enumerate(
        (
            ("2021-11-23", "active"),
            ("2021-11-24", "pre_roll"),
            ("2021-11-26", "post_roll"),
            ("2021-11-29", "active"),
        )
    ):
        day_dir = product / day
        day_dir.mkdir(parents=True)
        raw = np.zeros((len(x), 6), np.int64)
        # A relationship on the earlier date reverses on the later date.
        moves = x.cumsum() * (1 if i == 0 else -1)
        raw[:, :4] = (1_000 + moves)[:, None]
        raw[:, 4] = 1
        file = day_dir / "rows.npz"
        np.savez(file, raw=raw, momentum=x, gate=x, constant=np.ones(len(x)))
        start = i * 86_400 * SECOND
        days[day] = dict(
            id=day,
            rows_sha=digest(file),
            segments=[[start, start + 6 * SECOND], [start + 8 * SECOND, start + 14 * SECOND]],
            first=i * len(x) + 1,
            symbol="GCZ1" if i < 2 else "GCG2",
            delivery="2021-12" if i < 2 else "2022-02",
            status=status,
            first_other_opens={},
            tick=1,
        )
    seal = dict(
        format=FORMAT,
        product="GC",
        edition="fixture",
        days=days,
        features={k: {} for k in ("momentum", "gate", "constant")},
    )
    pin = fingerprint(seal)
    (product / (pin + ".json")).write_text(json.dumps(seal))
    spec = dict(
        start="2021-11-23",
        end="2021-11-29",
        product="GC",
        pins={"GC": pin},
        inputs=["constant", "momentum"],
        condition="gate >= 0",
        horizon_seconds=2,
    )
    config = tmp_path / "strategy.json"
    config.write_text(json.dumps(spec))
    return config


def invoke(monkeypatch, capsys, mode, config, output, *args):
    monkeypatch.setattr(
        sys,
        "argv",
        ["research", mode, str(config), str(output), "--store", str(config.parent), *args],
    )
    main()
    return Path(capsys.readouterr().out.strip())


def test_fitter_uses_exported_examples_and_settles_all_training_labels_before_test(
    tmp_path, strategy, monkeypatch, capsys
):
    study = invoke(monkeypatch, capsys, "second-study", strategy, tmp_path / "study")
    args = ("second-fit", strategy, tmp_path / "fit", "--test-start", "2021-11-26")
    path = invoke(monkeypatch, capsys, *args)
    training_labels = np.load(study.parent / "2021-11-23.labels.npy")
    test_labels = np.load(study.parent / "2021-11-29.labels.npy")
    for day in ("2021-11-24", "2021-11-26"):
        assert len(np.load(study.parent / (day + ".labels.npy"))) == 0
    report = json.loads(path.read_text())
    assert report["train_examples"] == len(training_labels) == 10
    assert report["test_examples"] == len(test_labels) == 10
    assert report["fit_through"] == "2021-11-24"
    assert report["strategy"]["inputs"] == ["constant", "momentum"]
    assert sorted(report["required_inputs"]) == ["constant", "gate", "momentum"]
    model = report["model"]
    assert model["intercept_ticks"] == training_labels.mean()
    assert model["coefficients"][0] == 0 and model["coefficients"][1] > 0
    with np.load(study.parent / "2021-11-29.npz") as rows:
        scores = second_model.predict(model, np.column_stack((rows["constant"], rows["momentum"])))
    assert report["test"]["mae_ticks"] == pytest.approx(np.abs(scores - test_labels).mean())
    assert invoke(monkeypatch, capsys, *args) == path
    path.write_text("{}")
    with pytest.raises(SystemExit):
        invoke(monkeypatch, capsys, *args)
    assert "Conflicting frozen fit" in capsys.readouterr().err


def test_replay_expires_pending_entry_at_a_segment_break(tmp_path, strategy, monkeypatch, capsys):
    spec = json.loads(strategy.read_text())
    spec.update(condition="gate = 5")
    strategy.write_text(json.dumps(spec))
    replay = invoke(monkeypatch, capsys, "second-replay", strategy, tmp_path / "replay")
    report = json.loads(replay.read_text())
    assert report["counts"]["matched"] == 2
    assert report["trades"] == 0 and report["outstanding"] is None


def _build_nonlinear_dataset(tmp_path, *, num_days=6, rows_per_day=80):
    from datetime import date, timedelta

    product = tmp_path / "GC"
    days = {}
    base_day = date(2021, 11, 1)
    rng = np.random.default_rng(7)
    ordinal = 1
    day_list = []
    cur = base_day
    while len(day_list) < num_days:
        if cur.weekday() < 5:
            day_list.append(cur.isoformat())
        cur += timedelta(days=1)

    for idx, day in enumerate(day_list):
        day_dir = product / day
        day_dir.mkdir(parents=True)
        # Non-linear feature x in [-2, 2]: high |x| leads to upward jump over next 3 seconds.
        x = rng.uniform(-2.0, 2.0, size=rows_per_day)
        raw = np.zeros((rows_per_day, 6), dtype=np.int64)
        # Build bars so row i -> row i+3 move is strongly linked to x[i]^2 - 1.3.
        close = np.full(rows_per_day, 10_000, dtype=np.int64)
        for i in range(rows_per_day - 3):
            if abs(x[i]) > 1.2:
                close[i + 3] = close[i] + 5
            else:
                close[i + 3] = close[i] - 3
        raw[:, 0] = close
        raw[:, 1] = close + np.where(np.abs(x) > 1.2, 6, 1)
        raw[:, 2] = close - np.where(np.abs(x) > 1.2, 1, 5)
        raw[:, 3] = close
        raw[:, 4] = 1
        vol_ticks = np.full(rows_per_day, 2.0 * np.sqrt(60.0 / 3.0), dtype=np.float64)
        file = day_dir / "rows.npz"
        np.savez(file, raw=raw, signal_x=x, gate=np.ones(rows_per_day), vol_ticks=vol_ticks)
        start_ns = idx * 86_400 * SECOND
        days[day] = dict(
            id=day,
            rows_sha=digest(file),
            segments=[[start_ns, start_ns + rows_per_day * SECOND]],
            first=ordinal,
            symbol="GCZ1",
            delivery="2021-12",
            status="active",
            first_other_opens={},
            tick=1,
        )
        ordinal += rows_per_day

    seal = dict(
        format=FORMAT,
        product="GC",
        edition="fixture",
        days=days,
        features={k: {} for k in ("signal_x", "gate", "vol_ticks")},
    )
    pin = fingerprint(seal)
    (product / (pin + ".json")).write_text(json.dumps(seal))
    spec = dict(
        start=day_list[0],
        end=day_list[-1],
        product="GC",
        pins={"GC": pin},
        inputs=["signal_x"],
        condition="gate >= 0",
        horizon_seconds=3,
        round_trip_ticks=0.5,
        stop_vol=1.0,
        target_vol=2.0,
    )
    config = tmp_path / "nl_strategy.json"
    config.write_text(json.dumps(spec))
    return config, day_list


def test_second_fit_gbdt_lags_bracket_and_walk_forward(tmp_path):
    from datetime import date

    from backtest_runner import second_fit

    config, day_list = _build_nonlinear_dataset(tmp_path)

    # 1. GBDT regressor with lagged features on single split
    path_reg = second_fit.run(
        tmp_path,
        config,
        tmp_path / "fit_reg",
        test_start=date.fromisoformat(day_list[4]),
        model_type="gbdt",
        target="ticks",
        lags=(0, 2, 5),
    )
    reg = json.loads(path_reg.read_text())
    assert reg["model_type"] == "gbdt"
    assert reg["lags"] == [0, 2, 5]
    assert reg["features"] == ["signal_x", "signal_x@lag2s", "signal_x@lag5s"]
    assert reg["test_examples"] > 0 and reg["train_examples"] > 0
    assert "spearman" in reg["test"]
    assert reg["test"]["rmse_ticks"] < reg["baseline"]["rmse_ticks"]

    # 2. GBDT classifier on volatility-scaled bracket target with expected net ticks
    path_brk = second_fit.run(
        tmp_path,
        config,
        tmp_path / "fit_brk",
        test_start=date.fromisoformat(day_list[4]),
        model_type="gbdt",
        target="bracket",
        lags=(0, 2),
    )
    brk = json.loads(path_brk.read_text())
    assert brk["target_kind"] == "bracket"
    assert brk["bracket_spec"] == {"stop_vol": 1.0, "target_vol": 2.0}
    assert "brier" in brk["test"] and "log_loss" in brk["test"]
    assert "brier" in brk["baseline"] and "log_loss" in brk["baseline"]
    assert len(brk["test"]["calibration_bins"]) == 10
    assert brk["bracket"]["cost_ticks"] == 0.5
    assert "expected_net_ticks_mean" in brk["bracket"]
    assert "realized_net_ticks_mean" in brk["bracket"]
    # Idempotency check
    assert (
        second_fit.run(
            tmp_path,
            config,
            tmp_path / "fit_brk",
            test_start=date.fromisoformat(day_list[4]),
            model_type="gbdt",
            target="bracket",
            lags=(0, 2),
        )
        == path_brk
    )

    # 3. Expanding-window walk-forward across clearing dates (whole-date purged)
    path_wf = second_fit.run(
        tmp_path,
        config,
        tmp_path / "fit_wf",
        test_start=date.fromisoformat(day_list[2]),
        model_type="gbdt",
        target="bracket",
        lags=(0, 2),
        walk_forward_days=2,
    )
    wf = json.loads(path_wf.read_text())
    assert wf["mode"] == "walk_forward"
    assert wf["walk_forward_days"] == 2
    assert wf["folds_evaluated"] == 2
    assert len(wf["folds"]) == 2
    # Expanding window: fold 1 trains strictly on days < day_list[2], fold 2 on days < day_list[4].
    assert wf["folds"][0]["fit_through"] == day_list[1]
    assert wf["folds"][0]["test_start"] == day_list[2]
    assert wf["folds"][1]["fit_through"] == day_list[3]
    assert wf["folds"][1]["test_start"] == day_list[4]
    assert wf["folds"][1]["train_examples"] > wf["folds"][0]["train_examples"]
    assert wf["test_examples"] == sum(f["test_examples"] for f in wf["folds"])
    assert "brier" in wf["test"] and "expected_net_ticks_mean" in wf["bracket"]


def test_second_fit_cli_supports_gbdt_lags_bracket_and_walk_forward(tmp_path, monkeypatch, capsys):
    config, day_list = _build_nonlinear_dataset(tmp_path)
    out = invoke(
        monkeypatch,
        capsys,
        "second-fit",
        config,
        tmp_path / "cli_fit",
        "--model",
        "gbdt",
        "--target",
        "bracket",
        "--lags",
        "0,2",
        "--walk-forward-days",
        "2",
        "--stop-vol",
        "1.0",
        "--target-vol",
        "2.5",
    )
    report = json.loads(out.read_text())
    assert report["model_type"] == "gbdt"
    assert report["target_kind"] == "bracket"
    assert report["lags"] == [0, 2]
    assert report["walk_forward_days"] == 2
    assert report["bracket_spec"] == {"stop_vol": 1.0, "target_vol": 2.5}
    assert report["test_start"] == day_list[2]
    assert report["folds_evaluated"] == 2
    assert report["seed"] == 2026

    # Explicit --seed is accepted and recorded; negative --seed is rejected cleanly.
    seeded_out = invoke(
        monkeypatch,
        capsys,
        "second-fit",
        config,
        tmp_path / "cli_fit_seed",
        "--model",
        "gbdt",
        "--target",
        "ticks",
        "--test-start",
        day_list[2],
        "--seed",
        "42",
    )
    assert json.loads(seeded_out.read_text())["seed"] == 42
    with pytest.raises(SystemExit):
        invoke(
            monkeypatch,
            capsys,
            "second-fit",
            config,
            tmp_path / "cli_bad_seed",
            "--test-start",
            day_list[2],
            "--seed",
            "-1",
        )
    assert "non-negative" in capsys.readouterr().err
    # GBDT enforces scikit-learn's 2**32 - 1 upper bound before opening data; 2**32 - 1 succeeds.
    with pytest.raises(SystemExit):
        invoke(
            monkeypatch,
            capsys,
            "second-fit",
            config,
            tmp_path / "cli_seed_overflow",
            "--model",
            "gbdt",
            "--target",
            "ticks",
            "--test-start",
            day_list[2],
            "--seed",
            str(2**32),
        )
    assert "2**32" in capsys.readouterr().err
    max_seed_out = invoke(
        monkeypatch,
        capsys,
        "second-fit",
        config,
        tmp_path / "cli_seed_max",
        "--model",
        "gbdt",
        "--target",
        "ticks",
        "--test-start",
        day_list[2],
        "--seed",
        str(2**32 - 1),
    )
    assert json.loads(max_seed_out.read_text())["seed"] == 2**32 - 1

    # Omitting both --test-start and --walk-forward-days exits cleanly with an error.
    with pytest.raises(SystemExit):
        invoke(monkeypatch, capsys, "second-fit", config, tmp_path / "cli_fail")
    assert "test_start" in capsys.readouterr().err

    # Passing --stop-vol / --target-vol on default --target ticks is rejected (not ignored).
    with pytest.raises(SystemExit):
        invoke(
            monkeypatch,
            capsys,
            "second-fit",
            config,
            tmp_path / "cli_bad_opt",
            "--test-start",
            day_list[2],
            "--stop-vol",
            "2.0",
        )
    assert "bracket" in capsys.readouterr().err

    # Explicit null stop_vol/target_vol in strategy JSON falls back cleanly to (1.0, 2.0) defaults.
    null_spec = json.loads(config.read_text())
    null_spec["stop_vol"] = None
    null_spec["target_vol"] = None
    null_cfg = tmp_path / "null_bracket.json"
    null_cfg.write_text(json.dumps(null_spec))
    null_out = invoke(
        monkeypatch,
        capsys,
        "second-fit",
        null_cfg,
        tmp_path / "cli_null_defaults",
        "--model",
        "ridge",
        "--target",
        "bracket",
        "--walk-forward-days",
        "2",
    )
    null_rep = json.loads(null_out.read_text())
    assert null_rep["bracket_spec"] == {"stop_vol": 1.0, "target_vol": 2.0}
    assert null_rep["mode"] == "walk_forward"
    assert null_rep["folds_evaluated"] == 2
    assert null_rep["test_examples"] == sum(f["test_examples"] for f in null_rep["folds"])

    # Streaming walk-forward ridge on ticks numerically matches single-split ridge on identical
    # fold days, and handles an initially skipped fold followed by an eligible fold cleanly.
    wf_ridge_out = invoke(
        monkeypatch,
        capsys,
        "second-fit",
        config,
        tmp_path / "cli_wf_ridge",
        "--model",
        "ridge",
        "--target",
        "ticks",
        "--lags",
        "0,2",
        "--walk-forward-days",
        "2",
    )
    wf_ridge = json.loads(wf_ridge_out.read_text())
    assert wf_ridge["model_type"] == "ridge"
    assert wf_ridge["folds_evaluated"] == 2
    assert wf_ridge["test_examples"] == sum(f["test_examples"] for f in wf_ridge["folds"])

    # Single-split ridge over day_list[:4] (train=day_list[:2], test=day_list[2:4]) matches fold 0.
    sub_spec = json.loads(config.read_text())
    sub_spec["end"] = day_list[3]
    sub_cfg = tmp_path / "sub_ridge.json"
    sub_cfg.write_text(json.dumps(sub_spec))
    single_out = invoke(
        monkeypatch,
        capsys,
        "second-fit",
        sub_cfg,
        tmp_path / "cli_single_ridge",
        "--model",
        "ridge",
        "--target",
        "ticks",
        "--lags",
        "0,2",
        "--test-start",
        day_list[2],
    )
    single_rep = json.loads(single_out.read_text())
    fold0 = wf_ridge["folds"][0]
    assert fold0["train_examples"] == single_rep["train_examples"]
    assert fold0["test_examples"] == single_rep["test_examples"]
    assert fold0["test"]["mae_ticks"] == pytest.approx(single_rep["test"]["mae_ticks"])
    assert fold0["test"]["rmse_ticks"] == pytest.approx(single_rep["test"]["rmse_ticks"])
    assert fold0["test"]["spearman"] == pytest.approx(single_rep["test"]["spearman"])

    # Initially skipped fold (condition never matches on day 0 -> 0 train examples in fold 0)
    # followed by an eligible fold (later days accumulate training examples).
    from datetime import date

    from backtest_runner import second_fit

    skip_spec = json.loads(config.read_text())
    skip_spec["condition"] = "signal_x > 10"  # impossible on day 0? Instead use a 2-day empty fold.
    # Build a small 4-day fixture where day 0 has 0 matches (fold 0 skipped) and days 1..3 match.
    skip_root = tmp_path / "skip_fold"
    s_prod = skip_root / "GC"
    s_days = {}
    s_list = day_list[:4]
    ord_s = 1
    for i_d, d_s in enumerate(s_list):
        d_dir = s_prod / d_s
        d_dir.mkdir(parents=True)
        raw_s = np.zeros((20, 6), dtype=np.int64)
        raw_s[:, :4] = (1_000 + np.arange(20, dtype=np.int64))[:, None]
        raw_s[:, 4] = 1
        gate_s = np.zeros(20) if i_d == 0 else np.ones(20)
        f_s = d_dir / "rows.npz"
        np.savez(f_s, raw=raw_s, signal_x=np.linspace(-1.0, 1.0, 20), gate=gate_s)
        st_ns = i_d * 86_400 * SECOND
        s_days[d_s] = dict(
            id=d_s,
            rows_sha=digest(f_s),
            segments=[[st_ns, st_ns + 20 * SECOND]],
            first=ord_s,
            symbol="GCZ1",
            delivery="2021-12",
            status="active",
            first_other_opens={},
            tick=1,
        )
        ord_s += 20
    s_seal = dict(
        format=FORMAT,
        product="GC",
        edition="fixture",
        days=s_days,
        features={"signal_x": {}, "gate": {}},
    )
    s_pin = fingerprint(s_seal)
    (s_prod / (s_pin + ".json")).write_text(json.dumps(s_seal))
    s_cfg = skip_root / "skip.json"
    s_cfg.write_text(
        json.dumps(
            dict(
                start=s_list[0],
                end=s_list[-1],
                product="GC",
                pins={"GC": s_pin},
                inputs=["signal_x"],
                condition="gate = 1",
                horizon_seconds=2,
            )
        )
    )
    skip_rep = json.loads(
        second_fit.run(
            skip_root,
            s_cfg,
            skip_root / "out",
            test_start=date.fromisoformat(s_list[1]),
            model_type="ridge",
            target="ticks",
            walk_forward_days=1,
        ).read_text()
    )
    assert skip_rep["folds"][0]["skipped"] is True
    assert skip_rep["folds"][1]["skipped"] is False
    assert skip_rep["folds_evaluated"] == 2


def test_second_fit_bracket_payoff_uses_training_conditional_outcomes(tmp_path):
    from datetime import date, timedelta

    from backtest_runner import second_fit

    # Every row times out at +1 tick (stop=2, target=4, cost=0): target-hit probability is 0,
    # yet realized payoff is +1 tick. Training-estimated conditional payoff must assign +1
    # expected ticks and take every row (never -2 from pricing timeouts at nominal stop).
    product = tmp_path / "GC"
    days = {}
    day_list = []
    cur = date(2021, 11, 1)
    while len(day_list) < 4:
        if cur.weekday() < 5:
            day_list.append(cur.isoformat())
        cur += timedelta(days=1)

    ordinal = 1
    n = 30
    for idx, day in enumerate(day_list):
        day_dir = product / day
        day_dir.mkdir(parents=True)
        # Slowly drifting prices: every 2-second close-to-close move is +1 tick, never hitting
        # stop (-2) or target (+4).
        close = 1_000 + (np.arange(n, dtype=np.int64) // 2)
        raw = np.zeros((n, 6), dtype=np.int64)
        raw[:, :4] = close[:, None]
        raw[:, 4] = 1
        vol_ticks = np.full(n, 2.0 * np.sqrt(60.0 / 2.0), dtype=np.float64)
        file = day_dir / "rows.npz"
        np.savez(
            file,
            raw=raw,
            signal_x=np.linspace(-1.0, 1.0, n),
            gate=np.ones(n),
            vol_ticks=vol_ticks,
        )
        start_ns = idx * 86_400 * SECOND
        days[day] = dict(
            id=day,
            rows_sha=digest(file),
            segments=[[start_ns, start_ns + n * SECOND]],
            first=ordinal,
            symbol="GCZ1",
            delivery="2021-12",
            status="active",
            first_other_opens={},
            tick=1,
        )
        ordinal += n

    seal = dict(
        format=FORMAT,
        product="GC",
        edition="fixture",
        days=days,
        features={k: {} for k in ("signal_x", "gate", "vol_ticks")},
    )
    pin = fingerprint(seal)
    (product / (pin + ".json")).write_text(json.dumps(seal))
    spec = dict(
        start=day_list[0],
        end=day_list[-1],
        product="GC",
        pins={"GC": pin},
        inputs=["signal_x"],
        condition="gate >= 0",
        horizon_seconds=2,
        round_trip_ticks=0.0,
        stop_vol=1.0,
        target_vol=2.0,
    )
    cfg = tmp_path / "timeout_strategy.json"
    cfg.write_text(json.dumps(spec))

    out = second_fit.run(
        tmp_path,
        cfg,
        tmp_path / "fit_timeout",
        test_start=date.fromisoformat(day_list[2]),
        model_type="gbdt",
        target="bracket",
    )
    report = json.loads(out.read_text())
    assert report["target"] == "close-based volatility-scaled bracket excursion (no fills)"
    assert report["bracket_target_definition"]["entry"] == "decision_close"
    assert report["bracket_target_definition"]["fills"] is False
    assert report["bracket"]["payoff_estimate_source"] == "training_conditional_outcomes"
    assert report["bracket"]["exit_reasons"]["time"] == report["test_examples"]
    assert report["bracket"]["expected_net_ticks_mean"] == pytest.approx(1.0)
    assert report["bracket"]["realized_net_ticks_mean"] == pytest.approx(1.0)
    assert report["bracket"]["positive_ev_count"] == report["test_examples"]


def test_second_fit_lag_readiness_matches_between_ridge_and_gbdt(tmp_path):
    from datetime import date, timedelta

    from backtest_runner import second_fit

    # Use --lags 2 (without lag 0): rows 0 and 1 lack the 2s lag and must be dropped for BOTH
    # ridge and GBDT, whereas a row whose CURRENT signal_x is NaN but whose lag (t - 2) is
    # finite MUST be included for BOTH ridge and GBDT.
    product = tmp_path / "GC"
    days = {}
    day_list = []
    cur = date(2021, 11, 1)
    while len(day_list) < 4:
        if cur.weekday() < 5:
            day_list.append(cur.isoformat())
        cur += timedelta(days=1)

    ordinal = 1
    n = 20
    for idx, day in enumerate(day_list):
        day_dir = product / day
        day_dir.mkdir(parents=True)
        signal_x = np.arange(n, dtype=np.float64)
        # Missing at current row 5 (so row 5 has valid lag at 3 -> INCLUDED, while row 7 reads
        # lag 5 -> EXCLUDED).
        signal_x[5] = np.nan
        raw = np.zeros((n, 6), dtype=np.int64)
        close = 1_000 + np.arange(n, dtype=np.int64)
        raw[:, :4] = close[:, None]
        raw[:, 4] = 1
        # Degraded coverage at row 10 with a FINITE signal_x[10]: row 10 itself is ineligible
        # (also invalidating horizons crossing 10: rows 8, 9, 10), AND row 12's lag reads
        # ineligible source row 10 -> row 12 MUST be excluded for both ridge and GBDT!
        raw[10, 5] = 1
        file = day_dir / "rows.npz"
        np.savez(file, raw=raw, signal_x=signal_x, gate=np.ones(n))
        start_ns = idx * 86_400 * SECOND
        days[day] = dict(
            id=day,
            rows_sha=digest(file),
            segments=[[start_ns, start_ns + n * SECOND]],
            first=ordinal,
            symbol="GCZ1",
            delivery="2021-12",
            status="active",
            first_other_opens={},
            tick=1,
        )
        ordinal += n

    seal = dict(
        format=FORMAT,
        product="GC",
        edition="fixture",
        days=days,
        features={k: {} for k in ("signal_x", "gate")},
    )
    pin = fingerprint(seal)
    (product / (pin + ".json")).write_text(json.dumps(seal))
    spec = dict(
        start=day_list[0],
        end=day_list[-1],
        product="GC",
        pins={"GC": pin},
        inputs=["signal_x"],
        condition="gate >= 0",
        horizon_seconds=2,
    )
    cfg = tmp_path / "lag_strategy.json"
    cfg.write_text(json.dumps(spec))

    # Eligible rows per day: indices 0..17 have horizon end <= 19 (18 rows).
    # Drop:
    # - idx 0, 1 (idx < 2)
    # - idx 7 (lagged signal_x[5] is NaN)
    # - idx 8, 9, 10 (forward horizon [idx, idx+2] crosses unknown-coverage bar 10)
    # - idx 12 (lagged source second 10 is ineligible even though signal_x[10] is finite!)
    # Keep idx 5 (current signal_x[5] is NaN, but lag source 3 is eligible and finite!).
    # Total per day = 18 - 7 = 11 rows -> 2 train days = 22, 2 test days = 22.
    ridge_path = second_fit.run(
        tmp_path,
        cfg,
        tmp_path / "fit_ridge",
        test_start=date.fromisoformat(day_list[2]),
        model_type="ridge",
        target="ticks",
        lags=(2,),
    )
    gbdt_path = second_fit.run(
        tmp_path,
        cfg,
        tmp_path / "fit_gbdt",
        test_start=date.fromisoformat(day_list[2]),
        model_type="gbdt",
        target="ticks",
        lags=(2,),
    )
    ridge_rep = json.loads(ridge_path.read_text())
    gbdt_rep = json.loads(gbdt_path.read_text())
    assert ridge_rep["train_examples"] == gbdt_rep["train_examples"] == 22
    assert ridge_rep["test_examples"] == gbdt_rep["test_examples"] == 22
    assert ridge_rep["features"] == gbdt_rep["features"] == ["signal_x@lag2s"]


def test_second_fit_tick_target_aligns_study_ridge_and_gbdt_when_spec_has_brackets(tmp_path):
    from datetime import date, timedelta

    from backtest_runner import second_fit, second_study

    # Spec declares stop_vol/target_vol so Strategy.required includes vol_ticks.
    # Missing vol_ticks on specific rows must be excluded consistently across second-study,
    # legacy ridge, and GBDT even when fitting `--target ticks`.
    product = tmp_path / "GC"
    days = {}
    day_list = []
    cur = date(2021, 11, 1)
    while len(day_list) < 4:
        if cur.weekday() < 5:
            day_list.append(cur.isoformat())
        cur += timedelta(days=1)

    ordinal = 1
    n = 20
    for idx, day in enumerate(day_list):
        day_dir = product / day
        day_dir.mkdir(parents=True)
        vol_ticks = np.full(n, 2.0, dtype=np.float64)
        vol_ticks[[4, 9]] = np.nan  # Two rows missing current vol_ticks
        raw = np.zeros((n, 6), dtype=np.int64)
        close = 1_000 + np.arange(n, dtype=np.int64)
        raw[:, :4] = close[:, None]
        raw[:, 4] = 1
        file = day_dir / "rows.npz"
        np.savez(
            file,
            raw=raw,
            signal_x=np.linspace(-1.0, 1.0, n),
            gate=np.ones(n),
            vol_ticks=vol_ticks,
        )
        start_ns = idx * 86_400 * SECOND
        days[day] = dict(
            id=day,
            rows_sha=digest(file),
            segments=[[start_ns, start_ns + n * SECOND]],
            first=ordinal,
            symbol="GCZ1",
            delivery="2021-12",
            status="active",
            first_other_opens={},
            tick=1,
        )
        ordinal += n

    seal = dict(
        format=FORMAT,
        product="GC",
        edition="fixture",
        days=days,
        features={k: {} for k in ("signal_x", "gate", "vol_ticks")},
    )
    pin = fingerprint(seal)
    (product / (pin + ".json")).write_text(json.dumps(seal))
    spec = dict(
        start=day_list[0],
        end=day_list[-1],
        product="GC",
        pins={"GC": pin},
        inputs=["signal_x"],
        condition="gate >= 0",
        horizon_seconds=2,
        stop_vol=1.0,
        target_vol=2.0,
    )
    cfg = tmp_path / "bracket_tick_strategy.json"
    cfg.write_text(json.dumps(spec))

    study_path = second_study.run(tmp_path, cfg, tmp_path / "study", replay=False)
    study_train = sum(len(np.load(study_path.parent / f"{d}.npz")["end_ns"]) for d in day_list[:2])
    study_test = sum(len(np.load(study_path.parent / f"{d}.npz")["end_ns"]) for d in day_list[2:])
    # 18 labelable rows per day minus 2 missing vol_ticks = 16 per day -> 32 train, 32 test.
    assert study_train == 32 and study_test == 32

    ridge_path = second_fit.run(
        tmp_path,
        cfg,
        tmp_path / "fit_ridge",
        test_start=date.fromisoformat(day_list[2]),
        model_type="ridge",
        target="ticks",
    )
    gbdt_path = second_fit.run(
        tmp_path,
        cfg,
        tmp_path / "fit_gbdt",
        test_start=date.fromisoformat(day_list[2]),
        model_type="gbdt",
        target="ticks",
    )
    ridge_rep = json.loads(ridge_path.read_text())
    gbdt_rep = json.loads(gbdt_path.read_text())
    assert ridge_rep["train_examples"] == gbdt_rep["train_examples"] == study_train
    assert ridge_rep["test_examples"] == gbdt_rep["test_examples"] == study_test
