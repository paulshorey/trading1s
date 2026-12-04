"""The research panel: scheduled-minute frame, causal features and separate labels."""

import json
import os
import sys
from datetime import date

import numpy as np
import pytest
from backtest_runner import bar_cli, panel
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


def pivots(value, scale, precision=10.0, observed=None, chunk=1 << 18):
    from strategy_core import research_panel as kernels

    ends = (np.arange(len(value)) + 1) * MINUTE
    observed = np.ones(len(value), bool) if observed is None else observed
    found = kernels.close_pivots(value, observed, scale, ends, precision, chunk)
    return found, ends


def test_a_pivot_is_confirmed_by_a_full_reversal_and_known_only_from_then():
    from strategy_core import research_panel as kernels

    value = np.array([0.0, 1.0, 2.0, 3.0, 2.4, 1.9, 1.5, 2.2, 3.0, 4.0, 3.5, 2.9, 3.6, 4.6, 5.0])
    # The threshold is the scale of the row before the extreme, frozen with it: a large
    # scale on the high's own row (3) or on the row that confirms the next high (11)
    # changes nothing.
    scale = np.ones(len(value))
    scale[[3, 11]] = 10.0
    (high, low), ends = pivots(value, scale)
    known = lambda r: r[r["extreme_ns"] >= 0]  # noqa: E731
    # The high of 3 is confirmed by 1.9, the first close a whole threshold below it (2.4 is
    # not), and the low of 1.5 by 3.0. Before the first confirmation both extremes are
    # tracked, so the low of 1.0 is confirmed by 2.0. Each is known from the end of its
    # confirming minute, and the first of each side has nothing to be compared with.
    assert known(high)["level"].tolist() == [3.0, 4.0]
    assert known(high)["extreme_ns"].tolist() == [ends[3], ends[9]]
    assert known(high)["confirmed_ns"].tolist() == [ends[5], ends[11]]
    assert known(low)["level"].tolist() == [1.0, 1.5, 2.9]
    assert known(low)["confirmed_ns"].tolist() == [ends[2], ends[8], ends[13]]
    assert known(high)["classification"].tolist() == [2, 1]
    top, _, trend, leg = kernels.pivot_state(high, low, ends)
    assert np.isnan(top["level"][4]) and top["level"][5] == 3.0  # not before confirmation
    # The higher high of 4.0, confirmed at row 11, with the higher low of 1.5 is an uptrend.
    assert np.isnan(trend[:11]).all() and (trend[11:] == 1.0).all()
    assert leg[2] == 1.0 and leg[5] == -1.0 and leg[8] == 1.0 and leg[11] == -1.0
    # A missing value ends the segment: nothing after it is compared with what came before.
    broken = value.copy()
    broken[12] = np.nan
    (high, low), _ = pivots(broken, np.ones(len(value)))
    _, _, trend, leg = kernels.pivot_state(high, low, ends)
    assert np.isnan(trend[12:]).all() and np.isnan(leg[12])


def test_a_reversal_of_exactly_one_tick_confirms_in_any_price_unit():
    # 100.1 - 100.0 is a little under 0.1 in binary floating point. In fixed point it is
    # exactly one tick, as in tenths, so the high is confirmed in both units.
    value = np.array([99.9, 100.0, 100.1, 100.0, 100.1])
    tick = np.full(len(value), 0.1)
    for unit in (1.0, 10.0, 0.25):
        (high, _), ends = pivots(value * unit, tick * unit, precision=1e9 / unit)
        confirmed = high[high["extreme_ns"] >= 0]
        assert confirmed["extreme_ns"].tolist() == [ends[2]], unit
        assert confirmed["confirmed_ns"].tolist() == [ends[3]], unit
        assert confirmed["level"][0] == pytest.approx(100.1 * unit)


def test_a_one_tick_reversal_and_retest_against_the_panel_atr_hold_in_any_price_unit():
    # Candles of exactly one tick: 100.2 - 100.1 is a little over 0.1 in binary floating
    # point, so an ATR taken from raw prices would sit above one tick and miss the reversal.
    # The prices are also shifted by a roll offset that is not exact in binary.
    close = np.array([100.1] * 16 + [100.2, 100.1, 100.2, 100.1, 100.2, 100.1])
    top, bottom = np.full(len(close), 100.2), np.full(len(close), 100.1)
    offset = 0.1 + 0.2  # 0.30000000000000004
    ends = (np.arange(len(close), dtype=np.int64) + 1) * MINUTE
    found = []
    for unit in (1.0, 10.0, 0.25):
        adjusted = [(x - offset) * unit for x in (close, top, bottom)]
        fixed, scale, high, low = panel.price_pivots(
            adjusted[0],
            adjusted[0],
            adjusted[1],
            adjusted[2],
            np.full(len(close), 0.1 * unit),
            np.zeros(len(close), np.int64),
            np.ones(len(close), bool),
            ends,
            1,
        )
        tick = np.rint(0.1 * unit * panel.PX)
        # Integral true ranges; Wilder's seed leaves ULPs that the detector snaps away.
        assert np.allclose(scale[np.isfinite(scale)], tick, rtol=1e-14, atol=0), unit
        highs, lows = high[high["extreme_ns"] >= 0], low[low["extreme_ns"] >= 0]
        found.append((highs["confirmed_ns"].tolist(), lows["confirmed_ns"].tolist()))
        # The latest low is retested at exactly its level: neither above nor below it.
        assert fixed[-1] - lows["level"][-1] == 0, unit
    assert found[0][0] == [ends[17], ends[19], ends[21]]
    assert found[0] == found[1] == found[2]


