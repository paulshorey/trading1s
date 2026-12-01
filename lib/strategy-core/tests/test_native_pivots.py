import numpy as np
import pytest
from strategy_core.native_pivots import ClosePivots, NativePivots, asof
from strategy_core.timeframes import FAST, MIDDLE


def test_close_confirmations_signed_price_ties_structure_and_gaps():
    series = ClosePivots(1, 1)
    x = np.array([0, -4, 0, 0, -3, 2, -5, 1, -4, np.nan, 0, 1, 4], float)
    t = np.arange(len(x)) + 100
    r = series.advance(x, np.ones(len(x), bool), np.ones(len(x)), np.arange(len(x)), t)
    h = asof(r["high"], t)
    lo = asof(r["low"], t)
    assert h["confirmed_ns"][3] == -1
    assert (h["extreme_ns"][4], h["confirmed_ns"][4]) == (102, 104)
    assert h["classification"][6] == 1 and h["classification"][8] == -1
    assert lo["classification"][5] == 1 and lo["classification"][7] == -1
    assert h["confirmed_ns"][9] == lo["confirmed_ns"][9] == -1
    assert lo["classification"][-1] == 2


def test_threshold_frozen_at_extreme_and_silent_steps_cannot_confirm():
    p = ClosePivots(1, 1)
    x = np.array([0, 0, 10, 8, 7, 5, 5], float)
    r = p.advance(
        x,
        np.array([1, 1, 1, 1, 1, 0, 1], bool),
        np.array([5, 5, 1, 1, 1, 1, 1.0]),
        np.arange(7),
        np.arange(7),
    )
    high = r["high"]
    assert high["extreme_ns"].tolist() == [2]
    assert high["confirmed_ns"].tolist() == [6]
    assert high["threshold"].tolist() == [5]


def test_published_prefix_and_chunk_parity():
    n = 35000
    ends = np.arange(n, dtype=np.int64) + 1
    ends[n // 2 :] += 10000
    x = np.rint(np.sin(ends / 230) * 80).astype(np.int64)
    rows = np.column_stack((x, x + 1, x - 1, x, np.ones_like(x), np.zeros_like(x)))
    rows[25000, 5] = 1
    for frame in (FAST, MIDDLE):
        full = NativePivots(frame, 1).update(rows, ends, 1)
        stream = NativePivots(frame, 1)
        chunks = [
            stream.update(rows[a:b], ends[a:b], a + 1)
            for a, b in ((0, 10003), (10003, 17501), (17501, n))
        ]
        for name, events in full.items():
            assert (events["confirmed_ns"] >= 0).any()
            for field in events.dtype.names:
                np.testing.assert_array_equal(
                    events[field], np.concatenate([part[name][field] for part in chunks])
                )
                np.testing.assert_array_equal(
                    events[field][events["asof_ns"] <= ends[10002]], chunks[0][name][field]
                )


@pytest.mark.parametrize("ticks", [1, 17, 161])
def test_exact_fixed_point_thresholds_confirm_at_equality(ticks):
    tick = 100_000_000
    rows = np.tile(
        np.array([1000 * tick, (1000 + ticks) * tick, 1000 * tick, 1000 * tick, 1, 0]), (846, 1)
    )
    rows[840, 3] = (1000 + ticks) * tick
    t = np.arange(1, len(rows) + 1)
    high = NativePivots(FAST, tick).update(rows, t, 1)["price_high"]
    assert (high[0]["extreme_ns"], high[0]["confirmed_ns"]) == (841, 842)
    assert high[0]["threshold"] == ticks * tick
    # The rounded 60-phase means 32.01 and 31.76 differ by exactly the RSI floor.
    series = NativePivots(FAST, tick).rsi
    x = np.array([30, 30, 32.01, 31.76])
    scaled = np.rint(x * series.units_per_point)
    rsi = series.advance(scaled, np.ones(4, bool), np.zeros(4), t[:4], t[:4])["high"]
    assert rsi[0]["confirmed_ns"] == 4 and rsi[0]["threshold"] == 0.25
    assert rsi[0]["level"] == 32.01
