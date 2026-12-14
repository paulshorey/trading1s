"""Unit tests for strictly causal fast price and raw derivative pivot detection."""

from __future__ import annotations

import numpy as np
import pytest
from strategy_core import fast_pivots, kernels, swings
from strategy_core.market import PX, SECOND
from strategy_core.native_pivots import RSI_FLOOR, RSI_PRECISION, ClosePivots
from strategy_core.native_windows import VALID
from strategy_core.second_features import PERIOD, candles


def _make_wave_bars(n: int, tick: int, base: float = 1800.0, *, wick_ticks: int = 2):
    """Build deterministic 1s OHLCV bars with steady ATR warmup followed by clean swings."""
    ends_ns = (1_700_000_000 + np.arange(1, n + 1, dtype=np.int64)) * SECOND
    t = np.arange(n, dtype=np.float64)
    # 1-minute periodic oscillation during warmup + larger multi-minute waves afterward.
    wave = (
        1.2 * np.sin(2.0 * np.pi * t / 180.0) + 4.5 * np.sin(2.0 * np.pi * t / 900.0) + 0.0005 * t
    )
    close_ticks = np.rint((base + wave) * (PX / tick)).astype(np.int64)
    raw = np.zeros((n, 6), dtype=np.int64)
    raw[:, 0] = np.r_[close_ticks[0], close_ticks[:-1]] * tick
    raw[:, 3] = close_ticks * tick
    top = np.maximum(raw[:, 0], raw[:, 3])
    bot = np.minimum(raw[:, 0], raw[:, 3])
    raw[:, 1] = top + wick_ticks * tick
    raw[:, 2] = bot - wick_ticks * tick
    raw[:, 4] = 10
    raw[:, 5] = 0
    return ends_ns, raw


def test_validate_sensitivity_bounds():
    for val in fast_pivots.SENSITIVITIES:
        assert fast_pivots.validate_sensitivity(val) == val
        assert fast_pivots.validate_sensitivity(str(val)) == val
    assert fast_pivots.validate_sensitivity(1) == 1.0
    for bad in (0.0, -0.5, 0.1, 0.6, 1.5, 2.0, True, False, np.nan, np.inf, "fast"):
        with pytest.raises(ValueError, match="Pivot sensitivity"):
            fast_pivots.validate_sensitivity(bad)


@pytest.mark.parametrize("use_wicks", (True, False))
def test_price_pivots_strict_future_mutation_causality(use_wicks):
    tick = int(0.1 * PX)
    ends_ns, raw = _make_wave_bars(3600, tick)
    cut = 2500
    cut_ns = int(ends_ns[cut])

    mutated = raw.copy()
    # Violently crash then spike every bar strictly after `cut`.
    mutated[cut + 1 :, 0:4] = int(1200.0 * PX)
    mutated[cut + 50 :, 0:4] = int(2500.0 * PX)

    base = fast_pivots.detect_price_pivots_cached(
        ends_ns, raw, tick, frame=1, sensitivity=0.5, use_wicks=use_wicks
    )
    alt = fast_pivots.detect_price_pivots_cached(
        ends_ns, mutated, tick, frame=1, sensitivity=0.5, use_wicks=use_wicks
    )
    trunc = fast_pivots.detect_price_pivots(
        ends_ns[: cut + 1], raw[: cut + 1], tick, frame=1, sensitivity=0.5, use_wicks=use_wicks
    )

    assert base is not None and alt is not None
    base_up_to = tuple(p for p in base.result.pivots if p.confirmed_ns <= cut_ns)
    alt_up_to = tuple(p for p in alt.result.pivots if p.confirmed_ns <= cut_ns)
    assert len(base_up_to) >= 4
    assert base_up_to == alt_up_to == trunc.pivots

    np.testing.assert_array_equal(base.result.trend_val[: cut + 1], alt.result.trend_val[: cut + 1])
    np.testing.assert_array_equal(base.result.trend_val[: cut + 1], trunc.trend_val)

    prov_base, asof_base = base.provisional_at(cut_ns)
    prov_alt, asof_alt = alt.provisional_at(cut_ns)
    assert asof_base == cut_ns == asof_alt
    assert prov_base == prov_alt == trunc.provisional
    assert prov_base is not None
    assert 0.0 <= prov_base.progress <= 1.0
    assert prov_base.extreme_ns <= cut_ns


