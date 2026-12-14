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


def test_price_pivots_strict_future_mutation_causality():
    tick = int(0.1 * PX)
    ends_ns, raw = _make_wave_bars(3600, tick)
    cut = 2500
    cut_ns = int(ends_ns[cut])

    mutated = raw.copy()
    # Violently crash then spike every bar strictly after `cut`.
    mutated[cut + 1 :, 0:4] = int(1200.0 * PX)
    mutated[cut + 50 :, 0:4] = int(2500.0 * PX)

    base = fast_pivots.detect_price_pivots_cached(ends_ns, raw, tick, frame=1, sensitivity=0.5)
    alt = fast_pivots.detect_price_pivots_cached(ends_ns, mutated, tick, frame=1, sensitivity=0.5)
    trunc = fast_pivots.detect_price_pivots(
        ends_ns[: cut + 1], raw[: cut + 1], tick, frame=1, sensitivity=0.5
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


def test_sensitivity_monotonicity_and_no_intrabar_order_inference():
    tick = int(0.1 * PX)
    # 1,200s steady warmup (1m ATR(14) ready by ~900s), then one clean peak at idx=1500
    # followed by a monotonic drop from 1812 to 1788 over 600s.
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
        res = fast_pivots.detect_price_pivots(ends_ns, raw, tick, frame=1, sensitivity=sens)
        highs = [p for p in res.pivots if p.side == "high" and p.extreme_ns >= peak_ns - 5 * SECOND]
        assert highs, f"Expected peak confirmation at sensitivity={sens}"
        conf_times.append(highs[0].confirmed_ns)

    assert conf_times == sorted(conf_times)
    assert conf_times[0] < conf_times[-1], (
        "0.25x sensitivity must confirm strictly faster than 1.0x"
    )

    # Injecting a sharp intrabar downward wick whose close recovers must NOT confirm on that bar
    # from an assumed intrabar OHLC sequence (AGENTS.md: never infer trade sequence from OHLC).
    raw_spike = raw.copy()
    raw_spike[1505, 2] -= 50 * tick
    res_spike = fast_pivots.detect_price_pivots(ends_ns, raw_spike, tick, frame=1, sensitivity=0.5)
    spike_hi = [
        p for p in res_spike.pivots if p.side == "high" and p.extreme_ns >= peak_ns - 5 * SECOND
    ]
    assert spike_hi
    assert spike_hi[0].confirmed_ns > int(ends_ns[1505])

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
    base = fast_pivots.detect_price_pivots(ends_ns, raw, tick, frame=1, sensitivity=0.5)
    assert len(base.pivots) >= 6
    assert base.provisional is not None

    for k in (3, 7, 10):
        scaled = raw.copy()
        scaled[:, :4] *= k
        res = fast_pivots.detect_price_pivots(ends_ns, scaled, tick * k, frame=1, sensitivity=0.5)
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


def test_close_only_1x_parity_with_native_close_pivots():
    """At 1.0x, detect_price_pivots matches ClosePivots timing, classes, and display values."""
    tick = int(0.1 * PX)
    ends_ns, raw = _make_wave_bars(3600, tick)
    # Include unprinted seconds and a coverage gap to exercise resets alongside confirmations.
    raw[1500:1505, 4] = 0
    raw[2200:2204, 5] = 1
    res = fast_pivots.detect_price_pivots(ends_ns, raw, tick, frame=1, sensitivity=1.0)
    assert len(res.pivots) >= 4

    # Reproduce native ClosePivots on the exact same 1-minute Wilder ATR(14) and readiness mask.
    width = 60
    bars = candles(raw, width)
    valid = bars[:, 5] == VALID
    ordinals = np.arange(len(ends_ns), dtype=np.int64)
    atr_raw = np.empty(len(ends_ns), dtype=np.float64)
    st = kernels.PhaseState(width, prev="nan", atr="zero", count="count")
    kernels.wilder_atr(
        bars[:, 1].astype(float),
        bars[:, 2].astype(float),
        bars[:, 3].astype(float),
        valid,
        ordinals % width,
        PERIOD,
        st.prev,
        st.atr,
        st.count,
        atr_raw,
        True,
    )
    cp = ClosePivots(1, float(tick), PX)
    observed = (raw[:, 4] > 0) & (raw[:, 5] == 0)
    masked_close = np.where(valid, raw[:, 3].astype(np.float64), np.nan)
    native = cp.advance(masked_close, observed, atr_raw, ordinals, ends_ns)
    native_list = []
    reset_count = 0
    for side in ("high", "low"):
        recs = native[side]
        reset_count += int(np.sum((recs["asof_ns"] >= 0) & (recs["confirmed_ns"] < 0)))
        for rec in recs[recs["confirmed_ns"] >= 0]:
            cls_v = int(rec["classification"])
            native_list.append(
                fast_pivots.Pivot(
                    extreme_ns=int(rec["extreme_ns"]),
                    confirmed_ns=int(rec["confirmed_ns"]),
                    side=side,
                    level=float(rec["level"]),
                    threshold=float(rec["threshold"]),
                    classification=None if cls_v == 2 else cls_v,
                )
            )
    assert reset_count >= 2  # both high and low sides emit reset records at the coverage gap
    native_list.sort(key=lambda p: (p.confirmed_ns, p.extreme_ns, p.side))
    assert len(res.pivots) == len(native_list)
    for got, exp in zip(res.pivots, native_list, strict=True):
        assert got.extreme_ns == exp.extreme_ns
        assert got.confirmed_ns == exp.confirmed_ns
        assert got.side == exp.side
        assert got.classification == exp.classification
        assert got.level == pytest.approx(exp.level, rel=1e-12)
        assert got.threshold == pytest.approx(exp.threshold, rel=1e-12)


def test_provisional_bounds_trend_parity_and_resets():
    tick = int(0.1 * PX)
    ends_ns, raw = _make_wave_bars(2600, tick)
    # Inject a coverage gap (missing coverage flag) to verify reset handling in provisional_at.
    raw[1800:1805, 5] = 1
    # Also inject a few unprinted (zero-volume) seconds while ready.
    raw[2100:2104, 4] = 0

    cached = fast_pivots.detect_price_pivots_cached(ends_ns, raw, tick, frame=1, sensitivity=0.5)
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

    # Check provisional_at parity & [0, 1] bounds across confirmations, resets, and unprinted bars.
    conf_rows = [int(r) for r in cached.piv_row[:3]]
    check_cuts = sorted({1400, 1799, 1800, 1804, 1805, 1850, 2102, 2599, *conf_rows})
    for cut in check_cuts:
        cut_ns = int(ends_ns[cut])
        prov, asof_ns = cached.provisional_at(cut_ns)
        trunc = fast_pivots.detect_price_pivots(
            ends_ns[: cut + 1], raw[: cut + 1], tick, frame=1, sensitivity=0.5
        )
        assert asof_ns == cut_ns
        assert prov == trunc.provisional
        if prov is not None:
            assert 0.0 <= prov.progress <= 1.0
            assert prov.reversal_remaining >= 0.0
            assert prov.extreme_ns <= cut_ns
