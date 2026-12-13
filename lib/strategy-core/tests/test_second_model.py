import json

import numpy as np
import pytest
from strategy_core import second_model


def test_build_lagged_matrix_is_strictly_causal_and_canonical():
    n = 10
    values = {
        "rsi_15": np.arange(100, 110, dtype=np.float64),
        "mom_60": np.arange(10, 20, dtype=np.float64),
    }
    indices = np.array([0, 2, 5, 9])
    matrix, names = second_model.build_lagged_matrix(
        values, ["rsi_15", "mom_60"], (0, 2, 5), indices
    )
    assert names == [
        "rsi_15",
        "rsi_15@lag2s",
        "rsi_15@lag5s",
        "mom_60",
        "mom_60@lag2s",
        "mom_60@lag5s",
    ]
    assert matrix.shape == (4, 6)
    # Row 0 (idx=0): lag 0 is valid, lags 2 and 5 must be NaN (never wrap around!)
    assert matrix[0, 0] == 100.0
    assert np.isnan(matrix[0, 1]) and np.isnan(matrix[0, 2])
    # Row 1 (idx=2): lag 2 reads idx=0, lag 5 is NaN
    assert matrix[1, 0] == 102.0 and matrix[1, 1] == 100.0 and np.isnan(matrix[1, 2])
    # Row 2 (idx=5): lag 5 reads idx=0
    assert matrix[2, 2] == 100.0 and matrix[2, 5] == 10.0
    # Row 3 (idx=9): lag 2 reads idx=7, lag 5 reads idx=4
    assert matrix[3, 1] == 107.0 and matrix[3, 5] == 14.0

    # Boolean mask yields identical output.
    mask = np.zeros(n, dtype=bool)
    mask[indices] = True
    m2, n2 = second_model.build_lagged_matrix(values, ["rsi_15", "mom_60"], (0, 2, 5), mask)
    assert n2 == names
    np.testing.assert_equal(m2, matrix)

    with pytest.raises(ValueError):
        second_model.build_lagged_matrix(values, ["rsi_15"], (-1,), indices)
    with pytest.raises(ValueError):
        second_model.build_lagged_matrix(values, ["rsi_15"], (0, 0), indices)
    with pytest.raises(ValueError):
        second_model.build_lagged_matrix(values, ["rsi_15"], (True,), indices)
    with pytest.raises(IndexError):
        second_model.build_lagged_matrix(values, ["rsi_15"], (0,), np.array([10]))


def test_forward_bracket_outcomes_ambiguity_empty_bars_and_scaling():
    n = 20
    raw = np.zeros((n, 6), dtype=np.int64)
    # Default flat bars at 1000 with volume 1
    raw[:, :4] = 1000
    raw[:, 4] = 1
    eligible = np.ones(n, dtype=bool)
    # Use horizon=4, vol_ticks such that vol_ticks * sqrt(4/60) = 2.0 -> stop=2, target=4
    vol = np.full(n, 2.0 * np.sqrt(60.0 / 4.0), dtype=np.float64)

    # Row 0: target hit at bar 2 (high=1005 >= 1004, low=999 > 998)
    raw[2, 1] = 1005
    raw[2, 2] = 999

    # Row 3: simultaneous stop+target touch at bar 4 -> ambiguous=True, conservative stop!
    raw[3, :4] = 1000
    raw[4, 0] = 1000
    raw[4, 1] = 1006  # >= 1004 target
    raw[4, 2] = 997  # <= 998 stop
    raw[4, 3] = 1005

    # Row 5: empty bar at 6 (volume=0, OHLC=0) must NOT falsely trigger stop; time exit at bar 9
    raw[5, :4] = 1000
    raw[6, :5] = 0
    raw[9, :4] = 1001

    # Row 6: volume=0 at entry -> ineligible (NaN)
    # Row 10: gap open below stop at bar 11 -> conservative fill at open (995)
    raw[10, :4] = 1000
    raw[11, 0] = 995
    raw[11, 1] = 999
    raw[11, 2] = 995
    raw[11, 3] = 996

    # Coverage gap at bar 16 invalidates rows whose horizon crosses 16 (e.g. row 12..16).
    eligible[16] = False

    hit, pnl, reason, ambig = second_model.forward_bracket(
        raw, eligible, vol, horizon=4, stop_vol=1.0, target_vol=2.0, side=1, tick=1
    )
    # Row 0: target hit (+4 ticks)
    assert hit[0] == 1.0
    assert pnl[0] == pytest.approx(4.0)
    assert reason[0] == second_model.EXIT_TARGET
    assert not ambig[0]

    # Row 3: ambiguous same-second touch -> resolved conservatively as stop (-2 ticks)
    assert hit[3] == 0.0
    assert pnl[3] == pytest.approx(-2.0)
    assert reason[3] == second_model.EXIT_STOP
    assert ambig[3]

    # Row 5: empty bar skipped, times out at bar 9 (+1 tick)
    assert hit[5] == 0.0
    assert pnl[5] == pytest.approx(1.0)
    assert reason[5] == second_model.EXIT_TIME
    assert not ambig[5]

    # Row 6: no entry print -> NaN
    assert np.isnan(hit[6]) and np.isnan(pnl[6]) and reason[6] == second_model.EXIT_NONE

    # Row 10: gapped open below stop -> filled at open (-5 ticks)
    assert hit[10] == 0.0
    assert pnl[10] == pytest.approx(-5.0)
    assert reason[10] == second_model.EXIT_STOP
    assert not ambig[10]

    # Row 12 crosses coverage gap at bar 16 -> NaN
    assert np.isnan(hit[12]) and reason[12] == second_model.EXIT_NONE

    # Price-scaling invariance: scaling raw prices and tick by 5x gives identical outputs.
    scaled_raw = raw.copy()
    scaled_raw[:, :4] *= 5
    h2, p2, r2, a2 = second_model.forward_bracket(
        scaled_raw, eligible, vol, horizon=4, stop_vol=1.0, target_vol=2.0, side=1, tick=5
    )
    np.testing.assert_equal(h2, hit)
    np.testing.assert_allclose(p2, pnl, equal_nan=True)
    np.testing.assert_equal(r2, reason)
    np.testing.assert_equal(a2, ambig)