def test_series_pivots_strict_future_mutation_causality():
    n = 3600
    ends_ns = (1_700_000_000 + np.arange(1, n + 1, dtype=np.int64)) * SECOND
    t = np.arange(n, dtype=np.float64)
    rsi = 50.0 + 18.0 * np.sin(2.0 * np.pi * t / 720.0) + 4.0 * np.cos(2.0 * np.pi * t / 180.0)
    cut = 2600
    cut_ns = int(ends_ns[cut])

    mutated = rsi.copy()
    mutated[cut + 1 :] = 5.0
    mutated[cut + 40 :] = 98.0

    base = fast_pivots.detect_series_pivots_cached(
        ends_ns, rsi, sensitivity=0.5, scale_window=60, min_floor=0.5
    )
    alt = fast_pivots.detect_series_pivots_cached(
        ends_ns, mutated, sensitivity=0.5, scale_window=60, min_floor=0.5
    )
    trunc = fast_pivots.detect_series_pivots(
        ends_ns[: cut + 1], rsi[: cut + 1], sensitivity=0.5, scale_window=60, min_floor=0.5
    )

    assert base is not None and alt is not None
    base_up_to = tuple(p for p in base.result.pivots if p.confirmed_ns <= cut_ns)
    alt_up_to = tuple(p for p in alt.result.pivots if p.confirmed_ns <= cut_ns)
    assert len(base_up_to) >= 4
    assert base_up_to == alt_up_to == trunc.pivots
    np.testing.assert_array_equal(base.result.trend_val[: cut + 1], alt.result.trend_val[: cut + 1])
    np.testing.assert_array_equal(base.result.trend_val[: cut + 1], trunc.trend_val)

    prov_base, asof_base = base.provisional_at(cut_ns)
    prov_alt, asof_alt = alt.provisional_at(cut_ns)
    assert asof_base == cut_ns == asof_alt
    assert prov_base == prov_alt == trunc.provisional
    assert prov_base is not None
    assert 0.0 <= prov_base.progress <= 1.0