def test_pivots_do_not_depend_on_how_rows_are_chunked():
    rng = np.random.default_rng(5)
    value = np.round(np.cumsum(rng.normal(0, 1, 5000)), 1)
    value[1200:1210] = np.nan
    scale = np.full(len(value), 2.0)
    observed = rng.random(len(value)) < 0.9
    whole, _ = pivots(value, scale, 10.0, observed)
    pieces, _ = pivots(value, scale, 10.0, observed, chunk=333)
    for a, b in zip(whole, pieces, strict=True):
        assert len(a) == len(b) > 20
        for field in a.dtype.names:
            assert np.array_equal(a[field], b[field], equal_nan=True), field


def test_the_panel_publishes_pivots_and_their_structure():
    scanned = scanned_days()
    frame, _ = panel.base_frame("GC", scanned, available(scanned))
    inputs, specs = panel.features("GC", frame)
    units = {s["name"]: s["unit"] for s in specs}
    for w in panel.PIVOT_FRAMES:
        for field in ("trend", "agree", "leg"):
            name = f"pivot_{field}_{w}"
            assert set(np.unique(inputs[name][np.isfinite(inputs[name])])) <= {-1, 0, 1}
            assert units[name] == "ratio"
        assert units[f"pivot_breach_{w}"] == "flag" and units[f"pivot_high_{w}"] == "atr"
    assert np.isfinite(inputs["pivot_trend_15"]).mean() > 0.9  # quiet minutes do not break it
    assert np.isfinite(inputs["rsi_pivot_trend_60"]).mean() > 0.4
    # A breach is defined only inside a trend, against the level that supports it, and a
    # level is compared only with a printed close.
    trend, breach = inputs["pivot_trend_15"], inputs["pivot_breach_15"]
    assert np.isnan(breach[~np.isin(trend, (-1, 1))]).all()
    up = (trend == 1) & (breach == 1)
    assert up.any() and (inputs["pivot_low_15"][up] < 0).all()
    quiet = frame["state"] == 0
    for name in ("pivot_high_15", "pivot_low_15", "pivot_breach_15"):
        assert np.isnan(inputs[name][quiet]).all(), name
    assert np.isfinite(inputs["pivot_trend_15"][quiet]).any()
    # Each drawn pivot is a printed close of its own contract, confirmed after it was made.
    records = frame["pivot_records"]["price_15"]
    rows = np.searchsorted(frame["end_ns"], records["extreme_ns"])
    assert np.array_equal(records["price"], frame["close"][rows])
    assert (frame["state"][rows] == 1).all()
    assert (records["confirmed_ns"] > records["extreme_ns"]).all()
    assert set(np.unique(records["side"])) == {-1, 1}


def test_pivot_structure_after_a_gap_does_not_remember_prices_before_it():
    def made(level):
        scanned = scanned_days(last=date(2021, 4, 6))
        conditions = available(scanned)
        conditions["2021-03-26"] = "degraded"  # unknown minutes break every series
        for item in scanned[:4]:
            for name in ("open", "high", "low", "close"):
                item["bars"][name] = item["bars"][name] * level
        frame, _ = panel.base_frame("GC", scanned, conditions)
        return frame, panel.features("GC", frame)[0]

    frame, inputs = made(1.0)
    _, other = made(1.3)
    gap = np.flatnonzero(frame["state"] < 0)
    after = frame["end_ns"] > frame["end_ns"][gap[-1]] + 2 * 1440 * MINUTE  # after warm-up
    for w in (15, 60):
        for field in ("pivot_trend", "rsi_pivot_trend", "pivot_leg", "pivot_high"):
            name = f"{field}_{w}"
            assert np.isfinite(inputs[name][after]).any(), name
            assert np.allclose(inputs[name][after], other[name][after], equal_nan=True), name


