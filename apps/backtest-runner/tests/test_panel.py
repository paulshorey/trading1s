"""The research panel: scheduled-minute frame, causal features and separate labels."""

from datetime import date

import numpy as np
import pytest
from backtest_runner import panel
from strategy_core import reference_calendar as rc

MINUTE = panel.MINUTE


def scanned_days(product="GC", first=date(2021, 3, 22), last=date(2021, 3, 30), seed=3):
    """Synthetic minute bars on the real schedule, with a roll and a quiet stretch."""
    rng = np.random.default_rng(seed)
    out, price = [], 1700.0
    days = panel._schedule(product, first, last)
    for number, (day, segments) in enumerate(days.items()):
        starts = np.concatenate([np.arange(o, c, MINUTE, dtype=np.int64) for o, c in segments])
        keep = np.ones(len(starts), bool)
        keep[40:55] = False  # fifteen scheduled minutes with no trade
        steps = rng.normal(0, 0.4, len(starts))
        close = np.round((price + np.cumsum(steps)) * 10) / 10
        price = close[-1]
        front = "2021-04" if number < 3 else "2021-06"
        gap = 2.5 if number == 3 else 0.0
        if number == 3:
            close, price = close + gap, price + gap
        bars = {
            "start_ns": starts[keep],
            "open": close[keep] - 0.1,
            "high": close[keep] + 0.2,
            "low": close[keep] - 0.2,
            "close": close[keep],
            "volume": rng.integers(1, 50, keep.sum()).astype(float),
            "seconds": rng.integers(1, 60, keep.sum()),
            "up_volume": rng.integers(0, 25, keep.sum()).astype(float),
            "down_volume": rng.integers(0, 25, keep.sum()).astype(float),
            "rv": rng.random(keep.sum()) * 0.01,
        }
        out.append(
            dict(day=day, segments=segments, front=front, gap=gap, bars=bars, active=starts[keep])
        )
    return out