def test_sensitivity_monotonicity_and_wick_speed():
    tick = int(0.1 * PX)
    # 1,200s steady warmup (1m ATR(14) ready by ~900s), then one clean peak at idx=1500
    # followed by a monotonic drop from 1810 to 1790 over 400s.
    n = 2100
    ends_ns = (1_700_000_000 + np.arange(1, n + 1, dtype=np.int64)) * SECOND
    prices = np.empty(n, dtype=np.float64)
    for i in range(1200):
        prices[i] = 1800.0 + 0.5 * np.sin(2.0 * np.pi * i / 60.0)
    prices[1200:1501] = np.linspace(1800.0, 1812.0, 301)
    prices[1500:] = np.linspace(1812.0, 1788.0, n - 1500)
    px_int = np.rint(prices * (PX / tick)).astype(np.int64) * tick
    raw = np.zeros((n, 6), dtype=np.int64)
    raw[:, 0] = np.r_[px_int[0], px_int[:-1]]
    raw[:, 3] = px_int
    raw[:, 1] = np.maximum(raw[:, 0], raw[:, 3]) + tick
    raw[:, 2] = np.minimum(raw[:, 0], raw[:, 3]) - tick
    raw[:, 4] = 10

    peak_ns = int(ends_ns[1500])
    conf_times = []
    for sens in fast_pivots.SENSITIVITIES:
        res = fast_pivots.detect_price_pivots(
            ends_ns, raw, tick, frame=1, sensitivity=sens, use_wicks=True
        )
        highs = [p for p in res.pivots if p.side == "high" and p.extreme_ns >= peak_ns - 5 * SECOND]
        assert highs, f"Expected peak confirmation at sensitivity={sens}"
        conf_times.append(highs[0].confirmed_ns)

    assert conf_times == sorted(conf_times)
    assert conf_times[0] < conf_times[-1], (
        "0.25x sensitivity must confirm strictly faster than 1.0x"
    )

    # Inject a sharp downward wick on a bar right after the peak whose close recovers:
    # use_wicks=True must confirm on that wick bar, earlier than close-only use_wicks=False.
    raw_wick = raw.copy()
    raw_wick[1505, 2] -= 20 * tick
    res_wick = fast_pivots.detect_price_pivots(
        ends_ns, raw_wick, tick, frame=1, sensitivity=0.5, use_wicks=True
    )
    res_close = fast_pivots.detect_price_pivots(
        ends_ns, raw_wick, tick, frame=1, sensitivity=0.5, use_wicks=False
    )
    w_hi = [p for p in res_wick.pivots if p.side == "high" and p.extreme_ns >= peak_ns - 5 * SECOND]
    c_hi = [
        p for p in res_close.pivots if p.side == "high" and p.extreme_ns >= peak_ns - 5 * SECOND
    ]
    assert w_hi and c_hi
    assert w_hi[0].confirmed_ns < c_hi[0].confirmed_ns

    # Sensitivity monotonicity also holds for detect_series_pivots.
    series = np.empty(n, dtype=np.float64)
    series[:1200] = 50.0 + 3.0 * np.sin(2.0 * np.pi * np.arange(1200) / 60.0)
    series[1200:1501] = np.linspace(50.0, 82.0, 301)
    series[1500:] = np.linspace(82.0, 22.0, n - 1500)
    ser_times = []
    for sens in fast_pivots.SENSITIVITIES:
        sres = fast_pivots.detect_series_pivots(
            ends_ns, series, sensitivity=sens, scale_window=60, min_floor=0.5
        )
        shighs = [
            p for p in sres.pivots if p.side == "high" and p.extreme_ns >= peak_ns - 5 * SECOND
        ]
        assert shighs
        ser_times.append(shighs[0].confirmed_ns)
    assert ser_times == sorted(ser_times)
    assert ser_times[0] < ser_times[-1]


def test_price_pivots_exact_scale_invariance():
    tick = int(0.1 * PX)
    ends_ns, raw = _make_wave_bars(3200, tick)
    base = fast_pivots.detect_price_pivots(
        ends_ns, raw, tick, frame=1, sensitivity=0.5, use_wicks=True
    )
    assert len(base.pivots) >= 6
    assert base.provisional is not None

    for k in (3, 7, 10):
        scaled = raw.copy()
        scaled[:, :4] *= k
        res = fast_pivots.detect_price_pivots(
            ends_ns, scaled, tick * k, frame=1, sensitivity=0.5, use_wicks=True
        )
        assert len(res.pivots) == len(base.pivots)
        for p0, p1 in zip(base.pivots, res.pivots, strict=True):
            assert p1.extreme_ns == p0.extreme_ns
            assert p1.confirmed_ns == p0.confirmed_ns
            assert p1.side == p0.side
            assert p1.classification == p0.classification
            assert p1.level == pytest.approx(p0.level * k, rel=1e-12)
            assert p1.threshold == pytest.approx(p0.threshold * k, rel=1e-12)
        np.testing.assert_array_equal(res.trend_val, base.trend_val)
        assert res.provisional is not None
        assert res.provisional.side == base.provisional.side
        assert res.provisional.extreme_ns == base.provisional.extreme_ns
        assert res.provisional.progress == pytest.approx(base.provisional.progress, abs=1e-12)
        assert res.provisional.level == pytest.approx(base.provisional.level * k, rel=1e-12)
        assert res.provisional.threshold == pytest.approx(base.provisional.threshold * k, rel=1e-12)