def test_forward_bracket_short_side_and_one_tick_floor():
    n = 8
    raw = np.zeros((n, 6), dtype=np.int64)
    raw[:, :4] = 500
    raw[:, 4] = 1
    eligible = np.ones(n, dtype=bool)
    # Tiny volatility -> floored at 1 tick, so stop=1 tick (501), target=2 ticks (498)
    vol = np.full(n, 0.01, dtype=np.float64)
    raw[1, 2] = 498  # short target reached at 498
    hit, pnl, reason, ambig = second_model.forward_bracket(
        raw, eligible, vol, horizon=3, stop_vol=1.0, target_vol=2.0, side=-1, tick=1
    )
    assert hit[0] == 1.0
    assert pnl[0] == pytest.approx(2.0)
    assert reason[0] == second_model.EXIT_TARGET
    assert not ambig[0]


def test_forward_bracket_open_first_and_tick_grid_quantization():
    # Mirrored long and short: open already crosses target, then bar trades past stop.
    # Must resolve at bar open as target with ambiguous=False (never reversed to stop).
    n = 6
    eligible = np.ones(n, dtype=bool)
    # horizon=3, horizon_vol = 2.0 -> stop=2, target=4 (exact whole ticks)
    vol = np.full(n, 2.0 * np.sqrt(60.0 / 3.0), dtype=np.float64)

    raw_long = np.zeros((n, 6), dtype=np.int64)
    raw_long[:, :4] = 100
    raw_long[:, 4] = 1
    # Entry close=100, stop=98, target=104. Bar 1 opens at 105 (past target) and trades down to 97.
    raw_long[1, 0] = 105
    raw_long[1, 1] = 105
    raw_long[1, 2] = 97
    raw_long[1, 3] = 98
    hit_l, pnl_l, rsn_l, amb_l = second_model.forward_bracket(
        raw_long, eligible, vol, horizon=3, stop_vol=1.0, target_vol=2.0, side=1, tick=1
    )
    assert hit_l[0] == 1.0
    assert pnl_l[0] == pytest.approx(5.0)
    assert rsn_l[0] == second_model.EXIT_TARGET
    assert not amb_l[0]

    raw_short = np.zeros((n, 6), dtype=np.int64)
    raw_short[:, :4] = 100
    raw_short[:, 4] = 1
    # Entry close=100, stop=102, target=96. Bar 1 opens at 95 (past target) and trades up to 103.
    raw_short[1, 0] = 95
    raw_short[1, 1] = 103
    raw_short[1, 2] = 95
    raw_short[1, 3] = 102
    hit_s, pnl_s, rsn_s, amb_s = second_model.forward_bracket(
        raw_short, eligible, vol, horizon=3, stop_vol=1.0, target_vol=2.0, side=-1, tick=1
    )
    assert hit_s[0] == 1.0
    assert pnl_s[0] == pytest.approx(5.0)
    assert rsn_s[0] == second_model.EXIT_TARGET
    assert not amb_s[0]

    # Fractional distances quantize to nearest whole tick (min 1 tick):
    # scale=1.4 -> stop_vol=1.0 => round(1.4)=1 tick; target_vol=1.15 => round(1.61)=2 ticks.
    vol_frac = np.full(n, 1.4 * np.sqrt(60.0 / 3.0), dtype=np.float64)
    assert second_model.bracket_distances_ticks(vol_frac[0], 3, 1.0, 1.15) == (1, 2)
    raw_frac = np.zeros((n, 6), dtype=np.int64)
    raw_frac[:, :4] = 100
    raw_frac[:, 4] = 1
    raw_frac[1, 1] = 102  # reaches quantized 2-tick target at 102 (not fractional 101.61)
    hit_f, pnl_f, rsn_f, amb_f = second_model.forward_bracket(
        raw_frac, eligible, vol_frac, horizon=3, stop_vol=1.0, target_vol=1.15, side=1, tick=1
    )
    assert hit_f[0] == 1.0
    assert pnl_f[0] == pytest.approx(2.0)
    assert rsn_f[0] == second_model.EXIT_TARGET
    assert not amb_f[0]

    # Direct trigger-phase verification: open breach vs intrabar touch vs no trigger.
    assert second_model.evaluate_bracket_bar(1, 105, 105, 97, 98, 104) == (
        second_model.EXIT_TARGET,
        105.0,
        False,
        "open",
    )
    assert second_model.evaluate_bracket_bar(1, 100, 105, 97, 98, 104) == (
        second_model.EXIT_STOP,
        98.0,
        True,
        "intrabar",
    )
    assert second_model.evaluate_bracket_bar(1, 100, 103, 99, 98, 104) == (
        second_model.EXIT_NONE,
        0.0,
        False,
        None,
    )

    # Pure-NumPy average ranks / Spearman handles ties accurately without SciPy.
    rm_ties = second_model.regression_metrics(
        np.array([1.0, 2.0, 2.0, 4.0]),
        np.array([10.0, 20.0, 20.0, 40.0]),
        2.0,
    )
    assert rm_ties["spearman"] == pytest.approx(1.0)

    # Sparse `candidates` mask preserves exact outputs on selected rows and skips others.
    cand = np.zeros(n, dtype=bool)
    cand[0] = True
    hc, pc, rc, ac = second_model.forward_bracket(
        raw_long,
        eligible,
        vol,
        horizon=3,
        stop_vol=1.0,
        target_vol=2.0,
        side=1,
        tick=1,
        candidates=cand,
    )
    assert hc[0] == hit_l[0] and pc[0] == pytest.approx(pnl_l[0]) and rc[0] == rsn_l[0]
    assert ac[0] == amb_l[0] and not ac[1:].any()
    assert np.isnan(hc[1:]).all() and (rc[1:] == second_model.EXIT_NONE).all()

    # Side arrays must be validated BEFORE casting to int8 (no 255 -> -1 wrap or 0.5 -> 0 drop).
    for bad_side in (
        np.full(n, 255, dtype=np.int64),
        np.full(n, 0.5, dtype=np.float64),
        np.full(n, True, dtype=np.bool_),
    ):
        with pytest.raises(ValueError, match="side"):
            second_model.forward_bracket(
                raw_long,
                eligible,
                vol,
                horizon=3,
                stop_vol=1.0,
                target_vol=2.0,
                side=bad_side,
                tick=1,
            )