def test_publishing_never_moves_a_published_panel(tmp_path, monkeypatch):
    folder = tmp_path / "GC-development-abc"

    def staged(text, n):
        partial = tmp_path / f".partial-{folder.name}-{panel.os.getpid()}-cafe000{n}"
        partial.mkdir()
        manifest = dict(panel_id="abc", text=text)
        (partial / "manifest.json").write_text(panel.json.dumps(manifest))
        return partial

    first = staged("first", 0)
    assert panel._publish(first, folder, "abc")["text"] == "first" and not first.exists()
    # A second build of the same identity is discarded and told what was published.
    again = staged("second", 1)
    assert panel._publish(again, folder, "abc")["text"] == "first" and not again.exists()
    assert panel.json.loads((folder / "manifest.json").read_text())["text"] == "first"
    assert panel._published(folder, "abc")["folder"] == str(folder)
    # A folder of that name without a complete panel of the identity is an error.
    broken = tmp_path / "GC-development-def"
    broken.mkdir()
    for content in (None, "{", panel.json.dumps(dict(panel_id="other"))):
        if content is not None:
            (broken / "manifest.json").write_text(content)
        late = staged("late", 2)
        with pytest.raises(RuntimeError, match="no complete panel"):
            panel._publish(late, broken, "def")
        panel.shutil.rmtree(late)
    dead = tmp_path / f".partial-{folder.name}-999999999-deadbeef"
    alive = tmp_path / f".partial-{folder.name}-{panel.os.getpid()}-cafe0002"
    dead.mkdir()
    alive.mkdir()
    monkeypatch.setattr(panel, "_alive", lambda pid: pid != 999999999)
    panel._clear_stale(folder)
    assert not dead.exists() and alive.exists()
    # A panel built before pivots existed has none to draw.
    older = panel.Panel.__new__(panel.Panel)
    older.folder = folder
    assert len(older.pivots("price_15")) == 0 and older.pivots("price_15").dtype == panel.PIVOT


def test_peer_columns_written_in_place_by_an_older_writer_are_rewritten_once(tmp_path):
    es, nq = peered(tmp_path, "ES", 0), peered(tmp_path, "NQ", 100)
    # An older writer overwrote the columns in place and stopped half way: the manifest
    # names NQ's panel, one column holds another panel's values.
    manifest = panel.json.loads((es / "manifest.json").read_text())
    for h in (5, 15, 60):
        np.save(es / "features" / f"peer_nq_mom_{h}.npy", np.full(3, 100.0 + h, np.float32))
        manifest["features"].append(dict(name=f"peer_nq_mom_{h}", unit="atr", description="x"))
    np.save(es / "features" / "peer_nq_mom_5.npy", np.full(3, 999.0, np.float32))
    manifest["peers"] = {"NQ": nq.name}
    (es / "manifest.json").write_text(panel.json.dumps(manifest))
    assert panel.add_peers([es, nq])["ES"] == [f"peer_nq_mom_{h}" for h in (5, 15, 60)]
    fixed = panel.Panel(es)
    for h in (5, 15, 60):
        assert fixed.feature(f"peer_nq_mom_{h}").tolist() == [100.0 + h] * 3
    assert panel.add_peers([es, nq])["ES"] == []


def peered(root, product, mom):
    folder = root / f"{product}-development-{product.lower()}{int(mom)}"
    (folder / "base").mkdir(parents=True)
    (folder / "features").mkdir()
    np.save(folder / "base" / "end_ns.npy", np.arange(1, 4, dtype=np.int64) * MINUTE)
    features = []
    for h in (5, 15, 60):
        np.save(folder / "features" / f"mom_{h}.npy", np.full(3, mom + h, np.float32))
        features.append(dict(name=f"mom_{h}", unit="atr", description="change"))
    manifest = dict(panel_id=folder.name, product=product, features=features, labels=[])
    (folder / "manifest.json").write_text(panel.json.dumps(manifest))
    return folder


