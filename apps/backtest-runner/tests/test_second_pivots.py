"""Tests for fast causal pivots service, API route, URL codecs, and inspect Markdown."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import numpy as np
import pytest
from backtest_runner import second_data, second_inspect, second_pivots, second_urls
from backtest_runner.feature_archive import fingerprint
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
    assert len(fast_px["trend"]["t"]) <= second_pivots.MAX_TREND_BUCKETS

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
        assert len(derived["trend"]["t"]) <= second_pivots.MAX_TREND_BUCKETS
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
    assert "% to confirm)" in md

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
    assert "% to confirm)" in direct_md
