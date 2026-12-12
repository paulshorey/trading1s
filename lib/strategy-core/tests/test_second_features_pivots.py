import itertools

import numpy as np
import pytest
from strategy_core import second_features as core
from strategy_core import second_summary
from strategy_core.features import Unit
from strategy_core.market import SECOND
from strategy_core.native_pivots import RECORD
from strategy_core.state import export_state, import_state


def _oscillating_session(n=6000, gap_at=None, tick=1):
    """Build a multi-wave 1-second session that produces multiple price & RSI pivots."""
    t = np.arange(n, dtype=np.float64)
    # Multi-frequency wave with varying amplitudes so we get higher/lower highs & lows
    # and both regular and hidden RSI divergences on the 1-minute frame.
    wave = (
        200.0 * np.sin(t / 70.0)
        + 90.0 * np.sin(t / 190.0 + 0.4)
        + 35.0 * np.cos(t / 29.0)
        + 0.015 * t
    )
    close = np.rint(10_000 + wave).astype(np.int64) * tick
    high = close + 2 * tick
    low = close - 2 * tick
    vol = (10 + (np.arange(n, dtype=np.int64) % 7)).astype(np.int64)
    missing = np.zeros(n, dtype=np.int64)
    raw = np.column_stack((close, high, low, close, vol, missing))
    if gap_at is not None:
        raw[gap_at, 5] = 1
    ends = (np.arange(1, n + 1, dtype=np.int64)) * SECOND
    return raw, ends


def test_new_pivot_features_registered_with_expected_units_and_discreteness():
    inv = core.inventory()
    expected_units = {
        "bull_div_low": Unit.FLAG,
        "hidden_bull_div_low": Unit.FLAG,
        "bear_div_high": Unit.FLAG,
        "hidden_bear_div_high": Unit.FLAG,
        "seconds_since_price_high": Unit.SECONDS,
        "seconds_since_price_low": Unit.SECONDS,
        "seconds_since_rsi_high": Unit.SECONDS,
        "seconds_since_rsi_low": Unit.SECONDS,
        "rsi_high_level": Unit.INDEX,
        "rsi_low_level": Unit.INDEX,
        "rsi_high_delta": Unit.RSI_POINTS,
        "rsi_low_delta": Unit.RSI_POINTS,
        "price_high_delta_atr": Unit.ATR,
        "price_low_delta_atr": Unit.ATR,
    }
    for m in core.FRAMES:
        for base, unit in expected_units.items():
            name = f"{base}_{m}"
            assert name in inv, f"Missing {name} from inventory()"
            spec = inv[name]
            assert spec.unit == unit
            assert spec.description and spec.readiness
            if unit == Unit.FLAG:
                assert second_summary.is_discrete_feature(name, spec.unit)


