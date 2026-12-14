"""Tests for fast causal pivots service, API route, URL codecs, and inspect Markdown."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import numpy as np
import pytest
from backtest_runner import (
    second_annotations,
    second_data,
    second_inspect,
    second_pivots,
    second_urls,
)
from backtest_runner.feature_archive import fingerprint
from backtest_runner.json_server import Conflict
from backtest_runner.second_archive import FORMAT
from backtest_runner.session_pilot import digest
from strategy_core.market import PX, SECOND
from strategy_core.native_pivots import RECORD


def _build_multi_day_store(tmp_path):
    """Build a 5-day store spanning a contract roll with enough seconds for 15m/900s ATR warmup."""
    root = tmp_path / "seconds"
    tick = int(0.1 * PX)
    days_spec = [
        (
            "2021-11-18",
            datetime(2021, 11, 18, 14, 0, tzinfo=UTC),
            15_000,
            "active",
            "GCZ1",
            "2021-12",
            1800.0,
        ),
        (
            "2021-11-19",
            datetime(2021, 11, 19, 14, 0, tzinfo=UTC),
            15_000,
            "active",
            "GCZ1",
            "2021-12",
            1802.0,
        ),
        (
            "2021-11-22",
            datetime(2021, 11, 22, 14, 0, tzinfo=UTC),
            1_200,
            "pre_roll",
            "GCZ1",
            "2021-12",
            1804.0,
        ),
        (
            "2021-11-23",
            datetime(2021, 11, 23, 14, 0, tzinfo=UTC),
            1_200,
            "post_roll",
            "GCG2",
            "2022-02",
            1855.0,
        ),
        (
            "2021-11-24",
            datetime(2021, 11, 24, 14, 0, tzinfo=UTC),
            15_000,
            "active",
            "GCG2",
            "2022-02",
            1858.0,
        ),
    ]
    days = {}
    starts = {}
    ordinal = 1
    for day, dt_start, n, status, symbol, delivery, base_px in days_spec:
        start_s = int(dt_start.timestamp())
        starts[day] = start_s
        folder = root / "GC" / day
        folder.mkdir(parents=True)
        t = np.arange(n, dtype=np.float64)
        wave = 1.5 * np.sin(2.0 * np.pi * t / 600.0) + 6.0 * np.sin(2.0 * np.pi * t / 3600.0)
        close_px = np.rint((base_px + wave) * (PX / tick)).astype(np.int64) * tick
        raw = np.zeros((n, 6), dtype=np.int64)
        raw[:, 0] = np.r_[close_px[0], close_px[:-1]]
        raw[:, 3] = close_px
        raw[:, 1] = np.maximum(raw[:, 0], raw[:, 3]) + 2 * tick
        raw[:, 2] = np.minimum(raw[:, 0], raw[:, 3]) - 2 * tick
        raw[:, 4] = 8
        raw[:, 5] = 0
        candle_1m = raw.copy()
        rsi_60 = (
            50.0 + 22.0 * np.sin(2.0 * np.pi * t / 3200.0) + 4.0 * np.cos(2.0 * np.pi * t / 480.0)
        )
        mom_60 = 2.4 * np.sin(2.0 * np.pi * t / 3200.0) + 0.4 * np.cos(2.0 * np.pi * t / 480.0)
        rsi_15 = 50.0 + 18.0 * np.sin(2.0 * np.pi * t / 1800.0)
        rows_path = folder / "rows.npz"
        np.savez(
            rows_path,
            raw=raw,
            candle_1m=candle_1m,
            rsi_15=rsi_15,
            rsi_60=rsi_60,
            mom_60=mom_60,
        )
        piv_path = folder / "pivots.npz"
        sidecar_hi = (
            np.array(
                [
                    (
                        (start_s + 2400) * SECOND,
                        (start_s + 1800) * SECOND,
                        (start_s + 2400) * SECOND,
                        base_px + 6.0,
                        1.5,
                        1,
                    )
                ],
                dtype=RECORD,
            )
            if status == "active"
            else np.empty(0, dtype=RECORD)
        )
        empty = np.empty(0, dtype=RECORD)
        np.savez(
            piv_path,
            price_high_15=sidecar_hi,
            price_low_15=empty,
            rsi_high_15=empty,
            rsi_low_15=empty,
        )
        days[day] = dict(
            day=day,
            id=day,
            rows_sha=digest(rows_path),
            pivots_sha=digest(piv_path),
            segments=[[start_s * SECOND, (start_s + n) * SECOND]],
            first=ordinal,
            symbol=symbol,
            delivery=delivery,
            status=status,
            reason="retain",
            previous="GCZ1" if delivery == "2022-02" else None,
            pending="GCG2" if status == "pre_roll" else None,
            first_other_opens={},
            tick=tick,
            warmed=[],
        )
        ordinal += n

    features = {
        "rsi_15": dict(unit="index", description="15m RSI", readiness="15 closes"),
        "rsi_60": dict(unit="index", description="60m RSI", readiness="15 closes"),
        "mom_60": dict(unit="atr", description="60m momentum", readiness="Valid endpoints"),
    }
    seal = dict(
        format=FORMAT,
        product="GC",
        edition=second_data.calendar_edition(),
        days=days,
        features=features,
    )
    pin = fingerprint(seal)
    (root / "GC" / (pin + ".json")).write_text(json.dumps(seal))
    (root / "GC" / "current").write_text(pin)
    return root, {"GC": pin}, starts


def test_sidecar_delegation_backward_compatible(tmp_path):
    second_pivots.clear_cache()
    root, pins, starts = _build_multi_day_store(tmp_path)
    day2 = starts["2021-11-19"]
    resp = second_data.route(
        "pivots",
        {
            "product": ["GC"],
            "start": [str(day2)],
            "end": [str(day2 + 15_000)],
            "frame": ["15"],
            "series": ["price"],
            "pins": [json.dumps(pins)],
        },
        root=root,
    )
    assert resp["source"] == "sidecar"
    assert resp["sensitivity"] == 1.0
    assert resp["available"] is True
    assert resp["provisional"] is None
    assert len(resp["pivots"]) == 1
    assert resp["pivots"][0]["confirmed_t"] == day2 + 2400


def test_fast_price_and_raw_derived_pivots_api_and_causality(tmp_path):
    second_pivots.clear_cache()
    root, pins, starts = _build_multi_day_store(tmp_path)
    day2 = starts["2021-11-19"]

    # Fast price pivots (0.5x) on Day 2 use Day 1 of GCZ1 for warmup -> ready immediately on Day 2!
    fast_px = second_data.route(
        "pivots",
        {
            "product": ["GC"],
            "start": [str(day2)],
            "end": [str(day2 + 10_000)],
            "frame": ["15"],
            "series": ["price"],
            "sensitivity": ["0.5"],
            "pins": [json.dumps(pins)],
        },
        root=root,
    )
    assert fast_px["source"] == "computed"
    assert fast_px["available"] is True
    assert fast_px["sensitivity"] == 0.5
    assert len(fast_px["pivots"]) >= 2
    assert all(day2 < p["confirmed_t"] <= day2 + 10_000 for p in fast_px["pivots"])
    assert fast_px["provisional"] is not None
    assert 0.0 <= fast_px["provisional"]["progress"] <= 1.0
    assert fast_px["provisional"]["extreme_t"] <= day2 + 10_000
    assert fast_px["provisional"]["asof_t"] == day2 + 10_000
    assert 0 < len(fast_px["trend"]["t"]) < 10_000

    # Causal check: an earlier end cutoff on the same cached day must NOT see later bars.
    earlier = second_data.route(
        "pivots",
        {
            "product": ["GC"],
            "start": [str(day2)],
            "end": [str(day2 + 5_000)],
            "frame": ["15"],
            "series": ["price"],
            "sensitivity": ["0.5"],
            "pins": [json.dumps(pins)],
        },
        root=root,
    )
    assert all(p["confirmed_t"] <= day2 + 5_000 for p in earlier["pivots"])
    if earlier["provisional"] is not None:
        assert earlier["provisional"]["extreme_t"] <= day2 + 5_000
        assert earlier["provisional"]["asof_t"] == day2 + 5_000

    # Raw rsi_60 and mom_60 derivative pivots.
    for series_name in ("rsi_60", "mom_60"):
        derived = second_data.route(
            "pivots",
            {
                "product": ["GC"],
                "start": [str(day2)],
                "end": [str(day2 + 12_000)],
                "series": [series_name],
                "sensitivity": ["0.35"],
                "pins": [json.dumps(pins)],
            },
            root=root,
        )
        assert derived["source"] == "computed"
        assert derived["series"] == series_name
        assert derived["sensitivity"] == 0.35
        assert derived["available"] is True
        assert len(derived["pivots"]) >= 2
        assert derived["provisional"] is not None
        assert 0.0 <= derived["provisional"]["progress"] <= 1.0
        assert 0 < len(derived["trend"]["t"]) < 15_000
        assert any(v in (-1, 0, 1) for v in derived["trend"]["v"])

    # Invalid sensitivity / series rejected cleanly.
    with pytest.raises(ValueError, match="Pivot sensitivity"):
        second_data.route(
            "pivots",
            {
                "product": ["GC"],
                "start": [str(day2)],
                "end": [str(day2 + 1000)],
                "series": ["price"],
                "sensitivity": ["0.6"],
                "pins": [json.dumps(pins)],
            },
            root=root,
        )
    with pytest.raises(ValueError, match="Choose price, rsi, rsi_60, or mom_60"):
        second_data.route(
            "pivots",
            {
                "product": ["GC"],
                "start": [str(day2)],
                "end": [str(day2 + 1000)],
                "series": ["bogus"],
                "pins": [json.dumps(pins)],
            },
            root=root,
        )


def test_delivery_roll_boundary_isolation(tmp_path):
    second_pivots.clear_cache()
    root, pins, starts = _build_multi_day_store(tmp_path)
    day2 = starts["2021-11-19"]
    day3 = starts["2021-11-22"]  # pre_roll
    day5 = starts["2021-11-24"]  # active GCG2 after +50 roll jump

    # Query across GCZ1 -> pre_roll -> post_roll -> GCG2.
    span = second_data.route(
        "pivots",
        {
            "product": ["GC"],
            "start": [str(day2)],
            "end": [str(day5 + 15_000)],
            "frame": ["15"],
            "series": ["price"],
            "sensitivity": ["0.5"],
            "pins": [json.dumps(pins)],
        },
        root=root,
    )
    assert span["available"] is True
    # No pivot may ever cross the roll boundary (GCZ1 extreme confirmed on GCG2 or vice versa).
    for p in span["pivots"]:
        if p["symbol"] == "GCZ1":
            assert p["extreme_t"] <= day2 + 15_000
            assert p["confirmed_t"] <= day2 + 15_000
        elif p["symbol"] == "GCG2":
            assert p["extreme_t"] >= day5
            assert p["confirmed_t"] >= day5
        else:
            pytest.fail(f"Unexpected non-active pivot symbol: {p}")
    # GCG2 starts fresh on Day 5 (no borrowed warmup from GCZ1), so first GCG2 confirmation
    # cannot occur before 14 * 900s = 12,600s into Day 5.
    g2_pivots = [p for p in span["pivots"] if p["symbol"] == "GCG2"]
    assert all(p["confirmed_t"] >= day5 + 12_600 for p in g2_pivots)

    # Trend must contain None gaps during the roll exclusion days.
    roll_vals = [
        v
        for t_val, v in zip(span["trend"]["t"], span["trend"]["v"], strict=True)
        if day3 < t_val <= day5
    ]
    assert roll_vals and all(v is None for v in roll_vals)

    # Ending inside a roll exclusion day must NOT emit a stale provisional pivot from GCZ1.
    at_roll = second_data.route(
        "pivots",
        {
            "product": ["GC"],
            "start": [str(day2)],
            "end": [str(day3 + 600)],
            "frame": ["15"],
            "series": ["price"],
            "sensitivity": ["0.5"],
            "pins": [json.dumps(pins)],
        },
        root=root,
    )
    assert at_roll["provisional"] is None


def test_url_pvs_and_dpv_roundtrip():
    pins = {"GC": "b" * 64}
    url = second_urls.build_explorer_url(
        product="GC",
        start=1637589600,
        end=1637593200,
        columns=["rsi_60", "mom_60"],
        pivots=15,
        pivot_sensitivity=0.35,
        derived_pivots="rsi_60",
        pins=pins,
    )
    assert "pv=15" in url
    assert "pvs=0.35" in url
    assert "dpv=rsi_60" in url
    parsed = second_urls.parse_explorer_url(url)
    assert parsed["pivots"] == 15
    assert parsed["pivot_sensitivity"] == 0.35
    assert parsed["derived_pivots"] == "rsi_60"

    # Standard 1.0 sensitivity omits pvs for URL cleanliness.
    std_url = second_urls.build_explorer_url(
        product="GC",
        start=1637589600,
        end=1637593200,
        pivots=15,
        pivot_sensitivity=1.0,
        derived_pivots="mom_60",
    )
    assert "pvs=" not in std_url
    assert "dpv=mom_60" in std_url
    assert second_urls.parse_explorer_url(std_url)["derived_pivots"] == "mom_60"

    with pytest.raises(ValueError, match="Pivot sensitivity"):
        second_urls.build_explorer_url(
            product="GC", start=1637589600, end=1637593200, pivot_sensitivity=0.4
        )
    with pytest.raises(ValueError, match="Derived pivot series"):
        second_urls.build_explorer_url(
            product="GC", start=1637589600, end=1637593200, derived_pivots="rsi_15"
        )


def test_second_inspect_includes_fast_and_derived_pivots_markdown(tmp_path):
    second_pivots.clear_cache()
    root, pins, starts = _build_multi_day_store(tmp_path)
    day2 = starts["2021-11-19"]

    report = second_data.route(
        "inspect",
        {
            "product": ["GC"],
            "start": [str(day2)],
            "end": [str(day2 + 12_000)],
            "columns": ["rsi_60", "mom_60"],
            "pv": ["15"],
            "pvs": ["0.5"],
            "dpv": ["rsi_60"],
            "pins": [json.dumps(pins)],
        },
        root=root,
    )
    assert report["meta"]["pivots"] == 15
    assert report["meta"]["pivot_sensitivity"] == 0.5
    assert report["meta"]["derived_pivots"] == "rsi_60"
    assert "pvs=0.5" in report["meta"]["explorer_url"]
    assert "dpv=rsi_60" in report["meta"]["explorer_url"]

    assert report["pivots"] is not None
    assert report["pivots"]["price"]["sensitivity"] == 0.5
    assert len(report["pivots"]["price"]["pivots"]) >= 2
    assert report["pivots"]["price"]["provisional"] is not None
    assert report["pivots"]["rsi_60"]["sensitivity"] == 0.5
    assert len(report["pivots"]["rsi_60"]["pivots"]) >= 2
    assert report["pivots"]["rsi_60"]["provisional"] is not None

    md = report["markdown"]
    assert "### Causal Pivots" in md
    assert "**Price (15m, 0.5×):**" in md
    assert "**`rsi_60` (raw, 0.5×):**" in md
    assert "developing " in md
    assert "% max rev to confirm" in md
    assert "; rem `" in md

    # Also test direct Python inspect_window call without pv (only dpv).
    direct = second_inspect.inspect_window(
        root,
        "GC",
        day2,
        day2 + 12_000,
        ["mom_60"],
        pins=pins,
        pivot_sensitivity=0.25,
        derived_pivots="mom_60",
        include_events=False,
    )
    assert list(direct["pivots"].keys()) == ["mom_60"]
    direct_md = second_inspect.format_inspect_markdown(direct)
    assert "**`mom_60` (raw, 0.25×):**" in direct_md
    assert "% max rev to confirm" in direct_md


def _build_custom_store(
    tmp_path,
    *,
    product: str,
    tick: int,
    day_specs: list[tuple],
    sidecar_builder=None,
):
    """Build a synthetic multi-day one-second store for targeted regression fixtures."""
    root = tmp_path / f"seconds_{product}"
    days = {}
    starts = {}
    ordinal = 1
    for day, dt_start, raw, rsi_60, mom_60, status, symbol, delivery in day_specs:
        n = len(raw)
        start_s = int(dt_start.timestamp())
        starts[day] = start_s
        folder = root / product / day
        folder.mkdir(parents=True)
        rows_path = folder / "rows.npz"
        np.savez(
            rows_path,
            raw=raw,
            candle_1m=raw.copy(),
            rsi_15=rsi_60.copy(),
            rsi_60=rsi_60,
            mom_60=mom_60,
        )
        piv_path = folder / "pivots.npz"
        empty = np.empty(0, dtype=RECORD)
        if sidecar_builder is not None:
            sidecar_map = sidecar_builder(day, start_s, n, status)
        else:
            sidecar_map = {
                "price_high_15": empty,
                "price_low_15": empty,
                "price_high_1": empty,
                "price_low_1": empty,
                "rsi_high_15": empty,
                "rsi_low_15": empty,
            }
        np.savez(piv_path, **sidecar_map)
        days[day] = dict(
            day=day,
            id=day,
            rows_sha=digest(rows_path),
            pivots_sha=digest(piv_path),
            segments=[[start_s * SECOND, (start_s + n) * SECOND]],
            first=ordinal,
            symbol=symbol,
            delivery=delivery,
            status=status,
            reason="retain",
            previous=None,
            pending=None,
            first_other_opens={},
            tick=tick,
            warmed=[],
        )
        ordinal += n
    features = {
        "rsi_15": dict(unit="index", description="15m RSI", readiness="15 closes"),
        "rsi_60": dict(unit="index", description="60m RSI", readiness="15 closes"),
        "mom_60": dict(unit="atr", description="60m momentum", readiness="Valid endpoints"),
    }
    seal = dict(
        format=FORMAT,
        product=product,
        edition=second_data.calendar_edition(),
        days=days,
        features=features,
    )
    pin = fingerprint(seal)
    (root / product / (pin + ".json")).write_text(json.dumps(seal))
    (root / product / "current").write_text(pin)
    return root, {product: pin}, starts


def test_canonical_delivery_history_viewport_invariance(tmp_path):
    """Same decision second must produce identical pivots, provisional, and trend on zoom/pan."""
    second_pivots.clear_cache()
    tick = int(0.1 * PX)
    # 5 consecutive active dates of one GC delivery, including an early close on Day 3.
    day_defs = [
        ("2021-11-15", datetime(2021, 11, 15, 14, 0, tzinfo=UTC), 3600, 1800.0, 4.0),
        ("2021-11-16", datetime(2021, 11, 16, 14, 0, tzinfo=UTC), 3600, 1804.0, 8.0),
        ("2021-11-17", datetime(2021, 11, 17, 14, 0, tzinfo=UTC), 1800, 1808.0, 2.5),  # early close
        ("2021-11-18", datetime(2021, 11, 18, 14, 0, tzinfo=UTC), 3600, 1810.0, 3.0),
        ("2021-11-19", datetime(2021, 11, 19, 14, 0, tzinfo=UTC), 3600, 1812.0, 3.5),
    ]
    specs = []
    for day, dt_start, n, base_px, amp in day_defs:
        t = np.arange(n, dtype=np.float64)
        wave = amp * np.sin(2.0 * np.pi * t / 420.0) + 1.2 * np.cos(2.0 * np.pi * t / 120.0)
        close_px = np.rint((base_px + wave) * (PX / tick)).astype(np.int64) * tick
        raw = np.zeros((n, 6), dtype=np.int64)
        raw[:, 0] = np.r_[close_px[0], close_px[:-1]]
        raw[:, 3] = close_px
        raw[:, 1] = np.maximum(raw[:, 0], raw[:, 3]) + 2 * tick
        raw[:, 2] = np.minimum(raw[:, 0], raw[:, 3]) - 2 * tick
        raw[:, 4] = 8
        rsi_60 = 50.0 + 20.0 * np.sin(2.0 * np.pi * t / 480.0)
        mom_60 = 2.0 * np.sin(2.0 * np.pi * t / 480.0)
        specs.append((day, dt_start, raw, rsi_60, mom_60, "active", "GCZ1", "2021-12"))

    root, pins, starts = _build_custom_store(tmp_path, product="GC", tick=tick, day_specs=specs)
    day5 = starts["2021-11-19"]
    end_t = day5 + 3200
    ds = second_data.Dataset(root, "GC", pins)

    # Query Day 5 only, Days 4-5, Days 3-5, and Days 1-5 ending at the exact same timestamp.
    window_starts = [
        starts["2021-11-19"],
        starts["2021-11-18"],
        starts["2021-11-17"],
        starts["2021-11-15"],
    ]
    results = []
    for ws in window_starts:
        res = second_pivots.window_pivots(
            ds, ws, end_t, frame=1, series="price", sensitivity=0.5, limit=5000
        )
        results.append(res)

    # Cold-cache repetition must also match bit-for-bit.
    second_pivots.clear_cache()
    cold_day5 = second_pivots.window_pivots(
        ds, day5, end_t, frame=1, series="price", sensitivity=0.5, limit=5000
    )
    results.append(cold_day5)

    ref_pivs = results[0]["pivots"]
    ref_prov = results[0]["provisional"]
    ref_trend_last = results[0]["trend"]["v"][-1]
    assert len(ref_pivs) >= 6
    assert ref_prov is not None

    for res in results[1:]:
        day5_pivs = [p for p in res["pivots"] if p["confirmed_t"] > day5]
        assert day5_pivs == ref_pivs
        assert res["provisional"] == ref_prov
        assert res["trend"]["v"][-1] == ref_trend_last
        # Every trend timestamp in Day 5 present in both must agree exactly.
        ref_map = dict(zip(results[0]["trend"]["t"], results[0]["trend"]["v"], strict=True))
        for tv, vv in zip(res["trend"]["t"], res["trend"]["v"], strict=True):
            if tv in ref_map:
                assert vv == ref_map[tv]


def test_fractional_tick_6j_precision_preserved(tmp_path):
    """Real 6J tick size (0.0000005) and odd ticks must survive API and Markdown serialization."""
    second_pivots.clear_cache()
    tick = 500  # 0.0000005 in PX=1e9 fixed point
    n = 1500
    # Steady 1-tick bars during warmup -> 1m ATR(14) = 1 tick -> 1-tick threshold (0.0000005)!
    base_ticks = 17_501  # 17501 * 0.0000005 = 0.0087505 (odd 7th decimal!)
    raw = np.zeros((n, 6), dtype=np.int64)
    raw[:, 0] = base_ticks * tick
    raw[:, 1] = (base_ticks + 1) * tick
    raw[:, 2] = base_ticks * tick
    raw[:, 3] = base_ticks * tick
    raw[:, 4] = 5
    # Create clean swings landing on odd 7th-decimal ticks (0.0087505 / 0.0087525 / 0.0087495).
    raw[1000:1050, 0:4] = (base_ticks + 4) * tick  # 0.0087525
    raw[1050:1100, 0:4] = (base_ticks - 2) * tick  # 0.0087495
    raw[1100:1150, 0:4] = (base_ticks + 6) * tick  # 0.0087535
    raw[1150:1200, 0:4] = (base_ticks + 2) * tick  # 0.0087515
    # End with a developing high at 0.0087545 and threshold = 0.0000005 (or small fractional tick).
    raw[1200:1250, 0:4] = (base_ticks + 8) * tick  # 0.0087545
    raw[1250:, 0:4] = (base_ticks + 8) * tick
    rsi_60 = np.full(n, 50.0, dtype=np.float64)
    mom_60 = np.zeros(n, dtype=np.float64)

    root, pins, starts = _build_custom_store(
        tmp_path,
        product="6J",
        tick=tick,
        day_specs=[
            (
                "2021-11-19",
                datetime(2021, 11, 19, 14, 0, tzinfo=UTC),
                raw,
                rsi_60,
                mom_60,
                "active",
                "6JZ1",
                "2021-12",
            )
        ],
    )
    day1 = starts["2021-11-19"]

    resp = second_data.route(
        "pivots",
        {
            "product": ["6J"],
            "start": [str(day1 + 950)],
            "end": [str(day1 + 1260)],
            "frame": ["1"],
            "series": ["price"],
            "sensitivity": ["0.25"],
            "pins": [json.dumps(pins)],
        },
        root=root,
    )
    assert resp["available"] is True
    assert len(resp["pivots"]) >= 3
    # Odd 7th-decimal prices and 1-tick thresholds (0.0000005) must NOT round to 6 decimals or 0.
    levels = [p["level"] for p in resp["pivots"]]
    thresholds = [p["threshold"] for p in resp["pivots"]]
    assert any(abs(lvl - 0.0087525) < 1e-12 for lvl in levels), levels
    assert any(abs(lvl - 0.0087495) < 1e-12 for lvl in levels), levels
    assert all(th is not None and th >= 0.0000005 - 1e-12 for th in thresholds), thresholds
    assert any(abs(th - 0.0000005) < 1e-12 for th in thresholds), thresholds
    prov = resp["provisional"]
    assert prov is not None
    assert prov["level"] == pytest.approx(0.0087545, abs=1e-12)
    assert prov["threshold"] >= 0.0000005 - 1e-12

    insp = second_inspect.inspect_window(
        root,
        "6J",
        day1 + 950,
        day1 + 1260,
        ["rsi_60"],
        pins=pins,
        pivots=1,
        pivot_sensitivity=0.25,
        include_events=False,
    )
    md = second_inspect.format_inspect_markdown(insp)
    assert "0.0087525" in md
    assert "0.0087545" in md


def test_inspect_tail_confirmations_and_multiday_timestamps(tmp_path):
    """AI snapshots must show the latest confirmations and exact omitted count for both sources."""
    second_pivots.clear_cache()
    tick = int(0.1 * PX)
    # Two consecutive active days with rapid 1m oscillations generating >150 computed confirmations
    # and >150 sidecar confirmations.
    day_defs = [
        ("2021-11-18", datetime(2021, 11, 18, 14, 0, tzinfo=UTC), 3600),
        ("2021-11-19", datetime(2021, 11, 19, 14, 0, tzinfo=UTC), 3600),
    ]
    specs = []
    for day, dt_start, n in day_defs:
        t = np.arange(n, dtype=np.float64)
        # Rapid 20-second oscillations after warmup generate ~150+ 1m/0.25x pivots per day.
        wave = 2.0 * np.sin(2.0 * np.pi * t / 20.0)
        close_px = np.rint((1800.0 + wave) * (PX / tick)).astype(np.int64) * tick
        raw = np.zeros((n, 6), dtype=np.int64)
        raw[:, 0] = np.r_[close_px[0], close_px[:-1]]
        raw[:, 3] = close_px
        raw[:, 1] = np.maximum(raw[:, 0], raw[:, 3]) + tick
        raw[:, 2] = np.minimum(raw[:, 0], raw[:, 3]) - tick
        raw[:, 4] = 10
        rsi_60 = 50.0 + 20.0 * np.sin(2.0 * np.pi * t / 40.0)
        mom_60 = 2.0 * np.sin(2.0 * np.pi * t / 40.0)
        specs.append((day, dt_start, raw, rsi_60, mom_60, "active", "GCZ1", "2021-12"))

    def _many_sidecars(day, start_s, n, status):
        # 80 highs + 80 lows per day = 320 total sidecar pivots across the 2 days.
        hi_rows = [
            (
                (start_s + 20 + k * 40) * SECOND,
                (start_s + 10 + k * 40) * SECOND,
                (start_s + 20 + k * 40) * SECOND,
                1805.0 + k * 0.01,
                1.0,
                1,
            )
            for k in range(80)
        ]
        lo_rows = [
            (
                (start_s + 40 + k * 40) * SECOND,
                (start_s + 30 + k * 40) * SECOND,
                (start_s + 40 + k * 40) * SECOND,
                1795.0 - k * 0.01,
                1.0,
                -1,
            )
            for k in range(80)
        ]
        empty = np.empty(0, dtype=RECORD)
        return {
            "price_high_1": np.array(hi_rows, dtype=RECORD),
            "price_low_1": np.array(lo_rows, dtype=RECORD),
            "price_high_15": empty,
            "price_low_15": empty,
            "rsi_high_15": empty,
            "rsi_low_15": empty,
        }

    root, pins, starts = _build_custom_store(
        tmp_path, product="GC", tick=tick, day_specs=specs, sidecar_builder=_many_sidecars
    )
    start_t = starts["2021-11-18"]
    end_t = starts["2021-11-19"] + 3600
    ds = second_data.Dataset(root, "GC", pins)

    # 1) Computed source (0.25x): verify tail confirmations + exact omitted count + full dates.
    all_comp = second_pivots.window_pivots(
        ds, start_t, end_t, frame=1, series="price", sensitivity=0.25, limit=5000
    )
    assert all_comp["total"] > 120
    insp_comp = second_inspect.inspect_window(
        root,
        "GC",
        start_t,
        end_t,
        ["rsi_60"],
        pins=pins,
        pivots=1,
        pivot_sensitivity=0.25,
        include_events=False,
    )
    comp_summary = insp_comp["pivots"]["price"]
    assert comp_summary["total"] == all_comp["total"]
    assert comp_summary["truncated"] is True
    assert len(comp_summary["pivots"]) == 120
    assert comp_summary["pivots"][-1]["confirmed_t"] == all_comp["pivots"][-1]["confirmed_t"]
    md_comp = second_inspect.format_inspect_markdown(insp_comp)
    assert f"(+{all_comp['total'] - 12} earlier)" in md_comp
    assert "2021-11-19 " in md_comp

    # 2) Sidecar source (1.0x): verify tail confirmations + exact omitted count + full dates.
    all_side = second_pivots.window_pivots(
        ds, start_t, end_t, frame=1, series="price", sensitivity=1.0, limit=5000
    )
    assert all_side["total"] == 320
    insp_side = second_inspect.inspect_window(
        root,
        "GC",
        start_t,
        end_t,
        ["rsi_60"],
        pins=pins,
        pivots=1,
        pivot_sensitivity=1.0,
        include_events=False,
    )
    side_summary = insp_side["pivots"]["price"]
    assert side_summary["total"] == 320
    assert side_summary["truncated"] is True
    assert len(side_summary["pivots"]) == 120
    assert side_summary["pivots"][-1]["confirmed_t"] == all_side["pivots"][-1]["confirmed_t"]
    md_side = second_inspect.format_inspect_markdown(insp_side)
    assert "(+308 earlier)" in md_side
    assert "2021-11-19 " in md_side


def test_inspect_trend_resets_at_roll_exclusion_and_incoming_warmup(tmp_path):
    """Snapshot latest_trend must be None (not stale prior delivery trend) at roll/warmup resets."""
    second_pivots.clear_cache()
    root, pins, starts = _build_multi_day_store(tmp_path)
    day2 = starts["2021-11-19"]
    day3 = starts["2021-11-22"]  # pre_roll
    day5 = starts["2021-11-24"]  # active GCG2 (first 12,600s is warmup -> trend undefined)

    # Ending inside pre_roll exclusion after an active GCZ1 session.
    at_roll = second_inspect.inspect_window(
        root,
        "GC",
        day2,
        day3 + 600,
        ["rsi_60"],
        pins=pins,
        pivots=15,
        pivot_sensitivity=0.5,
        derived_pivots="rsi_60",
        include_events=False,
    )
    assert at_roll["pivots"]["price"]["latest_trend"] is None
    assert at_roll["pivots"]["price"]["provisional"] is None
    assert at_roll["pivots"]["rsi_60"]["latest_trend"] is None
    roll_md = second_inspect.format_inspect_markdown(at_roll)
    assert "trend `" not in roll_md

    # Ending inside incoming GCG2 warmup before GCG2 establishes its own trend.
    at_warmup = second_inspect.inspect_window(
        root,
        "GC",
        day2,
        day5 + 600,
        ["rsi_60"],
        pins=pins,
        pivots=15,
        pivot_sensitivity=0.5,
        include_events=False,
    )
    assert at_warmup["pivots"]["price"]["latest_trend"] is None
    warmup_md = second_inspect.format_inspect_markdown(at_warmup)
    assert "trend `" not in warmup_md

    # Roll-spanning snapshot with confirmations from both GCZ1 and GCG2 marks contract boundaries.
    across_roll = second_inspect.inspect_window(
        root,
        "GC",
        day2 + 12_000,
        day5 + 15_000,
        ["rsi_60"],
        pins=pins,
        pivots=15,
        pivot_sensitivity=0.5,
        include_events=False,
    )
    roll_span_md = second_inspect.format_inspect_markdown(across_roll)
    piv_sec = roll_span_md.split("### Causal Pivots", 1)[1]
    assert "[GCZ1] " in piv_sec
    assert "[GCG2] " in piv_sec


def test_window_pivots_close_only_does_not_infer_intrabar_order(tmp_path):
    """window_pivots must confirm on completed 1s closes, never assumed intrabar OHLC order."""
    second_pivots.clear_cache()
    tick = int(0.1 * PX)
    n = 1000
    raw = np.zeros((n, 6), dtype=np.int64)
    raw[:, 0] = 1000 * tick
    raw[:, 1] = 1010 * tick
    raw[:, 2] = 990 * tick
    raw[:, 3] = 1000 * tick
    raw[:, 4] = 5
    raw[900:, 0:4] = 1000 * tick
    raw[920, 0:4] = [1005 * tick, 1020 * tick, 1005 * tick, 1020 * tick]
    raw[921, 0:4] = [1020 * tick, 1020 * tick, 1000 * tick, 1000 * tick]
    # Wide intrabar bar at 925 whose close (1005) stays within threshold (10 ticks) of low=1000:
    # close-only detection must NOT fabricate intrabar Low/High confirmations from H=1030 / L=980.
    raw[925, 0:4] = [990 * tick, 1030 * tick, 980 * tick, 1005 * tick]
    rsi_60 = np.full(n, 50.0, dtype=np.float64)
    mom_60 = np.zeros(n, dtype=np.float64)

    root, pins, starts = _build_custom_store(
        tmp_path,
        product="GC",
        tick=tick,
        day_specs=[
            (
                "2021-11-19",
                datetime(2021, 11, 19, 14, 0, tzinfo=UTC),
                raw,
                rsi_60,
                mom_60,
                "active",
                "GCZ1",
                "2021-12",
            )
        ],
    )
    day1 = starts["2021-11-19"]
    ds = second_data.Dataset(root, "GC", pins)
    res = second_pivots.window_pivots(
        ds, day1 + 910, day1 + 926, frame=1, series="price", sensitivity=0.5
    )
    same_bar = [p for p in res["pivots"] if p["confirmed_t"] == day1 + 926]
    assert same_bar == []
    assert res["provisional"] is not None
    assert res["provisional"]["side"] == "low"
    assert res["provisional"]["level"] == pytest.approx(1000 * tick / PX)


def test_downsample_trend_preserves_mid_window_resets():
    """Exact change-point trend encoding must be invariant to dense later transitions and resets."""
    n = 5000
    t_ns = (1_700_000_000 + np.arange(1, n + 1, dtype=np.int64)) * SECOND

    # Shared prefix [0..1000): includes early flip (+1 -> -1 at idx 1), brief 5-second NaN reset
    # at [200..205), quick recovery to +1, and flip to -1.
    quiet = np.ones(n, dtype=np.float64)
    quiet[1:200] = -1.0
    quiet[200:205] = np.nan
    quiet[205:500] = 1.0
    quiet[500:1000] = -1.0
    quiet[1000:] = -1.0

    # Dense suffix: identical prefix [0..1000), followed by >2,000 alternating transitions + resets!
    dense = quiet.copy()
    for i in range(1000, n):
        if i % 50 == 0:
            dense[i] = np.nan
        else:
            dense[i] = 1.0 if (i % 2 == 0) else -1.0

    enc_quiet = second_pivots._downsample_trend(t_ns, quiet)
    enc_dense = second_pivots._downsample_trend(t_ns, dense)

    def _asof(encoded: dict, ts_s: int):
        ts_arr = np.asarray(encoded["t"], dtype=np.int64)
        idx = int(np.searchsorted(ts_arr, ts_s, side="right")) - 1
        return encoded["v"][idx] if idx >= 0 else None

    # Every single second in the shared prefix must reconstruct identically regardless of suffix.
    for row in (0, 1, 2, 3, 199, 200, 202, 204, 205, 499, 500, 999):
        ts_s = int(t_ns[row] // SECOND)
        expected = None if not np.isfinite(quiet[row]) else int(quiet[row])
        assert _asof(enc_quiet, ts_s) == expected
        assert _asof(enc_dense, ts_s) == expected
    assert enc_quiet["v"][-1] == -1
    assert enc_dense["v"][-1] == int(dense[-1])


def test_annotations_preserve_pivot_sensitivity_and_derived_pivots(tmp_path):
    """Casebook annotations must save/restore pvs and dpv and distinguish retries."""
    root, pins, starts = _build_multi_day_store(tmp_path)
    ann_path = tmp_path / "annotations.jsonl"
    day2 = starts["2021-11-19"]

    # 1) Fast price + raw RSI example.
    rec_fast = second_annotations.save_annotation(
        dict(
            id="aaaaaaaaaaaa",
            product="GC",
            tag="fast_rsi_turn",
            polarity="positive",
            note="Fast 0.25x price + raw rsi_60",
            start=day2,
            end=day2 + 6000,
            at=day2 + 3000,
            columns=["rsi_60"],
            pivots=15,
            pivot_sensitivity=0.25,
            derived_pivots="rsi_60",
            pins=pins,
        ),
        path=ann_path,
        root=root,
    )
    assert rec_fast["pivots"] == 15
    assert rec_fast["pivot_sensitivity"] == 0.25
    assert rec_fast["derived_pivots"] == "rsi_60"
    parsed_fast = second_urls.parse_explorer_url(rec_fast["explorer_url"])
    assert parsed_fast["pivots"] == 15
    assert parsed_fast["pivot_sensitivity"] == 0.25
    assert parsed_fast["derived_pivots"] == "rsi_60"

    # Idempotent retry with identical payload returns existing record.
    retry_same = second_annotations.save_annotation(
        dict(
            id="aaaaaaaaaaaa",
            product="GC",
            tag="fast_rsi_turn",
            polarity="positive",
            note="Fast 0.25x price + raw rsi_60",
            start=day2,
            end=day2 + 6000,
            at=day2 + 3000,
            columns=["rsi_60"],
            pivots=15,
            pivot_sensitivity=0.25,
            derived_pivots="rsi_60",
            pins=pins,
        ),
        path=ann_path,
        root=root,
    )
    assert retry_same == rec_fast

    # Reusing the same id with a different sensitivity must raise Conflict.
    with pytest.raises(Conflict):
        second_annotations.save_annotation(
            dict(
                id="aaaaaaaaaaaa",
                product="GC",
                tag="fast_rsi_turn",
                polarity="positive",
                note="Fast 0.25x price + raw rsi_60",
                start=day2,
                end=day2 + 6000,
                at=day2 + 3000,
                columns=["rsi_60"],
                pivots=15,
                pivot_sensitivity=0.5,
                derived_pivots="rsi_60",
                pins=pins,
            ),
            path=ann_path,
            root=root,
        )

    # 2) Derived-only example (price pivots disabled).
    rec_derived = second_annotations.save_annotation(
        dict(
            id="bbbbbbbbbbbb",
            product="GC",
            tag="derived_only",
            polarity="note",
            note="Derived mom_60 only",
            start=day2,
            end=day2 + 6000,
            at=day2 + 3000,
            columns=["mom_60"],
            pivot_sensitivity=0.5,
            derived_pivots="mom_60",
            pins=pins,
        ),
        path=ann_path,
        root=root,
    )
    assert "pivots" not in rec_derived
    assert rec_derived["pivot_sensitivity"] == 0.5
    assert rec_derived["derived_pivots"] == "mom_60"
    parsed_derived = second_urls.parse_explorer_url(rec_derived["explorer_url"])
    assert parsed_derived["pivots"] is None
    assert parsed_derived["pivot_sensitivity"] == 0.5
    assert parsed_derived["derived_pivots"] == "mom_60"

    # 3) Legacy-style annotation without pvs/dpv preserves original defaults.
    rec_legacy = second_annotations.save_annotation(
        dict(
            id="cccccccccccc",
            product="GC",
            tag="legacy_case",
            polarity="positive",
            note="Legacy 15m pivots",
            start=day2,
            end=day2 + 6000,
            at=day2 + 3000,
            columns=["rsi_15"],
            pivots=15,
            pins=pins,
        ),
        path=ann_path,
        root=root,
    )
    assert rec_legacy["pivots"] == 15
    assert "pivot_sensitivity" not in rec_legacy
    assert "derived_pivots" not in rec_legacy
    assert "pvs=" not in rec_legacy["explorer_url"]
    assert "dpv=" not in rec_legacy["explorer_url"]

    # 4) Omitting derived_pivots from columns auto-includes it when room exists, and rejects >24.
    rec_norm = second_annotations.save_annotation(
        dict(
            id="dddddddddddd",
            product="GC",
            tag="derived_norm",
            polarity="note",
            note="Auto-adds rsi_60 to columns",
            start=day2,
            end=day2 + 6000,
            at=day2 + 3000,
            columns=["rsi_15"],
            derived_pivots="rsi_60",
            pins=pins,
        ),
        path=ann_path,
        root=root,
    )
    assert "rsi_60" in rec_norm["columns"]
    with pytest.raises(ValueError, match="at most 24 inputs"):
        second_annotations.save_annotation(
            dict(
                id="eeeeeeeeeeee",
                product="GC",
                tag="derived_overflow",
                polarity="note",
                note="24 columns + distinct derived_pivots",
                start=day2,
                end=day2 + 6000,
                at=day2 + 3000,
                columns=[f"c_{i}" for i in range(24)],
                derived_pivots="rsi_60",
                pins=pins,
            ),
            path=ann_path,
            root=root,
        )


def test_selection_capacity_and_inspect_normalization(tmp_path):
    """Annotations and /api/seconds/inspect must share the exact 24-input derived normalization."""
    second_pivots.clear_cache()
    tick = int(0.1 * PX)
    n = 1500
    t = np.arange(n, dtype=np.float64)
    wave = 3.0 * np.sin(2.0 * np.pi * t / 240.0)
    close_px = np.rint((1800.0 + wave) * (PX / tick)).astype(np.int64) * tick
    raw = np.zeros((n, 6), dtype=np.int64)
    raw[:, 0] = np.r_[close_px[0], close_px[:-1]]
    raw[:, 3] = close_px
    raw[:, 1] = np.maximum(raw[:, 0], raw[:, 3]) + 2 * tick
    raw[:, 2] = np.minimum(raw[:, 0], raw[:, 3]) - 2 * tick
    raw[:, 4] = 8
    rsi_60 = 50.0 + 18.0 * np.sin(2.0 * np.pi * t / 240.0)
    mom_60 = 2.0 * np.sin(2.0 * np.pi * t / 240.0)

    # Build a store with 25 valid features (f_00..f_22 + rsi_60 + mom_60) and a second revision
    # missing `mom_60` to test unavailable derived pivots.
    root = tmp_path / "seconds_cap"
    day = "2021-11-19"
    start_s = int(datetime(2021, 11, 19, 14, 0, tzinfo=UTC).timestamp())
    folder = root / "GC" / day
    folder.mkdir(parents=True)
    extra_names = [f"f_{i:02d}" for i in range(24)]
    arrays = {"raw": raw, "candle_1m": raw.copy(), "rsi_60": rsi_60, "mom_60": mom_60}
    for name in extra_names:
        arrays[name] = rsi_60.copy()
    rows_path = folder / "rows.npz"
    np.savez(rows_path, **arrays)
    day_meta = dict(
        day=day,
        id=day,
        rows_sha=digest(rows_path),
        segments=[[start_s * SECOND, (start_s + n) * SECOND]],
        first=1,
        symbol="GCZ1",
        delivery="2021-12",
        status="active",
        reason="retain",
        previous=None,
        pending=None,
        first_other_opens={},
        tick=tick,
        warmed=[],
    )
    feats_full = {
        k: dict(unit="index", description=k, readiness="1m")
        for k in [*extra_names, "rsi_60", "mom_60"]
    }
    seal_full = dict(
        format=FORMAT,
        product="GC",
        edition=second_data.calendar_edition(),
        days={day: day_meta},
        features=feats_full,
    )
    pin_full = fingerprint(seal_full)
    (root / "GC" / (pin_full + ".json")).write_text(json.dumps(seal_full))
    (root / "GC" / "current").write_text(pin_full)
    pins_full = {"GC": pin_full}

    feats_no_mom = {k: v for k, v in feats_full.items() if k != "mom_60"}
    seal_no_mom = dict(
        format=FORMAT,
        product="GC",
        edition=second_data.calendar_edition(),
        days={day: day_meta},
        features=feats_no_mom,
    )
    pin_no_mom = fingerprint(seal_no_mom)
    (root / "GC" / (pin_no_mom + ".json")).write_text(json.dumps(seal_no_mom))
    pins_no_mom = {"GC": pin_no_mom}

    ann_path = tmp_path / "cap_annotations.jsonl"
    # 1) 25 valid features with rsi_60 at position 25 -> rejected, nothing written!
    with pytest.raises(ValueError, match="at most 24 inputs"):
        second_annotations.save_annotation(
            dict(
                id="111111111111",
                product="GC",
                tag="cap_test",
                polarity="positive",
                note="25 inputs with rsi_60 last",
                start=start_s,
                end=start_s + 1400,
                at=start_s + 1200,
                columns=[*extra_names, "rsi_60"],
                derived_pivots="rsi_60",
                pivot_sensitivity=0.25,
                pins=pins_full,
            ),
            path=ann_path,
            root=root,
        )
    assert not ann_path.exists()

    # 2) 25 valid features with rsi_60 within first 24 -> rejected, nothing written!
    with pytest.raises(ValueError, match="at most 24 inputs"):
        second_annotations.save_annotation(
            dict(
                id="111111111111",
                product="GC",
                tag="cap_test",
                polarity="positive",
                note="25 inputs with rsi_60 first",
                start=start_s,
                end=start_s + 1400,
                at=start_s + 1200,
                columns=["rsi_60", *extra_names],
                derived_pivots="rsi_60",
                pivot_sensitivity=0.25,
                pins=pins_full,
            ),
            path=ann_path,
            root=root,
        )
    assert not ann_path.exists()

    # 3) Corrected retry reusing the same id with 24 valid inputs including rsi_60 -> succeeds!
    saved_24 = second_annotations.save_annotation(
        dict(
            id="111111111111",
            product="GC",
            tag="cap_test",
            polarity="positive",
            note="24 inputs including rsi_60",
            start=start_s,
            end=start_s + 1400,
            at=start_s + 1200,
            columns=[*extra_names[:23], "rsi_60"],
            derived_pivots="rsi_60",
            pivot_sensitivity=0.25,
            pins=pins_full,
        ),
        path=ann_path,
        root=root,
    )
    assert len(saved_24["columns"]) == 24
    assert "rsi_60" in saved_24["columns"]
    assert len(second_annotations.list_annotations(ann_path)) == 1
    parsed_24 = second_urls.parse_explorer_url(saved_24["explorer_url"])
    assert parsed_24["derived_pivots"] == "rsi_60"
    assert len(parsed_24["columns"]) == 24

    # 4) /api/seconds/inspect route: 23 inputs + omitted valid derived input -> includes it as 24th.
    insp_23 = second_data.route(
        "inspect",
        {
            "product": ["GC"],
            "start": [str(start_s)],
            "end": [str(start_s + 1400)],
            "columns": [",".join(extra_names[:23])],
            "dpv": ["mom_60"],
            "pvs": ["0.35"],
            "pins": [json.dumps(pins_full)],
        },
        root=root,
    )
    assert len(insp_23["meta"]["columns"]) == 24
    assert insp_23["meta"]["columns"][-1] == "mom_60"
    assert "mom_60" in insp_23["features"]
    parsed_insp_23 = second_urls.parse_explorer_url(insp_23["meta"]["explorer_url"])
    assert parsed_insp_23["derived_pivots"] == "mom_60"
    assert "mom_60" in parsed_insp_23["columns"]

    # 5) /api/seconds/inspect route: 24 inputs including mom_60 -> preserved.
    insp_24 = second_data.route(
        "inspect",
        {
            "product": ["GC"],
            "start": [str(start_s)],
            "end": [str(start_s + 1400)],
            "columns": [",".join([*extra_names[:23], "mom_60"])],
            "dpv": ["mom_60"],
            "pvs": ["0.35"],
            "pins": [json.dumps(pins_full)],
        },
        root=root,
    )
    assert len(insp_24["meta"]["columns"]) == 24
    assert insp_24["pivots"]["mom_60"]["available"] is True

    # 6) /api/seconds/inspect route: 24 inputs excluding mom_60 -> rejects overflow.
    with pytest.raises(ValueError, match="at most 24 inputs"):
        second_data.route(
            "inspect",
            {
                "product": ["GC"],
                "start": [str(start_s)],
                "end": [str(start_s + 1400)],
                "columns": [",".join(extra_names)],
                "dpv": ["mom_60"],
                "pvs": ["0.35"],
                "pins": [json.dumps(pins_full)],
            },
            root=root,
        )

    # 7) /api/seconds/inspect route: unavailable derived feature on pinned revision -> reports
    #    available=False and does NOT advertise an unrestorable dpv= in explorer_url.
    insp_unavail = second_data.route(
        "inspect",
        {
            "product": ["GC"],
            "start": [str(start_s)],
            "end": [str(start_s + 1400)],
            "columns": ["rsi_60"],
            "dpv": ["mom_60"],
            "pvs": ["0.35"],
            "pins": [json.dumps(pins_no_mom)],
        },
        root=root,
    )
    assert insp_unavail["pivots"]["mom_60"]["available"] is False
    assert "unavailable on this dataset revision" in insp_unavail["markdown"]
    parsed_unavail = second_urls.parse_explorer_url(insp_unavail["meta"]["explorer_url"])
    assert parsed_unavail["derived_pivots"] is None


@pytest.mark.parametrize("rows_format", ("npz", "parquet"))
def test_cache_verifies_partition_integrity_for_npz_and_parquet(tmp_path, monkeypatch, rows_format):
    """Cache hits must verify source partition integrity and fail closed on modification/removal."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    from strategy_core import fast_pivots

    second_pivots.clear_cache()
    second_data._verified.cache_clear()
    tick = int(0.1 * PX)
    day_defs = [
        ("2021-11-18", datetime(2021, 11, 18, 14, 0, tzinfo=UTC), 3600),
        ("2021-11-19", datetime(2021, 11, 19, 14, 0, tzinfo=UTC), 3600),
    ]
    root = tmp_path / f"seconds_{rows_format}"
    days = {}
    starts = {}
    ordinal = 1
    for day, dt_start, n in day_defs:
        start_s = int(dt_start.timestamp())
        starts[day] = start_s
        folder = root / "GC" / day
        folder.mkdir(parents=True)
        t = np.arange(n, dtype=np.float64)
        wave = 3.0 * np.sin(2.0 * np.pi * t / 300.0)
        close_px = np.rint((1800.0 + wave) * (PX / tick)).astype(np.int64) * tick
        raw = np.zeros((n, 6), dtype=np.int64)
        raw[:, 0] = np.r_[close_px[0], close_px[:-1]]
        raw[:, 3] = close_px
        raw[:, 1] = np.maximum(raw[:, 0], raw[:, 3]) + 2 * tick
        raw[:, 2] = np.minimum(raw[:, 0], raw[:, 3]) - 2 * tick
        raw[:, 4] = 8
        rsi_60 = 50.0 + 18.0 * np.sin(2.0 * np.pi * t / 300.0)
        if rows_format == "parquet":
            rows_path = folder / "rows.parquet"
            cols = {f"raw_{j}": raw[:, j] for j in range(6)}
            cols["rsi_60"] = rsi_60
            pq.write_table(pa.table(cols), rows_path)
        else:
            rows_path = folder / "rows.npz"
            np.savez(rows_path, raw=raw, rsi_60=rsi_60)
        days[day] = dict(
            day=day,
            id=day,
            rows_format=rows_format,
            rows_sha=digest(rows_path),
            segments=[[start_s * SECOND, (start_s + n) * SECOND]],
            first=ordinal,
            symbol="GCZ1",
            delivery="2021-12",
            status="active",
            reason="retain",
            previous=None,
            pending=None,
            first_other_opens={},
            tick=tick,
            warmed=[],
        )
        ordinal += n
    seal = dict(
        format=FORMAT,
        product="GC",
        edition=second_data.calendar_edition(),
        days=days,
        features={"rsi_60": dict(unit="index", description="60m RSI", readiness="15 closes")},
    )
    pin = fingerprint(seal)
    (root / "GC" / (pin + ".json")).write_text(json.dumps(seal))
    (root / "GC" / "current").write_text(pin)
    pins = {"GC": pin}
    ds = second_data.Dataset(root, "GC", pins)
    day2 = starts["2021-11-19"]

    calls = 0
    orig_detect = fast_pivots.detect_price_pivots_cached

    def _counting_detect(*args, **kwargs):
        nonlocal calls
        calls += 1
        return orig_detect(*args, **kwargs)

    monkeypatch.setattr(fast_pivots, "detect_price_pivots_cached", _counting_detect)

    # 1) Cold call computes once and caches.
    first = second_pivots.window_pivots(
        ds, day2, day2 + 3000, frame=1, series="price", sensitivity=0.5
    )
    assert calls == 1
    assert len(first["pivots"]) >= 2

    # 2) Unchanged files reuse cached run without recomputing.
    second = second_pivots.window_pivots(
        ds, day2, day2 + 3000, frame=1, series="price", sensitivity=0.5
    )
    assert calls == 1
    assert second == first

    # 3) Corrupt earlier warmup day (Day 1, outside visible Day 2 window) -> must fail closed!
    warmup_file = root / "GC" / "2021-11-18" / f"rows.{rows_format}"
    backup = warmup_file.read_bytes()
    warmup_file.write_bytes(backup + b"\x00corrupt")
    with pytest.raises(ValueError, match="Modified decision rows"):
        second_pivots.window_pivots(ds, day2, day2 + 3000, frame=1, series="price", sensitivity=0.5)

    # 4) Missing warmup partition -> must fail closed!
    warmup_file.unlink()
    with pytest.raises(FileNotFoundError):
        second_pivots.window_pivots(ds, day2, day2 + 3000, frame=1, series="price", sensitivity=0.5)

    # 5) Restore valid file -> succeeds cleanly again.
    warmup_file.write_bytes(backup)
    restored = second_pivots.window_pivots(
        ds, day2, day2 + 3000, frame=1, series="price", sensitivity=0.5
    )
    assert restored == first