def available(scanned):
    days = set()
    for item in scanned:
        for opened, closed in item["segments"]:
            days |= {
                str(np.datetime64(int(d), "D"))
                for d in (opened // 86_400_000_000_000, closed // 86_400_000_000_000)
            }
    return dict.fromkeys(days, "available")


def test_the_frame_covers_every_scheduled_minute_and_carries_quiet_prices():
    scanned = scanned_days()
    frame, counts = panel.base_frame("GC", scanned, available(scanned))
    scheduled = sum((c - o) // MINUTE for item in scanned for o, c in item["segments"])
    assert len(frame["end_ns"]) == scheduled and counts["off_grid_minutes"] == 0
    assert np.all(np.diff(frame["end_ns"]) > 0)
    quiet = frame["state"] == 0
    assert quiet.sum() == 15 * len(scanned)
    first = np.flatnonzero(quiet)[0]
    assert frame["close"][first] == frame["close"][first - 1]  # carried, with no volume
    assert frame["volume"][first] == 0 and frame["high"][first] == frame["low"][first]
    # The roll's price gap is removed from the continuous series and starts a new group.
    roll = np.flatnonzero(np.diff(frame["delivery"]) != 0)[0] + 1
    assert frame["group"][roll] != frame["group"][roll - 1]
    assert abs(frame["continuous"][roll] - frame["continuous"][roll - 1]) < 2.0
    assert frame["close"][roll] - frame["continuous"][roll] == pytest.approx(2.5)
    assert counts["unknown_roll_gaps"] == 0


def test_degraded_days_and_silent_segments_are_unknown_not_quiet():
    scanned = scanned_days()
    conditions = available(scanned)
    conditions["2021-03-24"] = "degraded"
    scanned[5]["bars"], scanned[5]["active"] = None, np.empty(0, np.int64)  # no print at all
    frame, _ = panel.base_frame("GC", scanned, conditions)
    utc = (frame["end_ns"] - MINUTE) // 86_400_000_000_000
    degraded = utc == np.datetime64("2021-03-24", "D").astype(np.int64)
    assert degraded.any() and (frame["state"][degraded] == -1).all()
    silent = frame["date"] == int(scanned[5]["day"].strftime("%Y%m%d"))
    assert (frame["state"][silent] == -1).all() and np.isnan(frame["close"][silent]).all()
    assert (frame["group"][frame["state"] < 0] == 0).all()
    inputs, _ = panel.features("GC", frame)
    assert all(np.isnan(v[frame["state"] < 0]).all() for v in inputs.values())


def test_features_at_a_minute_do_not_change_when_later_minutes_do():
    scanned = scanned_days()
    frame, _ = panel.base_frame("GC", scanned, available(scanned))
    inputs, specs = panel.features("GC", frame)
    changed = scanned_days()
    for item in changed[6:]:
        for name in ("open", "high", "low", "close"):
            item["bars"][name] = item["bars"][name] + 30.0
        item["bars"]["volume"] = item["bars"]["volume"] * 5
    other, _ = panel.base_frame("GC", changed, available(changed))
    later, _ = panel.features("GC", other)
    before = frame["date"] < int(changed[6]["day"].strftime("%Y%m%d"))
    for name, values in inputs.items():
        assert np.array_equal(values[before], later[name][before], equal_nan=True), name
    assert {s["name"] for s in specs} == set(inputs)
    assert all(s["unit"] for s in specs)


def test_features_ignore_the_price_and_size_scale():
    scanned = scanned_days()
    frame, _ = panel.base_frame("GC", scanned, available(scanned))
    inputs, _ = panel.features("GC", frame)
    scaled = scanned_days()
    for item in scaled:
        for name in ("volume", "up_volume", "down_volume"):
            item["bars"][name] = item["bars"][name] * 3
    other, _ = panel.base_frame("GC", scaled, available(scaled))
    sized, _ = panel.features("GC", other)
    for name, values in inputs.items():
        assert np.allclose(values, sized[name], equal_nan=True, atol=1e-5), name
    # Labels are separate arrays and share no name with a feature.
    outcomes, label_specs, _ = panel.labels(frame)
    assert not set(outcomes) & set(inputs)
    assert {s["name"] for s in label_specs} == set(outcomes)
    assert np.nanstd(outcomes["fwd_15"]) > 0
    last = frame["group"] != np.r_[frame["group"][15:], np.zeros(15, np.int64)]
    assert np.isnan(outcomes["fwd_15"][last]).all()  # nothing crosses a group


def test_an_unmeasured_roll_gap_reaches_no_input_and_no_label():
    def made(level):
        scanned = scanned_days()
        scanned[3]["gap"] = float("nan")  # the roll's price gap could not be measured
        for item in scanned[3:]:
            for name in ("open", "high", "low", "close"):
                item["bars"][name] = item["bars"][name] + level
        frame, counts = panel.base_frame("GC", scanned, available(scanned))
        return frame, counts, panel.features("GC", frame)[0], panel.labels(frame)[0]

    frame, counts, inputs, outcomes = made(40.0)
    _, _, other, later = made(90.0)
    assert counts["unknown_roll_gaps"] == 1
    # The new contract's price level differs between the two and nothing may show it.
    for name, values in inputs.items():
        assert np.allclose(values, other[name], equal_nan=True, atol=1e-3), name
    for name, values in outcomes.items():
        assert np.allclose(values, later[name], equal_nan=True, atol=1e-3), name
    rolled = frame["date"] == int(scanned_days()[3]["day"].strftime("%Y%m%d"))
    for name in ("mom_d1", "prev_high", "prev_low"):
        assert np.isnan(inputs[name][rolled]).all(), name
    first = np.flatnonzero(rolled)[0]
    assert np.isnan(inputs["rsi_1"][first : first + 13]).all()
    assert np.isnan(inputs["range_pos_60"][first : first + 59]).all()
    assert not np.isnan(inputs["range_pos_60"][first + 59 : first + 70]).all()


def test_the_change_from_the_open_starts_at_the_first_price_of_the_date():
    scanned = scanned_days()
    frame, _ = panel.base_frame("GC", scanned, available(scanned))
    inputs, _ = panel.features("GC", frame)
    first = np.flatnonzero(frame["date"] == frame["date"][-1])[0]
    # The synthetic first minute opens 0.1 under its close.
    assert frame["close"][first] - frame["open"][first] == pytest.approx(0.1)
    assert inputs["from_open"][first] > 0


def test_a_panel_is_built_only_inside_one_research_period(tmp_path):
    with pytest.raises(ValueError, match="leaves it"):
        panel.build("GC", "development", date(2022, 12, 1), date(2023, 1, 31), tmp_path)
    with pytest.raises(ValueError, match="holdout"):
        panel.build("GC", "confirmation", end=date(2026, 9, 1), out=tmp_path)
    with pytest.raises(ValueError, match="purpose"):
        panel.build("GC", "confirmation", date(2023, 1, 3), date(2023, 1, 4), tmp_path)
    assert not any(tmp_path.iterdir())
    assert date(2010, 6, 7) == rc.FIRST