def test_raw_rsi60_vs_double_smoothed_lag():
    """Raw rsi_60 pivots must turn & confirm substantially faster than 3,600s phase-averaged RSI."""
    width = 3600
    # 17 hours warmup + sharp V-bottom turn at t_turn = 61,200s.
    n = 66_000
    ends_ns = (1_700_000_000 + np.arange(1, n + 1, dtype=np.int64)) * SECOND
    t = np.arange(n, dtype=np.float64)
    rsi_60 = 50.0 + 6.0 * np.sin(2.0 * np.pi * t / 3600.0)
    # Sharp drop into t_turn=61,200 (to RSI=24) then sharp rally back to RSI=74 over 1,800s.
    t_turn = 61_200
    rsi_60[t_turn - 900 : t_turn + 1] = np.linspace(55.0, 24.0, 901)
    rsi_60[t_turn : t_turn + 1801] = np.linspace(24.0, 74.0, 1801)
    rsi_60[t_turn + 1800 :] = 74.0

    # 1) Raw derivative pivot detector (no 3,600s moving average).
    raw_res = fast_pivots.detect_series_pivots(
        ends_ns, rsi_60, sensitivity=0.5, scale_window=900, min_floor=0.5
    )

    # 2) Legacy double-smoothed 3,600s phase-averaged RSI pivot pipeline (from second_features.py).
    chain = np.rint(rsi_60 * RSI_PRECISION).astype(np.int64)
    sums = np.r_[np.int64(0), np.cumsum(chain)]
    scaled = np.full(n, np.nan)
    scaled[width - 1 :] = sums[width:] - sums[:-width]
    history = np.zeros((n, 6), dtype=np.int64)
    history[:, :4] = np.nan_to_num(scaled).astype(np.int64)[:, None]
    history[:, 4] = np.isfinite(scaled)
    history[:, 5] = ~np.isfinite(scaled)
    rbar = candles(history, width)
    ordinals = np.arange(n, dtype=np.int64)
    osc_atr = np.empty(n, dtype=np.float64)
    st = kernels.PhaseState(width, prev="nan", atr="zero", count="count")
    kernels.wilder_atr(
        rbar[:, 1].astype(float),
        rbar[:, 2].astype(float),
        scaled,
        rbar[:, 5] == VALID,
        ordinals % width,
        PERIOD,
        st.prev,
        st.atr,
        st.count,
        osc_atr,
        True,
    )
    cp = ClosePivots(1, RSI_FLOOR * RSI_PRECISION * width, RSI_PRECISION * width)
    legacy_events = cp.advance(scaled, np.isfinite(scaled), osc_atr, ordinals, ends_ns)
    legacy_lows = legacy_events["low"]
    legacy_lows = legacy_lows[legacy_lows["confirmed_ns"] >= int(ends_ns[t_turn - 300])]

    turn_ns = int(ends_ns[t_turn])
    raw_lows = [p for p in raw_res.pivots if p.side == "low" and p.confirmed_ns >= turn_ns]
    assert raw_lows, "Raw rsi_60 detector should confirm the V-bottom low"
    assert len(legacy_lows) > 0, "Double-smoothed detector should also eventually confirm the low"

    raw_low = raw_lows[0]
    legacy_conf_ns = int(legacy_lows[0]["confirmed_ns"])
    legacy_ext_ns = int(legacy_lows[0]["extreme_ns"])
    # Raw rsi_60 detects the extreme right at t_turn and confirms >1,000s faster than phase-avg!
    assert abs(raw_low.extreme_ns - turn_ns) <= 5 * SECOND
    assert legacy_ext_ns - turn_ns > 500 * SECOND
    assert legacy_conf_ns - raw_low.confirmed_ns > 1000 * SECOND