def test_wide_multi_delivery_streams_runs_without_retaining_evicted_entries(tmp_path, monkeypatch):
    """Streaming segments must allow evicted deliveries to be GC'd mid-request with exact output."""
    import gc
    import weakref

    second_pivots.clear_cache()
    tick = int(0.1 * PX)
    # 4 distinct active deliveries separated by roll exclusions -> 4 independent delivery segments.
    specs = []
    deliveries = [
        (
            "2021-02-01",
            datetime(2021, 2, 1, 14, 0, tzinfo=UTC),
            "active",
            "GCG1",
            "2021-02",
            1800.0,
        ),
        (
            "2021-02-02",
            datetime(2021, 2, 2, 14, 0, tzinfo=UTC),
            "pre_roll",
            "GCG1",
            "2021-02",
            1802.0,
        ),
        (
            "2021-04-01",
            datetime(2021, 4, 1, 14, 0, tzinfo=UTC),
            "active",
            "GCJ1",
            "2021-04",
            1820.0,
        ),
        (
            "2021-04-02",
            datetime(2021, 4, 2, 14, 0, tzinfo=UTC),
            "pre_roll",
            "GCJ1",
            "2021-04",
            1822.0,
        ),
        (
            "2021-06-01",
            datetime(2021, 6, 1, 14, 0, tzinfo=UTC),
            "active",
            "GCM1",
            "2021-06",
            1840.0,
        ),
        (
            "2021-06-02",
            datetime(2021, 6, 2, 14, 0, tzinfo=UTC),
            "pre_roll",
            "GCM1",
            "2021-06",
            1842.0,
        ),
        (
            "2021-08-01",
            datetime(2021, 8, 1, 14, 0, tzinfo=UTC),
            "active",
            "GCQ1",
            "2021-08",
            1860.0,
        ),
    ]
    for day, dt_start, status, sym, deliv, base_px in deliveries:
        n = 2400 if status == "active" else 300
        t = np.arange(n, dtype=np.float64)
        wave = 3.5 * np.sin(2.0 * np.pi * t / 240.0) + 1.0 * np.cos(2.0 * np.pi * t / 90.0)
        close_px = np.rint((base_px + wave) * (PX / tick)).astype(np.int64) * tick
        raw = np.zeros((n, 6), dtype=np.int64)
        raw[:, 0] = np.r_[close_px[0], close_px[:-1]]
        raw[:, 3] = close_px
        raw[:, 1] = np.maximum(raw[:, 0], raw[:, 3]) + 2 * tick
        raw[:, 2] = np.minimum(raw[:, 0], raw[:, 3]) - 2 * tick
        raw[:, 4] = 8
        rsi_60 = 50.0 + 18.0 * np.sin(2.0 * np.pi * t / 240.0)
        mom_60 = 2.0 * np.sin(2.0 * np.pi * t / 240.0)
        specs.append((day, dt_start, raw, rsi_60, mom_60, status, sym, deliv))

    root, pins, starts = _build_custom_store(tmp_path, product="GC", tick=tick, day_specs=specs)
    ds = second_data.Dataset(root, "GC", pins)
    start_t = starts["2021-02-01"]
    end_t = starts["2021-08-01"] + 2200

    # Baseline with generous cache budget: capture full head, tail, trend, and provisional.
    full_all = second_pivots.window_pivots(
        ds, start_t, end_t, frame=1, series="price", sensitivity=0.5, limit=5000, keep="head"
    )
    assert full_all["total"] >= 16
    assert full_all["provisional"] is not None
    assert full_all["provisional"]["symbol"] == "GCQ1"

    # Now constrain cache budget to 1 byte (so LRU keeps at most 1 entry) and verify that
    # evicted earlier delivery runs are actually collectible while later segments are computing!
    second_pivots.clear_cache()
    monkeypatch.setattr(second_pivots, "MAX_CACHE_BYTES", 1)
    orig_compute = second_pivots._compute_delivery_run
    seen_refs: list[weakref.ref] = []
    evicted_collected_mid_request = False

    def _tracking_compute(*args, **kwargs):
        nonlocal evicted_collected_mid_request
        if len(seen_refs) >= 2:
            gc.collect()
            if seen_refs[0]() is None:
                evicted_collected_mid_request = True
        entry = orig_compute(*args, **kwargs)
        seen_refs.append(weakref.ref(entry))
        return entry

    monkeypatch.setattr(second_pivots, "_compute_delivery_run", _tracking_compute)
    head_lim = second_pivots.window_pivots(
        ds, start_t, end_t, frame=1, series="price", sensitivity=0.5, limit=5, keep="head"
    )
    assert evicted_collected_mid_request, "Evicted delivery run remained referenced mid-request"
    assert head_lim["total"] == full_all["total"]
    assert head_lim["truncated"] is True
    assert head_lim["pivots"] == full_all["pivots"][:5]
    assert head_lim["trend"] == full_all["trend"]
    assert head_lim["provisional"] == full_all["provisional"]

    tail_lim = second_pivots.window_pivots(
        ds, start_t, end_t, frame=1, series="price", sensitivity=0.5, limit=5, keep="tail"
    )
    assert tail_lim["total"] == full_all["total"]
    assert tail_lim["truncated"] is True
    assert tail_lim["pivots"] == full_all["pivots"][-5:]
    assert tail_lim["trend"] == full_all["trend"]
    assert tail_lim["provisional"] == full_all["provisional"]