def test_signed_divergences_recency_levels_deltas_and_last_pivots():
    raw, ends = _oscillating_session(n=5500, gap_at=3800, tick=1)
    delivery = core.Delivery(1)
    values, windows = delivery.advance(raw, ends, 1)
    assert set(values) == set(core.inventory())
    assert set(windows) == {1, 60}

    expected_pivot_keys = {
        f"{series}_{side}_{m}"
        for series in ("price", "rsi")
        for side in ("high", "low")
        for m in core.FRAMES
    }
    assert set(delivery.last_pivots) == expected_pivot_keys
    for k, recs in delivery.last_pivots.items():
        assert recs.dtype == RECORD, k
        assert (recs["asof_ns"] >= 0).all(), k
        assert (recs["confirmed_ns"] >= 0).all(), k
        assert (recs["extreme_ns"] <= recs["confirmed_ns"]).all(), k

    # Confirm 1-minute frame generated multiple price and RSI pivots.
    for k in ("price_high_1", "price_low_1", "rsi_high_1", "rsi_low_1"):
        assert len(delivery.last_pivots[k]) >= 4, f"Expected >=4 pivots for {k}"

    # Verify signed divergence exact truth tables on frame 1.
    pl = values["price_low_class_1"]
    rl = values["rsi_low_class_1"]
    ph = values["price_high_class_1"]
    rh = values["rsi_high_class_1"]
    np.testing.assert_equal(
        values["bull_div_low_1"],
        np.where(np.isfinite(pl + rl), ((pl == -1) & (rl == 1)).astype(float), np.nan),
    )
    np.testing.assert_equal(
        values["hidden_bull_div_low_1"],
        np.where(np.isfinite(pl + rl), ((pl == 1) & (rl == -1)).astype(float), np.nan),
    )
    np.testing.assert_equal(
        values["bear_div_high_1"],
        np.where(np.isfinite(ph + rh), ((ph == 1) & (rh == -1)).astype(float), np.nan),
    )
    np.testing.assert_equal(
        values["hidden_bear_div_high_1"],
        np.where(np.isfinite(ph + rh), ((ph == -1) & (rh == 1)).astype(float), np.nan),
    )
    # At least one finite observation for every divergence flag.
    for name in (
        "bull_div_low_1",
        "hidden_bull_div_low_1",
        "bear_div_high_1",
        "hidden_bear_div_high_1",
    ):
        assert np.isfinite(values[name]).any(), name
        finite = values[name][np.isfinite(values[name])]
        assert set(finite.tolist()).issubset({0.0, 1.0})

    # Verify recency is 0 at exact confirmation seconds, >=0 everywhere finite, and NaN at gap.
    for series in ("price", "rsi"):
        for side in ("high", "low"):
            rec_col = values[f"seconds_since_{series}_{side}_1"]
            finite_rec = rec_col[np.isfinite(rec_col)]
            assert len(finite_rec) > 0
            assert (finite_rec >= 0.0).all()
            pivots = delivery.last_pivots[f"{series}_{side}_1"]
            conf_idx = ends.searchsorted(pivots["confirmed_ns"])
            np.testing.assert_equal(rec_col[conf_idx], 0.0)
            # Right after the gap (at 3800), recency resets to NaN.
            assert np.isnan(rec_col[3800])

    # Verify RSI levels are in [0, 100] and match confirmed pivot records at confirmation seconds.
    for side in ("high", "low"):
        lvl = values[f"rsi_{side}_level_1"]
        finite_lvl = lvl[np.isfinite(lvl)]
        assert len(finite_lvl) > 0
        assert (finite_lvl >= 0.0).all() and (finite_lvl <= 100.0).all()
        pivots = delivery.last_pivots[f"rsi_{side}_1"]
        conf_idx = ends.searchsorted(pivots["confirmed_ns"])
        np.testing.assert_allclose(lvl[conf_idx], pivots["level"], atol=1e-12)
        # First pivot before the gap has no previous level -> delta must be NaN.
        delta = values[f"rsi_{side}_delta_1"]
        assert np.isnan(delta[conf_idx[0]])
        # Second pivot (before gap at 3800) has delta == L1 - L0.
        if conf_idx[1] < 3800:
            assert delta[conf_idx[1]] == pytest.approx(
                float(pivots["level"][1] - pivots["level"][0]), abs=1e-12
            )
        # Gap resets delta to NaN, and the first pivot after the gap must also have NaN delta.
        assert np.isnan(delta[3800])
        post_gap = pivots[pivots["confirmed_ns"] > ends[3800]]
        if len(post_gap) >= 2:
            post_idx = ends.searchsorted(post_gap["confirmed_ns"])
            assert np.isnan(delta[post_idx[0]])
            assert delta[post_idx[1]] == pytest.approx(
                float(post_gap["level"][1] - post_gap["level"][0]), abs=1e-12
            )

    # Verify price_high/low_delta_atr sign matches classification whenever both are finite.
    for side in ("high", "low"):
        cls = values[f"price_{side}_class_1"]
        pdelta = values[f"price_{side}_delta_atr_1"]
        both = np.isfinite(cls) & np.isfinite(pdelta)
        assert both.any()
        np.testing.assert_equal(np.sign(pdelta[both]), cls[both])
        # Verify delta_atr is in real ATR units (not off by PX=1e9).
        assert np.abs(pdelta[both]).max() > 0.1
        # First confirmed pivot before gap has NaN delta.
        pivots = delivery.last_pivots[f"price_{side}_1"]
        first_idx = int(ends.searchsorted(pivots["confirmed_ns"][0]))
        assert np.isnan(pdelta[first_idx])
        assert np.isnan(pdelta[3800])


def test_new_pivot_features_preserve_exact_price_and_size_scale_invariance():
    raw, ends = _oscillating_session(n=5000, gap_at=3200, tick=1)
    base, _ = core.Delivery(1).advance(raw, ends, 1)

    scaled = raw.copy()
    scaled[:, :4] *= 7
    scaled[:, 4] *= 5
    other, _ = core.Delivery(7).advance(scaled, ends, 1)

    for name in core.inventory():
        np.testing.assert_allclose(base[name], other[name], atol=1e-10, err_msg=name)


def test_bulk_vs_checkpoint_restart_and_single_second_parity_across_pivots_and_gap():
    raw, ends = _oscillating_session(n=4500, gap_at=3000, tick=1)
    # Include a simulated closure jump midway through.
    ends[2000:] += 2 * 3600 * SECOND

    bulk = core.Delivery(1)
    expected, _ = bulk.advance(raw, ends, 10)

    # Split across multiple chunks including right before/after pivots and the gap,
    # exporting and restoring state between chunks, and stepping single-second at the tail.
    splits = [0, 1200, 2000, 2999, 3000, 3001, 3600, 4490]
    stream = core.Delivery(1)
    collected_pivots = {k: [] for k in bulk.last_pivots}

    for a, b in itertools.pairwise(splits):
        vals, _ = stream.advance(raw[a:b], ends[a:b], 10 + a)
        for k in expected:
            np.testing.assert_equal(vals[k], expected[k][a:b], err_msg=f"{k} chunk [{a}:{b}]")
        for k, recs in stream.last_pivots.items():
            collected_pivots[k].append(recs)
        restarted = core.Delivery(1)
        import_state(restarted, export_state(stream))
        stream = restarted

    # Single-second parity for the remaining 10 seconds with checkpoint restart every second.
    for i in range(splits[-1], len(raw)):
        vals, _ = stream.advance(raw[i : i + 1], ends[i : i + 1], 10 + i)
        for k in expected:
            np.testing.assert_equal(vals[k][0], expected[k][i], err_msg=f"{k} single-second {i}")
        for k, recs in stream.last_pivots.items():
            collected_pivots[k].append(recs)
        restarted = core.Delivery(1)
        import_state(restarted, export_state(stream))
        stream = restarted

    # Concatenating last_pivots across chunks matches bulk last_pivots bit-for-bit.
    for k, bulk_recs in bulk.last_pivots.items():
        joined = np.concatenate(collected_pivots[k]) if collected_pivots[k] else np.empty(0, RECORD)
        np.testing.assert_equal(joined, bulk_recs, err_msg=f"last_pivots mismatch for {k}")