def test_provisional_bounds_trend_parity_and_double_confirmation_bar():
    tick = int(0.1 * PX)
    ends_ns, raw = _make_wave_bars(2600, tick)
    # Inject a huge single-second bar after warmup that triggers two intrabar confirmations.
    raw[1800, 0] = int(1800.0 * PX)
    raw[1800, 1] = int(1830.0 * PX)
    raw[1800, 2] = int(1770.0 * PX)
    raw[1800, 3] = int(1825.0 * PX)

    cached = fast_pivots.detect_price_pivots_cached(
        ends_ns, raw, tick, frame=1, sensitivity=0.5, use_wicks=True
    )
    assert cached is not None

    # Verify `_trend_series` matches `swings.Detector` full emit=True `O_TREND` bit-for-bit.
    ordinals = np.arange(len(ends_ns), dtype=np.int64)
    det = swings.Detector(swings.ADDITIVE, 1, 1)
    zero = np.zeros(len(cached.obs_val), dtype=np.int64)
    out, _, _ = det.advance(
        dict(
            value=cached.obs_val,
            row=cached.obs_row.astype(np.int64),
            at=cached.ends_ns[cached.obs_row],
            size=zero,
            side=zero,
        ),
        dict(
            missing=~cached.ready,
            theta=cached.frozen_theta,
            atr=cached.frozen_theta,
            group=ordinals,
            pub=ordinals,
            emit=np.ones(len(ends_ns), dtype=bool),
        ),
    )
    np.testing.assert_array_equal(cached.result.trend_val, out[:, swings.O_TREND])

    # Check provisional_at parity & [0, 1] bounds at multiple cutoffs including right on and after
    # the wide double-confirmation bar.
    for cut in (1400, 1799, 1800, 1801, 1850, 2599):
        cut_ns = int(ends_ns[cut])
        prov, asof_ns = cached.provisional_at(cut_ns)
        trunc = fast_pivots.detect_price_pivots(
            ends_ns[: cut + 1], raw[: cut + 1], tick, frame=1, sensitivity=0.5, use_wicks=True
        )
        assert asof_ns == cut_ns
        assert prov == trunc.provisional
        if prov is not None:
            assert 0.0 <= prov.progress <= 1.0
            assert prov.reversal_remaining >= 0.0
            assert prov.extreme_ns <= cut_ns


def _make_flat_warmup_bars(n: int, tick: int, base_ticks: int = 1000, range_ticks: int = 20):
    """Build 1s bars with constant 1m ATR = `range_ticks` ticks so frozen theta is deterministic."""
    ends_ns = (1_700_000_000 + np.arange(1, n + 1, dtype=np.int64)) * SECOND
    raw = np.zeros((n, 6), dtype=np.int64)
    # Keep flat close at `base_ticks` with every bar spanning `[base - range/2, base + range/2]`
    # during warmup so 1m Wilder ATR(14) equals exactly `range_ticks` ticks.
    half = range_ticks // 2
    raw[:, 0] = base_ticks * tick
    raw[:, 1] = (base_ticks + half) * tick
    raw[:, 2] = (base_ticks - half) * tick
    raw[:, 3] = base_ticks * tick
    raw[:, 4] = 5
    raw[:, 5] = 0
    return ends_ns, raw