def test_concurrent_cold_cache_misses_coalesce_and_recover_after_failure(tmp_path, monkeypatch):
    """Overlapping cold requests for one delivery must share compute and recover after error."""
    import threading

    from strategy_core import fast_pivots

    second_pivots.clear_cache()
    root, pins, starts = _build_multi_day_store(tmp_path)
    day2 = starts["2021-11-19"]
    ds = second_data.Dataset(root, "GC", pins)

    # 1) Concurrent cold misses share one detector invocation.
    calls = 0
    started = threading.Event()
    release = threading.Event()
    orig_detect = fast_pivots.detect_price_pivots_cached

    def _slow_detect(*args, **kwargs):
        nonlocal calls
        calls += 1
        started.set()
        release.wait(timeout=5.0)
        return orig_detect(*args, **kwargs)

    monkeypatch.setattr(fast_pivots, "detect_price_pivots_cached", _slow_detect)
    results: list[dict] = []
    errors: list[BaseException] = []

    def _worker():
        try:
            results.append(
                second_pivots.window_pivots(
                    ds, day2, day2 + 10_000, frame=15, series="price", sensitivity=0.5
                )
            )
        except BaseException as exc:  # pragma: no cover - surfaced by assertion below
            errors.append(exc)

    t1 = threading.Thread(target=_worker)
    t2 = threading.Thread(target=_worker)
    t1.start()
    assert started.wait(timeout=5.0)
    t2.start()
    # Give t2 a brief moment to enter the single-flight waiter before releasing t1.
    threading.Event().wait(0.05)
    release.set()
    t1.join(timeout=10.0)
    t2.join(timeout=10.0)
    assert not errors
    assert len(results) == 2
    assert results[0] == results[1]
    assert calls == 1

    # 2) Failure clears in-flight state so a subsequent retry succeeds cleanly.
    second_pivots.clear_cache()
    fail_once = True

    def _flaky_detect(*args, **kwargs):
        nonlocal fail_once
        if fail_once:
            fail_once = False
            raise RuntimeError("transient compute error")
        return orig_detect(*args, **kwargs)

    monkeypatch.setattr(fast_pivots, "detect_price_pivots_cached", _flaky_detect)
    with pytest.raises(RuntimeError, match="transient compute error"):
        second_pivots.window_pivots(
            ds, day2, day2 + 10_000, frame=15, series="price", sensitivity=0.5
        )
    recovered = second_pivots.window_pivots(
        ds, day2, day2 + 10_000, frame=15, series="price", sensitivity=0.5
    )
    assert recovered == results[0]


