import itertools

import numpy as np
import pytest
from strategy_core.market import PX
from strategy_core.native_indicators import COLUMNS, FEATURES, PERIOD, NativeIndicators
from strategy_core.native_windows import FRAMES, LiveWindow
from strategy_core.timeframes import FAST


@pytest.mark.parametrize("frame", FRAMES, ids=lambda frame: frame.name)
def test_native_chunk_and_single_second_window_replay(frame):
    # The irregular cuts split 10s and 60s groups. A clock jump models a closed market.
    n = frame.window_seconds * (PERIOD + 3)
    ends = np.arange(1, n + 1, dtype=np.int64)
    ends[n // 2 :] += 100000
    rows = np.zeros((n, 6), dtype=np.int64)
    price = (np.arange(n) % 173 - 90) * 10
    rows[:, :5] = np.column_stack((price, price + 10, price - 10, price, np.ones(n)))
    rows[-17, 5] = 1
    first = 1201
    expected, times = NativeIndicators(frame, 10).update(rows, ends, first)
    stream = NativeIndicators(frame, 10)
    cuts = [0, 1, 7, 61, n // 2, n - 24, n]
    chunks = [stream.update(rows[a:b], ends[a:b], first + a) for a, b in itertools.pairwise(cuts)]
    np.testing.assert_array_equal(np.concatenate([v for v, t in chunks]), expected)
    np.testing.assert_array_equal(np.concatenate([t for v, t in chunks]), times)

    # Independent seconds-to-windows replay, followed by one emission per indicator call.
    live = LiveWindow(frame.seconds)
    incremental = NativeIndicators(frame, 10)
    latest = np.full(len(COLUMNS), np.nan)
    latest_time = -1
    replay, replay_times = [], []
    for i, row in enumerate(rows):
        ordinal = first + i
        emitted = live.update(ordinal, row)
        if emitted is not None:
            latest = incremental.emissions(np.array([emitted]), np.array([ordinal]))[0]
            latest_time = ends[i]
        replay.append(latest)
        replay_times.append(latest_time)
    np.testing.assert_array_equal(expected, replay)
    np.testing.assert_array_equal(times, replay_times)


@pytest.mark.parametrize("invalid", [1, 2, 3])
def test_wilder_seed_floor_and_reseed(invalid):
    # Isolate one phase, with rising closes crossing zero and an invalid window in the middle.
    closes = np.arange(-14, 17)
    rows = np.column_stack((closes, closes, closes, closes, np.ones(31), np.zeros(31))).astype("i8")
    rows[15, 5] = invalid

    def calculate(rows, tick):
        return NativeIndicators(FAST, tick).emissions(rows, 60 * np.arange(1, 32))

    values = calculate(rows, 2)
    assert np.isnan(values[:13]).all()
    assert np.isnan(values[13, 0]) and values[13, 1] == pytest.approx(13 / 14 / PX)
    assert values[14, 0] == 100 and values[14, 2] == 0.5
    assert np.isnan(values[15:29]).all()
    assert np.isnan(values[29, 0]) and np.isfinite(values[29, 1])
    np.testing.assert_array_equal(values[14], values[30])
    scaled = rows.copy()
    scaled[:, :4] *= 8
    scaled[:, 4] *= 19
    other = calculate(scaled, 16)
    np.testing.assert_array_equal(values[:, [0, 2]], other[:, [0, 2]])
    np.testing.assert_array_equal(values[:, 1] * 8, other[:, 1])
    rows[:, :4] = 0
    assert calculate(rows, 2)[14].tolist() == [50, 0, 0]
    assert [f.name for f in FEATURES] == ["rsi", "ret_atr"]