def test_provisional_ambiguous_wick_bar_and_multi_confirmation_parity():
    """Cached `provisional_at` must match fresh prefix execution on ambiguous wick orderings."""
    tick = int(0.1 * PX)
    # 1m ATR(14) needs 14*60 = 840s warmup; with range_ticks=20 and sensitivity=0.5, theta=10 ticks.
    # Warmup stays flat at 1000 +/- 10 ticks, then establish an active upward leg at high=1000+10
    # before testing ambiguous wick bars (including [95, 110, 99], [95, 110, 95], downward mirrors,
    # and 2/3-confirmation bars).
    for case in ("up_95_110_99", "up_95_110_95", "down_mirror", "down_equal_close", "triple_conf"):
        ends_ns, raw = _make_flat_warmup_bars(1100, tick, base_ticks=1000, range_ticks=20)
        # Quiet bars after warmup so ATR stays ~20 ticks (theta ~10 ticks) and we control the leg.
        raw[900:, 0:4] = 1000 * tick
        if case in ("up_95_110_99", "up_95_110_95"):
            # Confirm a low at 980 -> start active upward leg with running high = 1000.
            raw[920, 0:4] = [995 * tick, 995 * tick, 980 * tick, 980 * tick]
            raw[921, 0:4] = [980 * tick, 1000 * tick, 980 * tick, 1000 * tick]
            # Ambiguous up-close bar at 925: O=996, L=995 (only 5 ticks below 1000 -> no confirm),
            # H=1010 (new high), C=999 (11 ticks below 1010 -> confirms H=1010 at C!)
            # or C=995 (same value as L=995 -> confirms H=1010 at the 3rd observation, NOT 1st!).
            c_ticks = 999 if case == "up_95_110_99" else 995
            o_ticks = 996 if case == "up_95_110_99" else 995
            raw[925, 0:4] = [o_ticks * tick, 1010 * tick, 995 * tick, c_ticks * tick]
            # Follow-up bars drifting slightly without confirming the new downward leg.
            raw[926, 0:4] = [
                c_ticks * tick,
                (c_ticks + 2) * tick,
                c_ticks * tick,
                (c_ticks + 1) * tick,
            ]
            raw[927, 0:4] = [
                (c_ticks + 1) * tick,
                (c_ticks + 3) * tick,
                (c_ticks - 1) * tick,
                (c_ticks + 2) * tick,
            ]
            check_rows = (924, 925, 926, 927, 935)
        elif case in ("down_mirror", "down_equal_close"):
            # Confirm a high at 1020 -> start active downward leg with running low = 1000.
            raw[920, 0:4] = [1005 * tick, 1020 * tick, 1005 * tick, 1020 * tick]
            raw[921, 0:4] = [1020 * tick, 1020 * tick, 1000 * tick, 1000 * tick]
            # Ambiguous down-close bar at 925: O=1004, H=1005 (5 ticks above 1000 -> no confirm),
            # L=990 (new low), C=1001 or C=1005 (confirms L=990 at final observation C!).
            c_ticks = 1001 if case == "down_mirror" else 1005
            o_ticks = 1004 if case == "down_mirror" else 1006
            raw[925, 0:4] = [o_ticks * tick, 1005 * tick, 990 * tick, c_ticks * tick]
            raw[926, 0:4] = [
                c_ticks * tick,
                c_ticks * tick,
                (c_ticks - 2) * tick,
                (c_ticks - 1) * tick,
            ]
            check_rows = (924, 925, 926, 935)
        else:
            # Triple-confirmation bar: active up leg at 1000, up-close bar [L=960, H=1050, C=970]
            # confirms prior high at L=960, confirms low=960 at H=1050, confirms high=1050 at C=970!
            raw[920, 0:4] = [995 * tick, 995 * tick, 980 * tick, 980 * tick]
            raw[921, 0:4] = [980 * tick, 1000 * tick, 980 * tick, 1000 * tick]
            raw[925, 0:4] = [965 * tick, 1050 * tick, 960 * tick, 970 * tick]
            raw[926, 0:4] = [970 * tick, 972 * tick, 968 * tick, 971 * tick]
            check_rows = (924, 925, 926, 935)

        cached = fast_pivots.detect_price_pivots_cached(
            ends_ns, raw, tick, frame=1, sensitivity=0.5, use_wicks=True
        )
        assert cached is not None
        for cut in check_rows:
            cut_ns = int(ends_ns[cut])
            prov, asof_ns = cached.provisional_at(cut_ns)
            trunc = fast_pivots.detect_price_pivots(
                ends_ns[: cut + 1], raw[: cut + 1], tick, frame=1, sensitivity=0.5, use_wicks=True
            )
            assert asof_ns == cut_ns
            assert prov == trunc.provisional, f"Mismatch on case={case} at cut={cut}"
            if case == "up_95_110_99" and cut == 925:
                assert prov is not None
                assert prov.side == "low"
                assert prov.level == pytest.approx(999 * tick / PX)
                assert prov.progress == pytest.approx(0.0)
            if case == "up_95_110_95" and cut == 925:
                assert prov is not None
                assert prov.side == "low"
                assert prov.level == pytest.approx(995 * tick / PX)
                assert prov.progress == pytest.approx(0.0)
            if case == "down_mirror" and cut == 925:
                assert prov is not None
                assert prov.side == "high"
                assert prov.level == pytest.approx(1001 * tick / PX)
                assert prov.progress == pytest.approx(0.0)
            if case == "triple_conf" and cut == 925:
                bar_pivs = [p for p in trunc.pivots if p.confirmed_ns == cut_ns]
                assert [p.side for p in bar_pivs] == ["high", "low", "high"]
                assert prov is not None
                assert prov.side == "low"
                assert prov.level == pytest.approx(970 * tick / PX)
                assert prov.progress == pytest.approx(0.0)