def test_single_day_inspect_includes_prior_utc_date_on_extremes(tmp_path):
    """Single-UTC-day snapshot must print UTC dates on confirmed and provisional extremes."""
    second_pivots.clear_cache()
    tick = int(0.1 * PX)
    # Session starts 2021-11-18 23:30:00 UTC (1800s before midnight) and runs to 00:15:00 UTC.
    dt_start = datetime(2021, 11, 18, 23, 30, 0, tzinfo=UTC)
    midnight = int(datetime(2021, 11, 19, 0, 0, 0, tzinfo=UTC).timestamp())
    n = 2700  # 45 minutes
    raw = np.zeros((n, 6), dtype=np.int64)
    # 1m ATR(14) = 20 ticks (theta = 10 ticks at sensitivity=0.5) over steady warmup.
    raw[:, 0] = 1000 * tick
    raw[:, 1] = 1010 * tick
    raw[:, 2] = 990 * tick
    raw[:, 3] = 1000 * tick
    raw[:, 4] = 5
    # Establish active up leg -> peak at row 1740 (2021-11-18 23:59:00 UTC),
    # then drop after midnight at row 1860 (2021-11-19 00:01:00 UTC) to confirm the prior-day peak!
    raw[1200:, 0:4] = 1000 * tick
    raw[1300:1360, 0:4] = 970 * tick
    raw[1360:1740, 0:4] = 1000 * tick
    raw[1740, 0:4] = 1030 * tick  # high extreme on 2021-11-18 23:59:00 UTC
    raw[1741:1860, 0:4] = 1025 * tick  # stays within 5 ticks -> unconfirmed before midnight
    raw[1860, 0:4] = 1005 * tick  # confirms 2021-11-18 high on 2021-11-19 00:01:00 UTC
    raw[1861:1920, 0:4] = 1005 * tick
    rsi_60 = np.full(n, 50.0, dtype=np.float64)
    mom_60 = np.zeros(n, dtype=np.float64)

    root, pins, _ = _build_custom_store(
        tmp_path,
        product="GC",
        tick=tick,
        day_specs=[
            ("2021-11-19", dt_start, raw, rsi_60, mom_60, "active", "GCZ1", "2021-12"),
        ],
    )

    # 1) Single-UTC-day window [00:00:00, 00:02:00] containing confirmation of 2021-11-18 high.
    insp_conf = second_inspect.inspect_window(
        root,
        "GC",
        midnight,
        midnight + 120,
        ["rsi_60"],
        pins=pins,
        pivots=1,
        pivot_sensitivity=0.5,
        include_events=False,
    )
    md_conf = second_inspect.format_inspect_markdown(insp_conf)
    piv_section = md_conf.split("### Causal Pivots", 1)[1]
    assert "2021-11-18 23:59:" in piv_section
    assert "2021-11-19 00:01:" in piv_section

    # 2) Single-UTC-day window [00:00:00, 00:00:30] where the 2021-11-18 high is still provisional.
    insp_prov = second_inspect.inspect_window(
        root,
        "GC",
        midnight,
        midnight + 30,
        ["rsi_60"],
        pins=pins,
        pivots=1,
        pivot_sensitivity=0.5,
        include_events=False,
    )
    md_prov = second_inspect.format_inspect_markdown(insp_prov)
    prov_section = md_prov.split("### Causal Pivots", 1)[1]
    assert "developing high" in prov_section
    assert "2021-11-18 23:59:" in prov_section