def test_gbdt_regressor_and_classifier_learn_nonlinear_patterns_with_nans():
    rng = np.random.default_rng(42)
    n_train, n_test = 400, 200
    x_train = rng.uniform(-2.0, 2.0, size=(n_train, 3))
    x_test = rng.uniform(-2.0, 2.0, size=(n_test, 3))
    # Inject NaNs in col 1 (like lagged features at day start) and make col 2 all-NaN.
    x_train[:20, 1] = np.nan
    x_test[:10, 1] = np.nan
    x_train[:, 2] = np.nan
    x_test[:, 2] = np.nan

    # Non-linear quadratic target: linear ridge cannot capture x0^2!
    y_train = (x_train[:, 0] ** 2 - 1.3) + rng.normal(0, 0.1, n_train)
    y_test = (x_test[:, 0] ** 2 - 1.3) + rng.normal(0, 0.1, n_test)

    reg = second_model.fit_gbdt_regressor(x_train, y_train, seed=2026)
    pred = second_model.predict_gbdt_regressor(reg, x_test)
    rm = second_model.regression_metrics(y_test, pred, float(y_train.mean()))
    assert rm["rmse"] < 0.4 * rm["baseline_rmse"]
    assert rm["spearman"] > 0.9
    json.dumps(rm, allow_nan=False)

    # Non-linear binary classification target.
    c_train = (x_train[:, 0] ** 2 > 1.5).astype(np.float64)
    c_test = (x_test[:, 0] ** 2 > 1.5).astype(np.float64)
    clf = second_model.fit_gbdt_classifier(x_train, c_train, seed=2026)
    proba = second_model.predict_gbdt_proba(clf, x_test)
    assert np.all((proba >= 0.0) & (proba <= 1.0))
    cm = second_model.classification_metrics(c_test, proba, float(c_train.mean()))
    assert cm["brier"] < 0.3 * cm["baseline_brier"]
    assert cm["log_loss"] < 0.4 * cm["baseline_log_loss"]
    assert sum(b["count"] for b in cm["calibration_bins"]) == n_test
    json.dumps(cm, allow_nan=False)

    # Single-class fallback should not crash, and out-of-range seeds are rejected before fallback.
    const_clf = second_model.fit_gbdt_classifier(x_train, np.zeros(n_train), seed=2026)
    np.testing.assert_equal(second_model.predict_gbdt_proba(const_clf, x_test), 0.0)
    with pytest.raises(ValueError, match="2\\*\\*32"):
        second_model.fit_gbdt_classifier(x_train, np.zeros(n_train), seed=2**32)
