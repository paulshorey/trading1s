"""Kernels of the minute-level research panel: aggregation, causality and labels."""

import numpy as np
import pytest
from strategy_core import research_panel as rp


def test_seconds_aggregate_into_minutes_with_activity_and_direction():
    second = 1_000_000_000
    ts = np.array([0, 1, 5, 60, 61, 125], np.int64) * second
    open_ = np.array([10.0, 10.5, 11.0, 11.0, 10.0, 9.0])
    high = np.array([10.5, 11.0, 11.0, 11.5, 10.0, 9.5])
    low = np.array([10.0, 10.5, 10.5, 10.0, 9.0, 9.0])
    close = np.array([10.5, 11.0, 10.5, 10.0, 9.0, 9.5])
    volume = np.array([1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
    bars = rp.minute_bars(ts, open_, high, low, close, volume)
    assert bars["start_ns"].tolist() == [0, 60 * second, 120 * second]
    assert bars["open"].tolist() == [10.0, 11.0, 9.0]
    assert bars["high"].tolist() == [11.0, 11.5, 9.5]
    assert bars["low"].tolist() == [10.0, 9.0, 9.0]
    assert bars["close"].tolist() == [10.5, 9.0, 9.5]
    assert bars["volume"].tolist() == [6.0, 9.0, 6.0]
    assert bars["seconds"].tolist() == [3, 2, 1]
    assert bars["up_volume"].tolist() == [3.0, 0.0, 6.0]  # seconds that closed above their open
    assert bars["down_volume"].tolist() == [3.0, 9.0, 0.0]
    # Squared one-second close changes inside each minute: (0.5, -0.5), (-1.0), none.
    assert np.allclose(bars["rv"], [0.5, 1.0, 0.0])


def test_volatility_and_rsi_read_only_the_past_and_ignore_price_scale():
    rng = np.random.default_rng(7)
    close = 100 + np.cumsum(rng.normal(0, 0.3, 4000))
    change = np.r_[np.nan, np.diff(close)]
    floor = np.full(len(close), 0.001)
    sigma = rp.ew_rms(change, 120, floor)
    era = np.zeros(len(close), np.int64)
    rsi = rp.phase_rsi(close, era, 15, 14)
    later = close.copy()
    later[3000:] += 50.0  # the future changes
    again = rp.ew_rms(np.r_[np.nan, np.diff(later)], 120, floor)
    assert np.array_equal(again[:3000], sigma[:3000], equal_nan=True)
    assert np.array_equal(rp.phase_rsi(later, era, 15, 14)[:3000], rsi[:3000], equal_nan=True)
    assert np.allclose(rp.ew_rms(change * 7, 120, floor * 7), sigma * 7, equal_nan=True)
    assert np.allclose(rp.phase_rsi(close * 7, era, 15, 14), rsi, equal_nan=True)
    # A break in the series restarts every chain: a jump across it moves no value.
    broken, jumped = era.copy(), close.copy()
    broken[2000:], jumped[2000:] = 1, jumped[2000:] + 500.0
    apart = rp.phase_rsi(close, broken, 15, 14)
    assert np.isnan(apart[2000 : 2000 + 15 * 14 - 1]).all() and not np.isnan(apart[2300])
    assert np.allclose(rp.phase_rsi(jumped, broken, 15, 14), apart, equal_nan=True)
    assert not np.allclose(rp.phase_rsi(jumped, era, 15, 14), apart, equal_nan=True)
    assert np.nanmin(rsi) >= 0 and np.nanmax(rsi) <= 100
    gap = change.copy()
    gap[500:520] = np.nan  # an unknown stretch leaves the estimate where it was
    assert np.all(np.diff(rp.ew_rms(gap, 120, floor)[499:520]) == 0)


def test_rolling_windows_need_every_row():
    values = np.array([1.0, 2.0, np.nan, 4.0, 5.0, 6.0])
    assert np.array_equal(
        rp.rolling_sum(values, 2), [np.nan, 3.0, np.nan, np.nan, 9.0, 11.0], equal_nan=True
    )
    top, bottom = rp.rolling_extremes(values + 1, values - 1, 2)
    assert np.array_equal(top, [np.nan, 3.0, np.nan, np.nan, 6.0, 7.0], equal_nan=True)
    assert np.array_equal(bottom, [np.nan, 0.0, np.nan, np.nan, 3.0, 4.0], equal_nan=True)


def labels(close, high=None, low=None, group=None, horizon=3):
    close = np.asarray(close, float)
    high = close if high is None else np.asarray(high, float)
    low = close if low is None else np.asarray(low, float)
    group = np.ones(len(close), np.int64) if group is None else np.asarray(group, np.int64)
    change = np.r_[0.0, np.diff(close)]
    unit = np.ones(len(close))
    return rp.forward_labels(close, high, low, change, unit, group, horizon, 1.0, 2.0)


def test_a_bracket_resolves_by_what_is_touched_first_and_the_stop_wins_a_tie():
    # A steady rise: the long reaches its target of 2 on the second minute.
    move, mfe, mae, spread, _, long_hit, short_hit, long_move, short_move, _ = labels(
        [10, 11, 12, 13, 14, 15]
    )
    assert move[0] == 3 and mfe[0] == 3 and mae[0] == -1 and spread[0] == 2
    assert long_hit[0] == 1 and long_move[0] == 2
    assert short_hit[0] == -1 and short_move[0] == -1
    # Neither level is reached: the result is the move at the horizon.
    flat = labels([10, 10.5, 10.2, 10.4, 10.1, 10.0])
    assert flat[5][0] == 0 and flat[7][0] == flat[0][0] == pytest.approx(0.4)
    assert flat[8][0] == pytest.approx(-0.4)
    # One minute touches both levels: the conservative result is the stop.
    wide = labels([10, 10, 10, 10, 10], high=[10, 12.5, 10, 10, 10], low=[10, 8.5, 10, 10, 10])
    assert wide[5][0] == -1 and wide[7][0] == -1 and wide[9] >= 1


def test_no_label_crosses_a_contract_change_or_an_unknown_stretch():
    close = [10, 11, 12, 13, 14, 15, 16, 17]
    move = labels(close, group=[1, 1, 1, 1, 2, 2, 2, 2])[0]
    assert move[0] == 3 and np.isnan(move[1:4]).all() and move[4] == 3
    assert np.isnan(move[5:]).all()  # the horizon runs past the end
    # Doubling prices and the unit leaves every label unchanged.
    a = labels(close)
    scaled = rp.forward_labels(
        np.array(close) * 2.0,
        np.array(close) * 2.0,
        np.array(close) * 2.0,
        np.r_[0.0, np.diff(close)] * 2.0,
        np.full(len(close), 2.0),
        np.ones(len(close), np.int64),
        3,
        1.0,
        2.0,
    )
    for x, y in zip(a[:9], scaled[:9], strict=True):
        assert np.array_equal(x, y, equal_nan=True)