def test_simultaneous_confirmations_preserve_wick_order():
    """Simultaneous intrabar confirmations must preserve detector wick order, not sort by side."""
    tick = int(0.1 * PX)

    # Up-close bar [L, H, C] from active downward leg: L sets new low, H confirms Low,
    # C confirms High. Both extreme_ns and confirmed_ns coincide on bar 925; sequence MUST be
    # low -> high -> developing low.
    ends_ns, raw_up = _make_flat_warmup_bars(1000, tick, base_ticks=1000, range_ticks=20)
    raw_up[900:, 0:4] = 1000 * tick
    raw_up[920, 0:4] = [1005 * tick, 1020 * tick, 1005 * tick, 1020 * tick]
    raw_up[921, 0:4] = [1020 * tick, 1020 * tick, 1000 * tick, 1000 * tick]
    # Up-close bar: O=990, L=980, H=1030, C=1005 -> [980, 1030, 1005].
    raw_up[925, 0:4] = [990 * tick, 1030 * tick, 980 * tick, 1005 * tick]
    res_up = fast_pivots.detect_price_pivots(
        ends_ns[:926], raw_up[:926], tick, frame=1, sensitivity=0.5, use_wicks=True
    )
    bar_up = [p for p in res_up.pivots if p.confirmed_ns == int(ends_ns[925])]
    assert len(bar_up) == 2
    assert bar_up[0].extreme_ns == bar_up[1].extreme_ns == int(ends_ns[925])
    assert [p.side for p in bar_up] == ["low", "high"]
    assert res_up.provisional is not None and res_up.provisional.side == "low"

    # Down-close mirror [H, L, C] from active upward leg: H sets new high, L confirms High,
    # C confirms Low.
    ends_ns, raw_dn = _make_flat_warmup_bars(1000, tick, base_ticks=1000, range_ticks=20)
    raw_dn[900:, 0:4] = 1000 * tick
    raw_dn[920, 0:4] = [995 * tick, 995 * tick, 980 * tick, 980 * tick]
    raw_dn[921, 0:4] = [980 * tick, 1000 * tick, 980 * tick, 1000 * tick]
    # Down-close bar: O=1010, H=1020, L=970, C=995 -> [1020, 970, 995].
    raw_dn[925, 0:4] = [1010 * tick, 1020 * tick, 970 * tick, 995 * tick]
    res_dn = fast_pivots.detect_price_pivots(
        ends_ns[:926], raw_dn[:926], tick, frame=1, sensitivity=0.5, use_wicks=True
    )
    bar_dn = [p for p in res_dn.pivots if p.confirmed_ns == int(ends_ns[925])]
    assert len(bar_dn) == 2
    assert bar_dn[0].extreme_ns == bar_dn[1].extreme_ns == int(ends_ns[925])
    assert [p.side for p in bar_dn] == ["high", "low"]
    assert res_dn.provisional is not None and res_dn.provisional.side == "high"