def test_peer_columns_change_together_with_their_recorded_source(tmp_path, monkeypatch):
    es, nq, zn = peered(tmp_path, "ES", 0), peered(tmp_path, "NQ", 100), peered(tmp_path, "ZN", 200)
    panel.add_peers([es, nq, zn])
    first = panel.Panel(es)
    assert first.manifest["peers"] == {"NQ": nq.name, "ZN": zn.name}
    assert first.feature("peer_nq_mom_15").tolist() == [115.0] * 3
    # NQ is rebuilt. Writing its peer columns fails half way: nothing a reader sees changes.
    newer = peered(tmp_path, "NQ", 300)
    real = np.save
    calls = []

    def failing(path, values):
        calls.append(path)
        if len(calls) == 2:
            raise OSError("disk full")
        real(path, values)

    monkeypatch.setattr(panel.np, "save", failing)
    with pytest.raises(OSError):
        panel.add_peers([es, newer])
    monkeypatch.setattr(panel.np, "save", real)
    reread = panel.Panel(es)
    assert reread.manifest == first.manifest
    assert not list(es.glob(".peers-*"))  # the failed attempt's staged columns are gone
    assert reread.feature("peer_nq_mom_5").tolist() == [105.0] * 3
    # The retry with ES and NQ only replaces NQ's peers and keeps ZN's, with their sources.
    panel.add_peers([es, newer])
    after = panel.Panel(es)
    assert after.manifest["peers"] == {"NQ": newer.name, "ZN": zn.name}
    assert after.feature("peer_nq_mom_5").tolist() == [305.0] * 3
    assert after.feature("peer_zn_mom_60").tolist() == [260.0] * 3
    # A reader that opened the manifest before the update still reads its own columns.
    assert first.feature("peer_nq_mom_60").tolist() == [160.0] * 3
    # A rerun with the same panels writes nothing.
    assert panel.add_peers([es, newer, zn])["ES"] == []
    assert len(list(es.glob("peers-*"))) == 2
    # The publishing rename fails after the columns are in place: readers see the old
    # manifest, and the next writer removes the unpublished generation and its manifest.
    real_replace = panel.os.replace

    def stopped(*args):
        raise OSError("stopped")

    monkeypatch.setattr(panel.os, "replace", stopped)
    with pytest.raises(OSError):
        panel.add_peers([es, peered(tmp_path, "NQ", 350)])
    monkeypatch.setattr(panel.os, "replace", real_replace)
    assert panel.Panel(es).manifest == after.manifest
    assert len(list(es.glob("peers-*"))) == 3 and list(es.glob(".manifest.*"))
    # Removing that generation fails once: the marker stays, so the next writer finishes.
    real_rmtree = panel.shutil.rmtree

    def refused(path, **options):
        raise PermissionError("busy")

    monkeypatch.setattr(panel.shutil, "rmtree", refused)
    with pytest.raises(PermissionError):
        panel.add_peers([es, newer])
    monkeypatch.setattr(panel.shutil, "rmtree", real_rmtree)
    assert len(list(es.glob("peers-*"))) == 3 and list(es.glob(".manifest.*"))
    # Two complete refreshes replace every peer, twice. A reader of the first manifest
    # still reads a column it never opened: a published generation is never removed.
    for mom in (400, 600):
        panel.add_peers([es, peered(tmp_path, "NQ", mom), peered(tmp_path, "ZN", mom + 100)])
    assert not list(es.glob(".manifest.*")) and len(list(es.glob("peers-*"))) == 4
    assert panel.Panel(es).feature("peer_zn_mom_5").tolist() == [705.0] * 3
    assert first.feature("peer_zn_mom_15").tolist() == [215.0] * 3
    assert after.feature("peer_nq_mom_15").tolist() == [315.0] * 3
    names = [f["name"] for f in after.manifest["features"]]
    assert len(names) == len(set(names)) == 3 + 6
    with pytest.raises(ValueError, match="one folder"):
        panel.add_peers([es, peered(tmp_path / "other", "NQ", 1)])


def test_the_panel_command_leaves_the_panels_it_reports_as_the_latest(tmp_path, monkeypatch):
    """Full, then shorter, then full again: the third command returns the full panel
    already published, and the next study must read it, not the shorter one."""

    def publish(name, at):
        folder = tmp_path / f"ES-development-{name}"
        folder.mkdir()
        manifest = dict(panel_id=name, product="ES", features=[], labels=[])
        (folder / "manifest.json").write_text(json.dumps(manifest))
        os.utime(folder / "manifest.json", (at, at))
        return manifest | dict(folder=str(folder), rows=0, clearing_dates=0, rolls=[])

    full = publish("full", 1_000)
    publish("short", 2_000)
    assert panel.latest("ES", root=tmp_path).manifest["panel_id"] == "short"
    monkeypatch.setattr(panel, "build", lambda *args: full)
    monkeypatch.setattr(panel, "add_peers", lambda folders: None)
    monkeypatch.setattr(sys, "argv", ["research", "panel", "ES", "--out", str(tmp_path)])
    bar_cli.main()
    assert panel.latest("ES", root=tmp_path).manifest["panel_id"] == "full"
    # Asked again, the panel is already the latest and is left as an open reader knows it.
    stamp = (tmp_path / "ES-development-full" / "manifest.json").stat().st_mtime_ns
    bar_cli.main()
    assert (tmp_path / "ES-development-full" / "manifest.json").stat().st_mtime_ns == stamp
