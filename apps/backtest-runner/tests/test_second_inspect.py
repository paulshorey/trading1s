import json
from datetime import UTC, datetime

import numpy as np
import pytest
from backtest_runner import (
    second_annotations,
    second_data,
    second_find,
    second_inspect,
    second_runs,
)
from backtest_runner.feature_archive import fingerprint
from backtest_runner.second_archive import FORMAT
from backtest_runner.session_pilot import digest
from strategy_core import conditions
from strategy_core.market import PX, SECOND


def _build_fixture(tmp_path):
    """Build a small two-day development one-second store with realistic indicators."""
    root = tmp_path / "seconds"
    tick = int(0.1 * PX)
    day1_start = int(datetime(2021, 11, 22, 14, 0, 0, tzinfo=UTC).timestamp())
    day2_start = int(datetime(2021, 11, 23, 14, 0, 0, tzinfo=UTC).timestamp())
    n = 60
    days = {}
    for day, start_s, status in (
        ("2021-11-22", day1_start, "active"),
        ("2021-11-23", day2_start, "active"),
    ):
        folder = root / "GC" / day
        folder.mkdir(parents=True)
        close = (1800 + np.linspace(0, 3, n)) * PX
        raw = np.zeros((n, 6), np.int64)
        raw[:, 0] = close.astype(np.int64)
        raw[:, 1] = (close + 2 * tick).astype(np.int64)
        raw[:, 2] = (close - 2 * tick).astype(np.int64)
        raw[:, 3] = close.astype(np.int64)
        raw[:, 4] = 5
        raw[:, 5] = 0
        candle_1m = raw.copy()
        # Wave for RSI: low around idx 15 (28), bounce around idx 30 (46), higher low at idx 45 (34)
        rsi_15 = np.interp(np.arange(n), [0, 15, 30, 45, 59], [42.0, 28.0, 46.0, 34.0, 52.0])
        if day == "2021-11-23":
            rsi_15 = rsi_15 + 22.0  # Higher RSI day for negative look-alike comparison
        rsi_low_class_15 = np.where(np.arange(n) >= 40, 1.0, -1.0)
        if day == "2021-11-23":
            rsi_low_class_15 = np.full(n, -1.0)
        mom_60 = np.linspace(-0.8, 0.9, n)
        mom_d20 = np.full(n, np.nan)  # Intentionally missing to test readiness diagnostics
        path = folder / "rows.npz"
        np.savez(
            path,
            raw=raw,
            candle_1m=candle_1m,
            rsi_15=rsi_15,
            rsi_low_class_15=rsi_low_class_15,
            mom_60=mom_60,
            mom_d20=mom_d20,
        )
        days[day] = dict(
            day=day,
            id=day,
            rows_sha=digest(path),
            segments=[[start_s * SECOND, (start_s + n) * SECOND]],
            first=1 if day == "2021-11-22" else n + 1,
            symbol="GCZ1",
            delivery="2021-12",
            status=status,
            reason="retain",
            previous=None,
            pending=None,
            first_other_opens={},
            tick=tick,
            warmed=[],
        )
    features = {
        "rsi_15": dict(
            unit="index", description="Wilder RSI(14) of 15-minute closes", readiness="15 closes"
        ),
        "rsi_low_class_15": dict(
            unit="ratio",
            description="Classification of the confirmed RSI low on the 15-minute frame",
            readiness="Confirmed classified RSI pivots",
        ),
        "mom_60": dict(unit="atr", description="60m momentum", readiness="Valid endpoints"),
        "mom_d20": dict(unit="atr", description="20-day momentum", readiness="20 prior dates"),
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
    return root, {"GC": pin}, day1_start, day2_start


def test_parse_and_build_explorer_url_roundtrip():
    pins = {"GC": "a" * 64}
    url = second_inspect.build_explorer_url(
        product="GC",
        start=1637589600,
        end=1637589660,
        columns=["rsi_15", "mom_60"],
        candle="1m",
        step=5,
        at=1637589645,
        where="rsi_15 < 40",
        pivots=15,
        run="replay-2021-11",
        pins=pins,
        origin="http://localhost:4400",
    )
    parsed = second_inspect.parse_explorer_url(url)
    assert parsed["product"] == "GC"
    assert parsed["start"] == 1637589600
    assert parsed["end"] == 1637589660
    assert parsed["columns"] == ["rsi_15", "mom_60"]
    assert parsed["candle"] == "1m"
    assert parsed["step"] == 5
    assert parsed["at"] == 1637589645
    assert parsed["where"] == "rsi_15 < 40"
    assert parsed["pivots"] == 15
    assert parsed["run"] == "replay-2021-11"
    assert parsed["pins"] == pins
    assert second_inspect.parse_utc("2021-11-22 14:00:00 UTC") == 1637589600
    assert second_inspect.parse_utc("2021-11-22T14:00:00Z") == 1637589600

    # Explicitly empty columns (`c=`) round-trip as `[]`, distinct from absent (`None`).
    empty_url = second_inspect.build_explorer_url(
        product="GC", start=1637589600, end=1637589660, columns=[]
    )
    assert "c=" in empty_url
    assert second_inspect.parse_explorer_url(empty_url)["columns"] == []
    assert second_inspect.parse_explorer_url(empty_url)["pivots"] is None
    assert second_inspect.parse_explorer_url(empty_url)["run"] is None
    absent_url = second_inspect.build_explorer_url(
        product="GC", start=1637589600, end=1637589660, columns=None
    )
    assert "c=" not in absent_url
    assert second_inspect.parse_explorer_url(absent_url)["columns"] is None
    with pytest.raises(ValueError, match="Pivot overlay frame"):
        second_inspect.build_explorer_url(product="GC", start=1637589600, end=1637589660, pivots=99)
    with pytest.raises(ValueError, match="Pivot overlay frame"):
        second_inspect.build_explorer_url(
            product="GC", start=1637589600, end=1637589660, pivots=True
        )
    with pytest.raises(ValueError, match="Invalid replay run id"):
        second_inspect.build_explorer_url(
            product="GC", start=1637589600, end=1637589660, run="../escape"
        )


def test_inspect_window_and_markdown_snapshot(tmp_path):
    root, pins, day1_start, _ = _build_fixture(tmp_path)
    report = second_inspect.inspect_window(
        root,
        "GC",
        day1_start,
        day1_start + 60,
        ["rsi_15", "rsi_low_class_15", "mom_d20"],
        at=day1_start + 45,
        step=5,
        candle="1m",
        pins=pins,
        where="rsi_low_class_15 = 1; rsi_15 < 45",
        include_events=False,
        include_series=True,
        max_rows=20,
    )
    assert report["point"]["t"] == day1_start + 45
    assert report["point"]["where_match"] is True
    assert report["point"]["values"]["mom_d20"] is None
    assert "mom_d20" in report["point"]["unavailable"]
    assert report["features"]["rsi_low_class_15"]["total_transitions"] == 1
    assert any(
        tp["relation"] == "higher_low" for tp in report["features"]["rsi_15"]["turning_points"]
    )
    assert report["condition"]["matched_seconds"] > 0
    assert report["series"] and len(report["series"]) <= 20
    md = second_inspect.format_inspect_markdown(report, note="Testing higher low in RSI")
    assert "Developer note:** Testing higher low in RSI" in md
    assert "higher_low" in md
    assert "rsi_low_class_15` state flips:" in md
    assert "Sampled Series" in md


def test_find_condition_and_window_match_shading(tmp_path):
    root, pins, day1_start, _ = _build_fixture(tmp_path)
    found = second_inspect.find_condition(
        root,
        "GC",
        "rsi_low_class_15 = 1; rsi_15 < 45",
        pins=pins,
        after=day1_start,
    )
    assert found["total_stretches"] == 1
    assert found["matched_dates"] == 1
    assert found["next"] is not None
    assert found["next"]["start"] == day1_start + 41
    assert "/signals/#" in found["next"]["explorer_url"]

    window = second_data.route(
        "window",
        {
            "product": ["GC"],
            "start": [str(day1_start)],
            "end": [str(day1_start + 60)],
            "step": ["15"],
            "columns": ["rsi_15"],
            "candle": ["1m"],
            "where": ["rsi_low_class_15 = 1"],
            "pins": [json.dumps(pins)],
        },
        root=root,
    )
    assert window["condition"] == "rsi_low_class_15 = 1"
    assert window["blocks"][0]["match"][0] == 0.0
    assert window["blocks"][0]["match"][-1] == 1.0


def test_annotations_crud_development_guard_and_generalization(tmp_path, monkeypatch):
    root, pins, day1_start, day2_start = _build_fixture(tmp_path)
    ann_path = tmp_path / "annotations.jsonl"

    # Closed interval / unpublished Saturday must be rejected.
    sat = int(datetime(2021, 11, 27, 15, 0, tzinfo=UTC).timestamp())
    with pytest.raises(ValueError, match="No completed decision second"):
        second_inspect.save_annotation(
            dict(
                product="GC",
                tag="rsi_hl",
                polarity="positive",
                start=sat - 60,
                end=sat + 60,
                at=sat,
                columns=["rsi_15"],
                pins=pins,
            ),
            path=ann_path,
            root=root,
        )

    # Focus `at` outside (start, end] must be rejected.
    with pytest.raises(ValueError, match="inside"):
        second_inspect.save_annotation(
            dict(
                product="GC",
                tag="rsi_hl",
                polarity="positive",
                start=day1_start,
                end=day1_start + 30,
                at=day1_start + 45,
                columns=["rsi_15"],
                pins=pins,
            ),
            path=ann_path,
            root=root,
        )

    pos1 = second_inspect.save_annotation(
        dict(
            product="GC",
            tag="rsi_hl",
            polarity="positive",
            note="First higher low",
            start=day1_start,
            end=day1_start + 60,
            at=day1_start + 45,
            columns=["rsi_15", "rsi_low_class_15"],
            pins=pins,
        ),
        path=ann_path,
        root=root,
    )
    second_inspect.save_annotation(
        dict(
            product="GC",
            tag="rsi_hl",
            polarity="positive",
            note="Second higher low",
            start=day1_start,
            end=day1_start + 60,
            at=day1_start + 48,
            columns=["rsi_15", "rsi_low_class_15"],
            pins=pins,
        ),
        path=ann_path,
        root=root,
    )
    neg = second_inspect.save_annotation(
        dict(
            product="GC",
            tag="rsi_hl",
            polarity="negative",
            note="Look-alike on day 2",
            start=day2_start,
            end=day2_start + 60,
            at=day2_start + 45,
            columns=["rsi_15", "rsi_low_class_15"],
            pins=pins,
        ),
        path=ann_path,
        root=root,
    )

    listed = second_data.route(
        "annotations", {"product": ["GC"]}, root=root, annotations_path=ann_path
    )["annotations"]
    assert len(listed) == 3

    comp = second_data.route(
        "annotations/compare",
        {"tag": ["rsi_hl"], "product": ["GC"], "lookback": ["5"]},
        root=root,
        annotations_path=ann_path,
    )
    assert comp["counts"] == dict(total=3, positive=2, negative=1, note=0)
    assert comp["candidate_condition"] is not None
    assert conditions.parse(comp["candidate_condition"])
    assert comp["candidate_coverage"]["positive_matched"] == 2
    assert comp["candidate_coverage"]["negative_matched"] == 0
    assert "Pattern Comparison" in comp["markdown"]
    assert "Candidate coverage on tagged examples" in comp["markdown"]

    # Integration check: feeding candidate_condition back into find_condition with the same pins
    # must cover the tagged positive timestamps and exclude the tagged negative timestamp.
    found = second_inspect.find_condition(
        root, "GC", comp["candidate_condition"], pins=pins, limit=50
    )
    assert any(st["start"] <= day1_start + 45 <= st["end"] for st in found["stretches"])
    assert any(st["start"] <= day1_start + 48 <= st["end"] for st in found["stretches"])
    assert not any(st["start"] <= day2_start + 45 <= st["end"] for st in found["stretches"])

    deleted = second_data.route(
        "annotations",
        {"id": [neg["id"]]},
        root=root,
        method="DELETE",
        annotations_path=ann_path,
    )
    assert deleted == dict(deleted=neg["id"], remaining=2)
    assert len(second_inspect.list_annotations(ann_path)) == 2
    assert any(item["id"] == pos1["id"] for item in second_inspect.list_annotations(ann_path))


def test_annotation_clearing_date_evening_open_and_confirmation_guard_before_load(
    tmp_path, monkeypatch
):
    """Sunday evening open of 2010-06-07 is accepted; confirmation date is rejected before load."""
    root = tmp_path / "seconds"
    tick = int(0.1 * PX)
    # Sunday 2010-06-06 22:00:00 UTC is the evening open for clearing date 2010-06-07.
    eve_start = int(datetime(2010, 6, 6, 22, 0, 0, tzinfo=UTC).timestamp())
    conf_start = int(datetime(2023, 2, 1, 14, 0, 0, tzinfo=UTC).timestamp())
    n = 20
    days = {}
    for day, start_s in (("2010-06-07", eve_start), ("2023-02-01", conf_start)):
        folder = root / "GC" / day
        folder.mkdir(parents=True)
        raw = np.zeros((n, 6), np.int64)
        raw[:, :4] = int(1200 * PX)
        raw[:, 4] = 3
        raw[:, 5] = 0
        rsi_15 = np.full(n, 40.0)
        path = folder / "rows.npz"
        np.savez(path, raw=raw, candle_1m=raw, rsi_15=rsi_15)
        days[day] = dict(
            day=day,
            id=day,
            rows_sha=digest(path),
            segments=[[start_s * SECOND, (start_s + n) * SECOND]],
            first=1,
            symbol="GCQ0" if day == "2010-06-07" else "GCJ3",
            delivery="2010-08" if day == "2010-06-07" else "2023-04",
            status="active",
            reason="retain",
            previous=None,
            pending=None,
            first_other_opens={},
            tick=tick,
            warmed=[],
        )
    features = {
        "rsi_15": dict(unit="index", description="RSI 15m", readiness="15 closes"),
        "peer_ES_mom_60": dict(unit="atr", description="ES 60m mom", readiness="ES pin"),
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
    ann_path = tmp_path / "annotations.jsonl"

    # 1a. Missing or invalid peer manifest dependency for a condition-only peer must be rejected
    #     and leave the casebook untouched.
    for bad_pins in ({"GC": pin}, {"GC": pin, "ES": "b" * 64}):
        with pytest.raises((ValueError, FileNotFoundError)):
            second_inspect.save_annotation(
                dict(
                    product="GC",
                    tag="eve_open",
                    polarity="positive",
                    start=eve_start,
                    end=eve_start + n,
                    at=eve_start + 1,
                    columns=["rsi_15"],
                    where="peer_ES_mom_60 > 0",
                    pins=bad_pins,
                ),
                path=ann_path,
                root=root,
            )
    assert not ann_path.exists()

    # 1b. Publish an actual ES peer dataset; Sunday evening open (UTC date 2010-06-06,
    #     clearing date 2010-06-07) must save, retain both pins, and reopen cleanly.
    es_folder = root / "ES" / "2010-06-07"
    es_folder.mkdir(parents=True)
    es_raw = np.zeros((n, 6), np.int64)
    es_raw[:, :4] = int(1100 * PX)
    es_raw[:, 4] = 5
    es_raw[:, 5] = 0
    es_path = es_folder / "rows.npz"
    np.savez(es_path, raw=es_raw, mom_60=np.full(n, 0.5))
    es_seal = dict(
        format=FORMAT,
        product="ES",
        edition=second_data.calendar_edition(),
        days={
            "2010-06-07": dict(
                day="2010-06-07",
                id="2010-06-07",
                rows_sha=digest(es_path),
                segments=[[eve_start * SECOND, (eve_start + n) * SECOND]],
                first=1,
                symbol="ESM0",
                delivery="2010-06",
                status="active",
                reason="retain",
                previous=None,
                pending=None,
                first_other_opens={},
                tick=int(0.25 * PX),
                warmed=[],
            )
        },
        features={"mom_60": dict(unit="atr", description="ES 60m mom", readiness="Valid")},
    )
    es_pin = fingerprint(es_seal)
    (root / "ES" / (es_pin + ".json")).write_text(json.dumps(es_seal))
    (root / "ES" / "current").write_text(es_pin)
    pins = {"GC": pin, "ES": es_pin}

    saved = second_inspect.save_annotation(
        dict(
            product="GC",
            tag="eve_open",
            polarity="positive",
            start=eve_start,
            end=eve_start + n,
            at=eve_start + 1,
            columns=["rsi_15"],
            where="peer_ES_mom_60 > 0",
            pins=pins,
        ),
        path=ann_path,
        root=root,
    )
    assert saved["day"] == "2010-06-07"
    assert saved["at"] == eve_start + 1
    assert saved["pins"] == pins
    parsed = second_inspect.parse_explorer_url(saved["explorer_url"])
    assert parsed["pins"] == pins
    reopened = second_data.route(
        "window",
        {
            "product": ["GC"],
            "start": [str(saved["start"])],
            "end": [str(saved["end"])],
            "step": ["5"],
            "columns": [",".join(saved["columns"])],
            "where": [saved["where"]],
            "pins": [json.dumps(saved["pins"])],
        },
        root=root,
    )
    assert reopened["blocks"][0]["match"][0] == 1.0

    # 2. Opening instant `eve_start` (not a completed second) must be rejected.
    with pytest.raises(ValueError, match="No completed decision second"):
        second_inspect.save_annotation(
            dict(
                product="GC",
                tag="eve_open",
                polarity="positive",
                start=eve_start - 1,
                end=eve_start + n,
                at=eve_start,
                columns=["rsi_15"],
                pins=pins,
            ),
            path=ann_path,
            root=root,
        )

    # 3. Confirmation clearing date must be rejected BEFORE calling Dataset.day().
    loaded_days: list[str] = []
    real_day = second_data.Dataset.day

    def spy_day(self, day, required):
        loaded_days.append(day)
        return real_day(self, day, required)

    monkeypatch.setattr(second_data.Dataset, "day", spy_day)
    with pytest.raises(ValueError, match="development"):
        second_inspect.save_annotation(
            dict(
                product="GC",
                tag="conf_leak",
                polarity="positive",
                start=conf_start,
                end=conf_start + n,
                at=conf_start + 5,
                columns=["rsi_15"],
                pins=pins,
            ),
            path=ann_path,
            root=root,
        )
    assert "2023-02-01" not in loaded_days


def test_exact_point_break_handling_and_snap_nearest(tmp_path):
    """Opening instant and market break return None on exact lookup; explicit snap on nearest."""
    root = tmp_path / "seconds"
    tick = int(0.1 * PX)
    s1 = int(datetime(2021, 11, 22, 14, 0, 0, tzinfo=UTC).timestamp())
    s2 = s1 + 120  # 60s break between [s1, s1+60] and [s1+120, s1+180]
    n = 120
    folder = root / "GC" / "2021-11-22"
    folder.mkdir(parents=True)
    raw = np.zeros((n, 6), np.int64)
    raw[:, :4] = int(1800 * PX)
    raw[:, 4] = 4
    raw[:, 5] = 0
    rsi_15 = np.linspace(30.0, 50.0, n)
    path = folder / "rows.npz"
    np.savez(path, raw=raw, candle_1m=raw, rsi_15=rsi_15)
    seal = dict(
        format=FORMAT,
        product="GC",
        edition=second_data.calendar_edition(),
        days={
            "2021-11-22": dict(
                day="2021-11-22",
                id="2021-11-22",
                rows_sha=digest(path),
                segments=[[s1 * SECOND, (s1 + 60) * SECOND], [s2 * SECOND, (s2 + 60) * SECOND]],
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
        },
        features={"rsi_15": dict(unit="index", description="RSI 15m", readiness="15 closes")},
    )
    pin = fingerprint(seal)
    (root / "GC" / (pin + ".json")).write_text(json.dumps(seal))
    (root / "GC" / "current").write_text(pin)
    pins = {"GC": pin}

    # Exact lookup on opening instant s1 or inside break (s1 + 90) returns None.
    assert second_inspect.read_point(root, "GC", s1, ["rsi_15"], pins=pins) is None
    assert second_inspect.read_point(root, "GC", s1 + 90, ["rsi_15"], pins=pins) is None

    # Exact lookup on an off-bucket completed second returns exact match with snapped=False.
    exact = second_data.route(
        "point",
        {
            "product": ["GC"],
            "at": [str(s1 + 41)],
            "columns": ["rsi_15"],
            "pins": [json.dumps(pins)],
        },
        root=root,
    )["point"]
    assert exact["t"] == s1 + 41
    assert exact["snapped"] is False

    # Nearest lookup inside the break returns explicit snapped=True with requested_t preserved.
    snapped = second_data.route(
        "point",
        {
            "product": ["GC"],
            "at": [str(s1 + 85)],
            "columns": ["rsi_15"],
            "pins": [json.dumps(pins)],
            "snap": ["nearest"],
        },
        root=root,
    )["point"]
    assert snapped["snapped"] is True
    assert snapped["requested_t"] == s1 + 85
    assert snapped["t"] == s1 + 60


def test_wide_snapshot_streams_exact_raw_price_and_condition_and_checks_calendar_edition(
    tmp_path, monkeypatch
):
    """Exact and wide snapshots match 1s raw price & condition across early closes and 1h spikes."""
    root = tmp_path / "seconds"
    tick = int(0.1 * PX)
    day1_start = int(datetime(2021, 11, 22, 14, 0, 0, tzinfo=UTC).timestamp())
    # Day 2 is an early close (35s instead of 60s), and condition stays true across the boundary.
    day2_start = day1_start + 60
    days = {}
    for day, start_s, n in (("2021-11-22", day1_start, 60), ("2021-11-23", day2_start, 35)):
        folder = root / "GC" / day
        folder.mkdir(parents=True)
        close = (1800 + np.linspace(0, 2, n)) * PX
        raw = np.zeros((n, 6), np.int64)
        raw[:, 0] = close.astype(np.int64)
        raw[:, 1] = (close + tick).astype(np.int64)
        raw[:, 2] = (close - tick).astype(np.int64)
        raw[:, 3] = close.astype(np.int64)
        raw[:, 4] = 2
        raw[:, 5] = 0
        # Inject an out-of-window spike in candle_1h so wide snapshots cannot use it as raw price.
        candle_1h = raw.copy()
        candle_1h[:, 1] = int(9999 * PX)
        rsi_15 = np.full(n, 35.0)
        path = folder / "rows.npz"
        np.savez(path, raw=raw, candle_1m=raw, candle_1h=candle_1h, rsi_15=rsi_15)
        days[day] = dict(
            day=day,
            id=day,
            rows_sha=digest(path),
            segments=[[start_s * SECOND, (start_s + n) * SECOND]],
            first=1 if day == "2021-11-22" else 61,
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
    features = {"rsi_15": dict(unit="index", description="RSI 15m", readiness="15 closes")}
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
    pins = {"GC": pin}

    exact_report = second_inspect.inspect_window(
        root,
        "GC",
        day1_start,
        day2_start + 35,
        ["rsi_15"],
        candle="1h",
        pins=pins,
        where="rsi_15 < 40",
        include_events=False,
    )
    # Force wide-window branch on the exact same 95-second window.
    monkeypatch.setattr(second_inspect, "MAX_EXACT_SECONDS", 20)
    wide_report = second_inspect.inspect_window(
        root,
        "GC",
        day1_start,
        day2_start + 35,
        ["rsi_15"],
        candle="1h",
        pins=pins,
        where="rsi_15 < 40",
        include_events=False,
    )
    assert exact_report["price"] == wide_report["price"]
    assert wide_report["price"]["scheduled_seconds"] == 95
    assert wide_report["price"]["high"] < 1900.0  # never polluted by 9999 in candle_1h
    assert exact_report["condition"] == wide_report["condition"]
    # Boundary parity: runs split at clearing-date boundaries in both inspect and find.
    assert wide_report["condition"]["total_stretches"] == 2
    found = second_inspect.find_condition(root, "GC", "rsi_15 < 40", pins=pins)
    assert found["total_stretches"] == 2
    assert wide_report["meta"]["features_sampled"] is True
    assert wide_report["features"]["rsi_15"]["sampled"] is True
    wide_md = second_inspect.format_inspect_markdown(wide_report)
    assert "sampled every" in wide_md
    assert "Sampling note:" in wide_md

    # Calendar edition provenance check: stale manifest edition must not mix runtime events.
    stale_seal = dict(seal, edition="stale-edition-2020")
    stale_pin = fingerprint(stale_seal)
    (root / "GC" / (stale_pin + ".json")).write_text(json.dumps(stale_seal))
    stale_pins = {"GC": stale_pin}
    with pytest.raises(ValueError, match="reference calendar"):
        second_data.route(
            "events",
            {
                "product": ["GC"],
                "start": [str(day1_start)],
                "end": [str(day2_start + 35)],
                "pins": [json.dumps(stale_pins)],
            },
            root=root,
        )
    stale_report = second_inspect.inspect_window(
        root,
        "GC",
        day1_start,
        day2_start + 35,
        ["rsi_15"],
        pins=stale_pins,
        include_events=True,
    )
    assert stale_report["events"] == []
    assert stale_report["meta"]["events_note"] is not None
    assert "stale-edition-2020" in second_inspect.format_inspect_markdown(stale_report)


def test_find_condition_directional_early_stop_and_cache(tmp_path, monkeypatch):
    """Uncached directional step stops on first matching day; cache avoids reloading."""
    root, pins, day1_start, _ = _build_fixture(tmp_path)
    second_find._FIND_CACHE.clear()
    loaded_days: list[str] = []
    real_day = second_data.Dataset.day

    def spy_day(self, day, required):
        loaded_days.append(day)
        return real_day(self, day, required)

    monkeypatch.setattr(second_data.Dataset, "day", spy_day)

    # Uncached step_only=True forward from day1_start must stop on day 1 without reading day 2.
    step = second_inspect.find_condition(
        root,
        "GC",
        "rsi_low_class_15 = 1",
        pins=pins,
        after=day1_start,
        limit=1,
        step_only=True,
    )
    assert step["next"] is not None
    assert step["next"]["day"] == "2021-11-22"
    assert loaded_days == ["2021-11-22"]

    # Full query populates the compact cache once; subsequent Prev/Next clicks read 0 days.
    loaded_days.clear()
    full = second_inspect.find_condition(root, "GC", "rsi_low_class_15 = 1", pins=pins, limit=1)
    assert full["total_stretches"] == 1
    assert len(loaded_days) == 2

    loaded_days.clear()
    cached_next = second_inspect.find_condition(
        root, "GC", "rsi_low_class_15 = 1", pins=pins, after=day1_start, limit=1, step_only=True
    )
    assert cached_next["next"]["start"] == day1_start + 41
    assert loaded_days == []

    # Tight byte budget drops retained arrays while still returning accurate counts and stepping.
    second_find._FIND_CACHE.clear()
    monkeypatch.setattr(second_find, "_FIND_CACHE_BYTES", 0)
    monkeypatch.setattr(second_find, "_FIND_CACHE_MAX_ENTRY_BYTES", 1)
    unindexed = second_inspect.find_condition(
        root, "GC", "rsi_low_class_15 = 1", pins=pins, after=day1_start, limit=1
    )
    assert unindexed["total_stretches"] == 1
    assert unindexed["next"]["start"] == day1_start + 41
    assert second_find._FIND_CACHE_BYTES == 0
    step_unindexed = second_inspect.find_condition(
        root, "GC", "rsi_low_class_15 = 1", pins=pins, after=day1_start, limit=1, step_only=True
    )
    assert step_unindexed["next"]["start"] == day1_start + 41


def test_compare_eligibility_and_precision_agree_with_find_and_cross_delivery_price(
    tmp_path, monkeypatch
):
    """Coverage matches finder eligibility & unrounded precision; cross-delivery splits roll."""
    root = tmp_path / "seconds"
    tick = int(0.1 * PX)
    d1 = int(datetime(2021, 11, 22, 14, 0, 0, tzinfo=UTC).timestamp())
    d2 = int(datetime(2021, 11, 23, 14, 0, 0, tzinfo=UTC).timestamp())
    n = 20
    days = {}
    for day, start_s, price_px, delivery, sym, status, rsi_val, cls_val in (
        ("2021-11-22", d1, 1800, "2021-12", "GCZ1", "pre_roll", 30.0, -1.0),
        ("2021-11-23", d2, 1820, "2022-02", "GCG2", "active", 70.0, 1.0),
    ):
        folder = root / "GC" / day
        folder.mkdir(parents=True)
        raw = np.zeros((n, 6), np.int64)
        raw[:, :4] = int(price_px * PX)
        raw[:, 4] = 3
        raw[:, 5] = 0
        # Sub-1e-6 non-zero value that rounds to 0.0 at 6 decimals.
        tiny = np.full(n, 4e-7, np.float64)
        rsi_15 = np.full(n, rsi_val, np.float64)
        rsi_low_class_15 = np.full(n, cls_val, np.float64)
        path = folder / "rows.npz"
        np.savez(
            path,
            raw=raw,
            candle_1m=raw,
            mom_60=tiny,
            rsi_15=rsi_15,
            rsi_low_class_15=rsi_low_class_15,
        )
        days[day] = dict(
            day=day,
            id=day,
            rows_sha=digest(path),
            segments=[[start_s * SECOND, (start_s + n) * SECOND]],
            first=1 if day == "2021-11-22" else n + 1,
            symbol=sym,
            delivery=delivery,
            status=status,
            reason="roll",
            previous=None,
            pending=None,
            first_other_opens={},
            tick=tick,
            warmed=[],
        )
    seal = dict(
        format=FORMAT,
        product="GC",
        edition=second_data.calendar_edition(),
        days=days,
        features={
            "mom_60": dict(unit="atr", description="60m mom", readiness="Valid"),
            "rsi_15": dict(unit="index", description="RSI 15m", readiness="15 closes"),
            "rsi_low_class_15": dict(unit="ratio", description="RSI low class", readiness="Pivots"),
        },
    )
    pin = fingerprint(seal)
    (root / "GC" / (pin + ".json")).write_text(json.dumps(seal))
    (root / "GC" / "current").write_text(pin)
    pins = {"GC": pin}
    ann_path = tmp_path / "annotations.jsonl"

    # 1. Cross-delivery snapshot (exact and sampled) splits price AND feature summaries by delivery.
    for cap in (400_000, 5):
        monkeypatch.setattr(second_inspect, "MAX_EXACT_SECONDS", cap)
        report = second_inspect.inspect_window(
            root,
            "GC",
            d1,
            d2 + n,
            ["mom_60", "rsi_15", "rsi_low_class_15"],
            pins=pins,
            include_events=False,
        )
        assert report["price"]["cross_delivery"] is True
        assert report["price"]["net_change"] is None
        assert report["price"]["net_ticks"] is None
        assert report["price"]["range_price"] is None
        assert [
            (b["delivery"], b["net_change"], b["range_price"])
            for b in report["price"]["by_delivery"]
        ] == [("2021-12", 0.0, 0.0), ("2022-02", 0.0, 0.0)]
        rsi_feat = report["features"]["rsi_15"]
        cls_feat = report["features"]["rsi_low_class_15"]
        assert rsi_feat["cross_delivery"] is True
        assert "delta" not in rsi_feat
        assert [(d["delivery"], d["delta"]) for d in rsi_feat["by_delivery"]] == [
            ("2021-12", 0.0),
            ("2022-02", 0.0),
        ]
        assert cls_feat["cross_delivery"] is True
        assert "transitions" not in cls_feat
        assert [(d["delivery"], d["total_transitions"]) for d in cls_feat["by_delivery"]] == [
            ("2021-12", 0),
            ("2022-02", 0),
        ]
        md = second_inspect.format_inspect_markdown(report)
        assert "Window Price Summary (1s Raw, per delivery)" in md
        assert "Window Input Behavior (per delivery" in md
        assert "state flips:" not in md

    # 1b. Wide sampled snapshot ending before the first coarse bucket of the incoming delivery
    #     must still emit an explicit zero-sample entry for the incoming delivery.
    monkeypatch.setattr(second_inspect, "MAX_EXACT_SECONDS", 5)
    partial_roll = second_inspect.inspect_window(
        root,
        "GC",
        d1,
        d2 + 5,
        ["rsi_15"],
        step=60,
        pins=pins,
        include_events=False,
    )
    by_d = {entry["delivery"]: entry for entry in partial_roll["features"]["rsi_15"]["by_delivery"]}
    assert set(by_d.keys()) == {"2021-12", "2022-02"}
    assert by_d["2022-02"]["count"] == 0
    assert by_d["2022-02"]["valid"] == 0
    monkeypatch.setattr(second_inspect, "MAX_EXACT_SECONDS", 400_000)

    # 2. Two positives on excluded pre_roll day must NOT produce a candidate condition.
    for offset in (5, 10):
        second_inspect.save_annotation(
            dict(
                product="GC",
                tag="inelig_only",
                polarity="positive",
                start=d1,
                end=d1 + n,
                at=d1 + offset,
                columns=["mom_60"],
                pins=pins,
            ),
            path=ann_path,
            root=root,
        )
    comp_inelig = second_inspect.compare_annotations(root, "inelig_only", path=ann_path)
    assert comp_inelig["candidate_condition"] is None

    # 3. Two eligible positives with tiny unrounded value 4e-7 must produce a condition that
    #    actually matches both timestamps in find_condition (never rounded to `mom_60 = 0`).
    for offset in (5, 10):
        second_inspect.save_annotation(
            dict(
                product="GC",
                tag="tiny_vals",
                polarity="positive",
                start=d2,
                end=d2 + n,
                at=d2 + offset,
                columns=["mom_60"],
                pins=pins,
            ),
            path=ann_path,
            root=root,
        )
    comp_tiny = second_inspect.compare_annotations(root, "tiny_vals", path=ann_path)
    assert comp_tiny["candidate_condition"] is not None
    assert comp_tiny["candidate_coverage"]["positive_matched"] == 2
    found_tiny = second_inspect.find_condition(
        root, "GC", comp_tiny["candidate_condition"], pins=pins
    )
    assert any(st["start"] <= d2 + 5 <= st["end"] for st in found_tiny["stretches"])
    assert any(st["start"] <= d2 + 10 <= st["end"] for st in found_tiny["stretches"])


def test_abstain_chronology_unassigned_cross_delivery_and_6j_tick_precision(tmp_path):
    """Preserve active->abstain->active order, retain abstain counts, and format 6J ticks."""
    root = tmp_path / "seconds"
    tick_6j = round(0.0000005 * PX)  # 500 = 0.0000005 (7 decimal places)
    t_mon = int(datetime(2021, 11, 22, 14, 0, 0, tzinfo=UTC).timestamp())
    t_tue = int(datetime(2021, 11, 23, 14, 0, 0, tzinfo=UTC).timestamp())
    t_wed = int(datetime(2021, 11, 24, 14, 0, 0, tzinfo=UTC).timestamp())
    t_thu = int(datetime(2021, 11, 25, 14, 0, 0, tzinfo=UTC).timestamp())
    n = 5
    days = {}
    for day, start_s, deliv, sym, status, px0, px1, rsi_val in (
        ("2021-11-22", t_mon, "2021-12", "6JZ1", "active", 8_700_000, 8_700_500, 30.0),
        ("2021-11-23", t_tue, None, None, "abstain", 0, 0, np.nan),
        ("2021-11-24", t_wed, "2021-12", "6JZ1", "active", 8_700_500, 8_701_000, 50.0),
        ("2021-11-25", t_thu, "2022-03", "6JH2", "active", 8_750_000, 8_750_500, 60.0),
    ):
        if sym:
            folder = root / "6J" / day
            folder.mkdir(parents=True)
            raw = np.zeros((n, 6), np.int64)
            raw[:, :4] = px0
            raw[-1, 1] = px1
            raw[-1, 3] = px1
            raw[:, 4] = 2
            raw[:, 5] = 0
            path = folder / "rows.npz"
            np.savez(path, raw=raw, candle_1m=raw, rsi_15=np.full(n, rsi_val, np.float64))
            rows_sha = digest(path)
        else:
            rows_sha = None
        days[day] = dict(
            day=day,
            id=day,
            rows_sha=rows_sha,
            segments=[[start_s * SECOND, (start_s + n) * SECOND]],
            first=1,
            symbol=sym,
            delivery=deliv,
            status=status,
            reason="retain" if sym else "no_prior_session",
            previous=None,
            pending=None,
            first_other_opens={},
            tick=tick_6j,
            warmed=[],
        )
    seal = dict(
        format=FORMAT,
        product="6J",
        edition=second_data.calendar_edition(),
        code=second_data.calendar_code(),
        days=days,
        features={
            "rsi_15": dict(unit="index", description="RSI 15m", readiness="15 closes"),
            "open_since": dict(
                unit="seconds", description="Seconds since open", readiness="Always"
            ),
        },
    )
    pin = fingerprint(seal)
    (root / "6J" / (pin + ".json")).write_text(json.dumps(seal))
    (root / "6J" / "current").write_text(pin)
    pins = {"6J": pin}

    # 1. Single-delivery Mon(active) -> Tue(abstain) -> Wed(active) keeps chronological order
    #    for finite clock input `open_since` AND preserves 7-decimal 6J tick precision in Markdown.
    single = second_inspect.inspect_window(
        root, "6J", t_mon, t_wed + n, ["open_since", "rsi_15"], pins=pins, include_events=False
    )
    os_feat = single["features"]["open_since"]
    assert os_feat["first_t"] == t_mon + 1
    assert os_feat["last_t"] == t_wed + n  # Wednesday, never out-of-order Tuesday
    md_single = second_inspect.format_inspect_markdown(single)
    assert "0.0087005" in md_single or "0.008701" in md_single
    assert "0.000001" in md_single  # 2 ticks = 0.000001

    # Single-tick 6J move (0.0087000 -> 0.0087005) must show 0.0087005 and Net 0.0000005.
    one_tick = second_inspect.inspect_window(
        root, "6J", t_mon, t_mon + n, ["rsi_15"], pins=pins, include_events=False
    )
    md_tick = second_inspect.format_inspect_markdown(one_tick)
    assert "0.0087005" in md_tick
    assert "0.0000005" in md_tick
    assert "(1 ticks)" in md_tick

    # 2. Cross-delivery window including Tue(abstain, delivery=None) retains unassigned rows
    #    in overall `count` and `missing` totals instead of silently dropping them.
    cross = second_inspect.inspect_window(
        root, "6J", t_mon, t_thu + n, ["rsi_15"], pins=pins, include_events=False
    )
    rsi_cross = cross["features"]["rsi_15"]
    assert rsi_cross["cross_delivery"] is True
    assert rsi_cross["count"] == 4 * n
    assert rsi_cross["valid"] == 3 * n
    assert rsi_cross["missing"] == n
    assert rsi_cross["unassigned_count"] == n
    assert rsi_cross["unassigned_valid"] == 0
    assert rsi_cross["unassigned_missing"] == n
    # Markdown cross-delivery table must include the unassigned row so counts reconcile.
    md_cross = second_inspect.format_inspect_markdown(cross)
    assert f"| `rsi_15` | `(unassigned)` | — | — | — | `0 / {n}` |" in md_cross


def test_mixed_tick_regime_preserves_precision_and_unevaluable_where_point(tmp_path):
    """Mixed tick regimes preserve fixed-point price precision; unevaluable where stays distinct."""
    from datetime import UTC, datetime

    root = tmp_path / "mixed_tick_store"
    n = 5
    # Two same-delivery 6J sessions spanning the June 22, 2015 tick change (0.000001 -> 0.0000005).
    t_d1 = int(datetime(2015, 6, 19, 14, 0, 0, tzinfo=UTC).timestamp())
    t_d2 = int(datetime(2015, 6, 22, 14, 0, 0, tzinfo=UTC).timestamp())
    t_d3 = int(datetime(2015, 6, 23, 14, 0, 0, tzinfo=UTC).timestamp())
    days: dict = {}
    specs = [
        ("2015-06-19", t_d1, "6JU5", "2015-09", "active", 1_000, 8_700_000, 8_700_000, 40.0),
        ("2015-06-22", t_d2, "6JU5", "2015-09", "active", 500, 8_700_000, 8_700_500, float("nan")),
        ("2015-06-23", t_d3, None, None, "abstain", 500, 0, 0, float("nan")),
    ]
    for day, start_s, sym, deliv, status, tick, px0, px1, rsi_val in specs:
        if sym is not None:
            folder = root / "6J" / day
            folder.mkdir(parents=True)
            raw = np.zeros((n, 6), np.int64)
            raw[:, :4] = px0
            raw[-1, 1] = px1
            raw[-1, 3] = px1
            raw[:, 4] = 2
            raw[:, 5] = 0
            path = folder / "rows.npz"
            rsi_arr = np.full(n, rsi_val, np.float64)
            np.savez(path, raw=raw, candle_1m=raw, rsi_15=rsi_arr)
            rows_sha = digest(path)
        else:
            rows_sha = None
        days[day] = dict(
            day=day,
            id=day,
            rows_sha=rows_sha,
            segments=[[start_s * SECOND, (start_s + n) * SECOND]],
            first=1,
            symbol=sym,
            delivery=deliv,
            status=status,
            reason="retain" if sym else "no_prior_session",
            previous=None,
            pending=None,
            first_other_opens={},
            tick=tick,
            warmed=[],
        )
    seal = dict(
        format=FORMAT,
        product="6J",
        edition=second_data.calendar_edition(),
        code=second_data.calendar_code(),
        days=days,
        features={"rsi_15": dict(unit="index", description="RSI 15m", readiness="15 closes")},
    )
    pin = fingerprint(seal)
    (root / "6J" / (pin + ".json")).write_text(json.dumps(seal))
    (root / "6J" / "current").write_text(pin)
    pins = {"6J": pin}

    # 1. Mixed tick regime (0.000001 -> 0.0000005): tick_size is None (no single tick unit),
    #    yet Markdown still formats 0.0087005 and Net 0.0000005 at 7 decimals.
    mixed = second_inspect.inspect_window(
        root,
        "6J",
        t_d1,
        t_d2 + n,
        ["rsi_15"],
        at=t_d2 + n,
        where="rsi_15 < 50",
        pins=pins,
        include_events=False,
    )
    assert mixed["price"]["tick_size"] is None
    assert mixed["price"]["net_ticks"] is None
    assert mixed["point"]["where_defined"] is False
    assert mixed["point"]["where_match"] is None
    md_mixed = second_inspect.format_inspect_markdown(mixed)
    assert "0.0087005" in md_mixed
    assert "0.0000005" in md_mixed
    assert "ticks)" not in md_mixed
    assert "`unevaluable` (missing input)" in md_mixed

    # 2. Ineligible (abstain) second reports where_defined=False, where_match=None,
    #    and Markdown reports `unevaluable` (ineligible second).
    abstain_pt = second_inspect.read_point(
        root, "6J", t_d3 + 1, ["rsi_15"], pins=pins, where="rsi_15 < 50"
    )
    assert abstain_pt is not None
    assert abstain_pt["where_defined"] is False
    assert abstain_pt["where_match"] is None
    abstain_rep = second_inspect.inspect_window(
        root,
        "6J",
        t_d3,
        t_d3 + n,
        ["rsi_15"],
        at=t_d3 + 1,
        where="rsi_15 < 50",
        pins=pins,
        include_events=False,
    )
    assert "`unevaluable` (ineligible second)" in second_inspect.format_inspect_markdown(
        abstain_rep
    )

    # 3. Active second with finite value reports where_defined=True and boolean where_match.
    active_pt = second_inspect.read_point(
        root, "6J", t_d1 + 1, ["rsi_15"], pins=pins, where="rsi_15 < 50"
    )
    assert active_pt is not None
    assert active_pt["where_defined"] is True
    assert active_pt["where_match"] is True
    assert active_pt["tick_size"] == 1_000 / PX


def test_annotations_http_csrf_gate_and_roundtrip(tmp_path, monkeypatch):
    """POST and DELETE /api/seconds/annotations require X-Research-Client over HTTP."""
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from backtest_runner import bar_cli

    root, pins, day1_start, _ = _build_fixture(tmp_path)
    ann_path = tmp_path / "annotations.jsonl"
    monkeypatch.setattr(second_data, "STORE", root)
    monkeypatch.setattr(second_annotations, "STORE", root)
    monkeypatch.setattr(second_annotations, "ANNOTATIONS", ann_path)
    monkeypatch.setattr(second_inspect, "STORE", root)
    monkeypatch.setattr(second_inspect, "ANNOTATIONS", ann_path)

    server = ThreadingHTTPServer(("127.0.0.1", 0), bar_cli.BarHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}/api/seconds/annotations"
    payload = json.dumps(
        dict(
            product="GC",
            tag="csrf_check",
            polarity="positive",
            note="Via HTTP",
            start=day1_start,
            end=day1_start + 60,
            at=day1_start + 45,
            columns=["rsi_15"],
            pins=pins,
        )
    ).encode()
    try:
        # Missing and incorrect headers must be rejected with 400 and leave no file.
        for headers in (
            {"Content-Type": "application/json"},
            {"Content-Type": "application/json", bar_cli.WRITE_HEADER: "wrong-client"},
        ):
            with pytest.raises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(
                    urllib.request.Request(base, data=payload, method="POST", headers=headers)
                )
            assert err.value.code == 400
        assert not ann_path.exists()

        # Valid header saves with a client-supplied stable id and is idempotent on retry.
        client_id = "0123456789abcdef"
        idempotent_payload = json.dumps({**json.loads(payload), "id": client_id}).encode()
        good = {"Content-Type": "application/json", bar_cli.WRITE_HEADER: "research-web"}
        with urllib.request.urlopen(
            urllib.request.Request(base, data=idempotent_payload, method="POST", headers=good)
        ) as resp:
            created = json.load(resp)
        assert created["id"] == client_id
        # Retrying the identical payload with the same client id returns the existing record.
        with urllib.request.urlopen(
            urllib.request.Request(base, data=idempotent_payload, method="POST", headers=good)
        ) as resp:
            retried = json.load(resp)
        assert retried == created
        with urllib.request.urlopen(f"{base}?product=GC") as resp:
            listed = json.load(resp)["annotations"]
        assert [a["id"] for a in listed] == [client_id]

        # Reusing the same client id with different content returns 409 Conflict.
        conflict_payload = json.dumps(
            {**json.loads(payload), "id": client_id, "note": "Different note"}
        ).encode()
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(
                urllib.request.Request(base, data=conflict_payload, method="POST", headers=good)
            )
        assert err.value.code == 409

        # Invalid client id returns 400.
        bad_id_payload = json.dumps({**json.loads(payload), "id": "not-valid-id!"}).encode()
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(
                urllib.request.Request(base, data=bad_id_payload, method="POST", headers=good)
            )
        assert err.value.code == 400

        # DELETE without or with wrong header must be rejected and leave record intact.
        del_url = f"{base}?id={created['id']}"
        for headers in ({}, {bar_cli.WRITE_HEADER: "wrong-client"}):
            with pytest.raises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(
                    urllib.request.Request(del_url, method="DELETE", headers=headers)
                )
            assert err.value.code == 400
        with urllib.request.urlopen(f"{base}?product=GC") as resp:
            assert len(json.load(resp)["annotations"]) == 1

        # DELETE with valid header removes record and reads back empty.
        with urllib.request.urlopen(
            urllib.request.Request(
                del_url, method="DELETE", headers={bar_cli.WRITE_HEADER: "research-web"}
            )
        ) as resp:
            assert json.load(resp)["deleted"] == created["id"]
        with urllib.request.urlopen(f"{base}?product=GC") as resp:
            assert json.load(resp)["annotations"] == []
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.slow
def test_seconds_ai_explorer_in_the_browser(tmp_path, monkeypatch):
    """Browser test: pinned off-bucket readout, revision-pinned reopen, compare staleness."""
    import os
    import shutil
    import signal
    import socket
    import subprocess
    import threading
    import time
    from http.server import ThreadingHTTPServer
    from pathlib import Path

    from backtest_runner import bar_cli
    from strategy_core.native_pivots import RECORD

    web = Path(__file__).resolve().parents[2] / "research-web"
    script = web / "tests" / "seconds-ai.mjs"
    node, pnpm = shutil.which("node"), shutil.which("pnpm")
    if not node or not pnpm or not (web / "node_modules" / "playwright-core").exists():
        pytest.skip("Node, pnpm or the research-web dependencies are not installed")

    root, pins_a, day1_start, day2_start = _build_fixture(tmp_path)
    rev_a = pins_a["GC"]
    # Publish a second revision B with genuinely shifted rsi_15 (+10) and pivots.npz sidecars.
    manifest_a = json.loads((root / "GC" / (rev_a + ".json")).read_text())
    manifest_b = json.loads(json.dumps(manifest_a))
    for day in ("2021-11-22", "2021-11-23"):
        src = root / "GC" / day / "rows.npz"
        dst_id = day + "-b"
        dst_dir = root / "GC" / dst_id
        dst_dir.mkdir(parents=True)
        dst = dst_dir / "rows.npz"
        with np.load(src, allow_pickle=False) as saved:
            arrays = {k: saved[k] for k in saved.files}
        arrays["rsi_15"] = arrays["rsi_15"] + 10.0
        arrays["rsi_60"] = np.clip(arrays["rsi_15"] + 4.0, 5.0, 95.0)
        np.savez(dst, **arrays)
        pivots_dst = dst_dir / "pivots.npz"
        if day == "2021-11-22":
            p_hi_1 = np.array(
                [
                    (
                        (day1_start + 8) * SECOND,
                        (day1_start + 4) * SECOND,
                        (day1_start + 8) * SECOND,
                        1800.8,
                        0.2,
                        1,
                    )
                ],
                dtype=RECORD,
            )
            p_lo_1 = np.array(
                [
                    (
                        (day1_start + 4) * SECOND,
                        (day1_start + 2) * SECOND,
                        (day1_start + 4) * SECOND,
                        1799.8,
                        0.2,
                        -1,
                    )
                ],
                dtype=RECORD,
            )
            p_hi = np.array(
                [
                    (
                        (day1_start + 25) * SECOND,
                        (day1_start + 15) * SECOND,
                        (day1_start + 25) * SECOND,
                        1801.0,
                        0.2,
                        1,
                    )
                ],
                dtype=RECORD,
            )
            p_lo = np.array(
                [
                    (
                        (day1_start + 45) * SECOND,
                        (day1_start + 35) * SECOND,
                        (day1_start + 45) * SECOND,
                        1825.0,
                        0.2,
                        1,
                    )
                ],
                dtype=RECORD,
            )
            r_hi = np.array(
                [
                    (
                        (day1_start + 38) * SECOND,
                        (day1_start + 30) * SECOND,
                        (day1_start + 38) * SECOND,
                        56.0,
                        4.0,
                        1,
                    )
                ],
                dtype=RECORD,
            )
            r_lo = np.array(
                [
                    (
                        (day1_start + 22) * SECOND,
                        (day1_start + 15) * SECOND,
                        (day1_start + 22) * SECOND,
                        38.0,
                        4.0,
                        -1,
                    )
                ],
                dtype=RECORD,
            )
        else:
            p_hi_1 = p_lo_1 = p_hi = p_lo = r_hi = r_lo = np.empty(0, dtype=RECORD)
        np.savez_compressed(
            pivots_dst,
            price_high_1=p_hi_1,
            price_low_1=p_lo_1,
            price_high_15=p_hi,
            price_low_15=p_lo,
            rsi_high_15=r_hi,
            rsi_low_15=r_lo,
        )
        manifest_b["days"][day]["id"] = dst_id
        manifest_b["days"][day]["rows_sha"] = digest(dst)
        manifest_b["days"][day]["pivots_sha"] = digest(pivots_dst)
    manifest_b["features"]["rsi_60"] = dict(
        unit="index",
        description="Wilder RSI(14) of 60-minute closes",
        readiness="15 closes",
    )
    rev_b = fingerprint(manifest_b)
    (root / "GC" / (rev_b + ".json")).write_text(json.dumps(manifest_b))
    (root / "GC" / "current").write_text(rev_b)

    runs_root = tmp_path / "second-runs"
    run_id = "replay-fixture-1"
    run_dir = runs_root / run_id
    run_dir.mkdir(parents=True)
    tick = int(0.1 * PX)
    (run_dir / "run.json").write_text(
        json.dumps(
            dict(
                format="second-rule.v1",
                mode="replay",
                spec=dict(
                    product="GC",
                    pins={"GC": rev_b},
                    condition="rsi_low_class_15 = 1",
                    inputs=["rsi_15"],
                    start="2021-11-22",
                    end="2021-11-22",
                    horizon_seconds=10,
                    side=1,
                    round_trip_ticks=0.5,
                    stop_vol=1.0,
                    target_vol=2.0,
                ),
                trades=2,
                total_trades=2,
                gross_ticks=2.0,
                net_ticks=1.0,
                win_rate=0.5,
                exit_reasons=dict(target=1, stop=1, time=0),
                cost_ticks=0.5,
            )
        )
    )
    fixture_trades = [
        dict(
            symbol="GCZ1",
            delivery="2021-12",
            tick=tick,
            day="2021-11-22",
            decision_ns=(day1_start + 10) * SECOND,
            entry_ns=(day1_start + 10) * SECOND,
            exit_ns=(day1_start + 20) * SECOND,
            price=int(1800.5 * PX),
            exit_price=int(1800.9 * PX),
            stop_price=int(1800.3 * PX),
            target_price=int(1800.9 * PX),
            exit_reason="target",
            ambiguous=False,
            crossed_unknown=False,
            gross_ticks=4.0,
            net_ticks=3.5,
        ),
        dict(
            symbol="GCZ1",
            delivery="2021-12",
            tick=tick,
            day="2021-11-22",
            decision_ns=(day1_start + 30) * SECOND,
            entry_ns=(day1_start + 30) * SECOND,
            exit_ns=(day1_start + 40) * SECOND,
            price=int(1801.5 * PX),
            exit_price=int(1801.3 * PX),
            stop_price=int(1801.3 * PX),
            target_price=int(1801.9 * PX),
            exit_reason="stop",
            ambiguous=False,
            crossed_unknown=False,
            gross_ticks=-2.0,
            net_ticks=-2.5,
        ),
    ]
    (run_dir / "trades.jsonl").write_text("".join(json.dumps(t) + "\n" for t in fixture_trades))

    ann_path = tmp_path / "annotations.jsonl"
    # Pre-seed two positives (one saved under revision A with no condition!) and one negative.
    saved_a = second_inspect.save_annotation(
        dict(
            product="GC",
            tag="rsi_hl",
            polarity="positive",
            note="Revision A case without condition",
            start=day1_start,
            end=day1_start + 60,
            at=day1_start + 45,
            columns=["rsi_15", "rsi_low_class_15"],
            pins=pins_a,
        ),
        path=ann_path,
        root=root,
    )
    second_inspect.save_annotation(
        dict(
            product="GC",
            tag="rsi_hl",
            polarity="positive",
            note="Second positive",
            start=day1_start,
            end=day1_start + 60,
            at=day1_start + 48,
            columns=["rsi_15", "rsi_low_class_15"],
            pins={"GC": rev_b},
        ),
        path=ann_path,
        root=root,
    )
    neg = second_inspect.save_annotation(
        dict(
            product="GC",
            tag="rsi_hl",
            polarity="negative",
            note="Only negative look-alike",
            start=day2_start,
            end=day2_start + 60,
            at=day2_start + 45,
            columns=["rsi_15", "rsi_low_class_15"],
            pins={"GC": rev_b},
        ),
        path=ann_path,
        root=root,
    )

    monkeypatch.setattr(second_data, "STORE", root)
    monkeypatch.setattr(second_annotations, "STORE", root)
    monkeypatch.setattr(second_annotations, "ANNOTATIONS", ann_path)
    monkeypatch.setattr(second_inspect, "STORE", root)
    monkeypatch.setattr(second_inspect, "ANNOTATIONS", ann_path)
    monkeypatch.setattr(second_runs, "RUNS", runs_root)

    api = ThreadingHTTPServer(("127.0.0.1", 0), bar_cli.BarHandler)
    threading.Thread(target=api.serve_forever, daemon=True).start()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = os.environ | {"RESEARCH_WEB_PORT": str(port), "RESEARCH_API_PORT": str(api.server_port)}
    page = subprocess.Popen(
        [pnpm, "exec", "vite", "--host", "127.0.0.1"],
        cwd=web,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if page.poll() is not None:
                raise RuntimeError(f"Vite exited with {page.returncode}")
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.2)
        run = subprocess.run(
            [
                node,
                str(script),
                f"http://127.0.0.1:{port}",
                rev_a,
                rev_b,
                saved_a["id"],
                neg["id"],
                str(day1_start),
                run_id,
            ],
            cwd=web,
            capture_output=True,
            text=True,
            timeout=120,
        )
    finally:
        os.killpg(page.pid, signal.SIGTERM)
        page.wait(timeout=20)
        api.shutdown()
        api.server_close()
    if run.returncode == 77:
        pytest.skip(run.stderr.strip())
    assert run.returncode == 0, run.stdout + run.stderr


def test_compare_annotations_guards_lookback_deltas_across_delivery_roll(tmp_path):
    """Lookback deltas compute within one delivery and are omitted across a contract roll."""
    root = tmp_path / "seconds"
    tick = int(0.1 * PX)
    t0 = int(datetime(2021, 11, 22, 14, 0, 0, tzinfo=UTC).timestamp())
    n = 30
    days = {}
    # Day 1 is outgoing GCZ1 (2021-12), Day 2 starts immediately after as incoming GCG2 (2022-02).
    for day, start_s, symbol, delivery, rsi_base in (
        ("2021-11-22", t0, "GCZ1", "2021-12", 30.0),
        ("2021-11-23", t0 + n, "GCG2", "2022-02", 60.0),
    ):
        folder = root / "GC" / day
        folder.mkdir(parents=True)
        close = (1800 + np.linspace(0, 1, n)) * PX
        raw = np.zeros((n, 6), np.int64)
        raw[:, 0] = close.astype(np.int64)
        raw[:, 1] = (close + tick).astype(np.int64)
        raw[:, 2] = (close - tick).astype(np.int64)
        raw[:, 3] = close.astype(np.int64)
        raw[:, 4] = 5
        raw[:, 5] = 0
        rsi_15 = rsi_base + np.arange(n, dtype=np.float64)
        path = folder / "rows.npz"
        np.savez(path, raw=raw, candle_1m=raw.copy(), rsi_15=rsi_15)
        days[day] = dict(
            day=day,
            id=day,
            rows_sha=digest(path),
            segments=[[start_s * SECOND, (start_s + n) * SECOND]],
            first=1 if day == "2021-11-22" else n + 1,
            symbol=symbol,
            delivery=delivery,
            status="active",
            reason="retain",
            previous=None,
            pending=None,
            first_other_opens={},
            tick=tick,
            warmed=[],
        )
    seal = dict(
        format=FORMAT,
        product="GC",
        edition=second_data.calendar_edition(),
        days=days,
        features={
            "rsi_15": dict(unit="index", description="RSI 15m", readiness="15 closes"),
        },
    )
    pin = fingerprint(seal)
    (root / "GC" / (pin + ".json")).write_text(json.dumps(seal))
    (root / "GC" / "current").write_text(pin)
    pins = {"GC": pin}
    ann_path = tmp_path / "annotations.jsonl"

    # Example 1: within GCG2 (10s lookback stays inside GCG2).
    within = second_annotations.save_annotation(
        dict(
            product="GC",
            tag="roll_guard",
            polarity="positive",
            start=t0 + n,
            end=t0 + 2 * n,
            at=t0 + n + 20,
            columns=["rsi_15"],
            pins=pins,
        ),
        path=ann_path,
        root=root,
    )
    # Example 2: 5s into GCG2 with 10s lookback lands inside outgoing GCZ1 -> must omit delta!
    across = second_annotations.save_annotation(
        dict(
            product="GC",
            tag="roll_guard",
            polarity="positive",
            start=t0,
            end=t0 + 2 * n,
            at=t0 + n + 5,
            columns=["rsi_15"],
            pins=pins,
        ),
        path=ann_path,
        root=root,
    )

    comp = second_annotations.compare_annotations(
        root,
        "roll_guard",
        path=ann_path,
        product="GC",
        columns=["rsi_15"],
        pins=pins,
        lookback_seconds=10,
    )
    by_id = {ex["id"]: ex for ex in comp["examples"]}
    assert by_id[within["id"]]["deltas"] == {"rsi_15": 10.0}
    assert by_id[across["id"]]["deltas"] == {}


def test_compare_annotations_guards_peer_lookback_deltas_across_peer_roll(tmp_path):
    """Peer deltas are omitted when the peer rolls even if the primary product does not."""
    root = tmp_path / "seconds"
    tick = int(0.1 * PX)
    t0 = int(datetime(2021, 11, 22, 14, 0, 0, tzinfo=UTC).timestamp())
    n = 30

    # GC stays on one continuous active contract across [t0, t0 + 2*n).
    gc_folder = root / "GC" / "2021-11-22"
    gc_folder.mkdir(parents=True)
    gc_raw = np.zeros((2 * n, 6), np.int64)
    gc_raw[:, :4] = int(1800 * PX)
    gc_raw[:, 4] = 5
    gc_rsi = 40.0 + np.arange(2 * n, dtype=np.float64)
    gc_path = gc_folder / "rows.npz"
    np.savez(gc_path, raw=gc_raw, candle_1m=gc_raw.copy(), rsi_15=gc_rsi)
    gc_seal = dict(
        format=FORMAT,
        product="GC",
        edition=second_data.calendar_edition(),
        days={
            "2021-11-22": dict(
                day="2021-11-22",
                id="2021-11-22",
                rows_sha=digest(gc_path),
                segments=[[t0 * SECOND, (t0 + 2 * n) * SECOND]],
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
        },
        features={
            "rsi_15": dict(unit="index", description="RSI 15m", readiness="15 closes"),
            "peer_ZN_mom_15": dict(unit="atr", description="ZN 15m mom", readiness="Peer"),
        },
    )
    gc_pin = fingerprint(gc_seal)
    (root / "GC" / f"{gc_pin}.json").write_text(json.dumps(gc_seal))
    (root / "GC" / "current").write_text(gc_pin)

    # ZN rolls at t0 + n from ZNZ1 (2021-12) to ZNH2 (2022-03).
    zn_days = {}
    for day, start_s, sym, deliv, mom_base in (
        ("2021-11-22", t0, "ZNZ1", "2021-12", 1.0),
        ("2021-11-23", t0 + n, "ZNH2", "2022-03", 50.0),
    ):
        zfolder = root / "ZN" / day
        zfolder.mkdir(parents=True)
        zraw = np.zeros((n, 6), np.int64)
        zraw[:, :4] = int(130 * PX)
        zraw[:, 4] = 5
        zmom = mom_base + np.arange(n, dtype=np.float64) * 0.5
        zpath = zfolder / "rows.npz"
        np.savez(zpath, raw=zraw, candle_1m=zraw.copy(), mom_15=zmom)
        zn_days[day] = dict(
            day=day,
            id=day,
            rows_sha=digest(zpath),
            segments=[[start_s * SECOND, (start_s + n) * SECOND]],
            first=1 if day == "2021-11-22" else n + 1,
            symbol=sym,
            delivery=deliv,
            status="active",
            reason="retain",
            previous=None,
            pending=None,
            first_other_opens={},
            tick=tick,
            warmed=[],
        )
    zn_seal = dict(
        format=FORMAT,
        product="ZN",
        edition=second_data.calendar_edition(),
        days=zn_days,
        features={
            "mom_15": dict(unit="atr", description="ZN 15m mom", readiness="15 closes"),
        },
    )
    zn_pin = fingerprint(zn_seal)
    (root / "ZN" / f"{zn_pin}.json").write_text(json.dumps(zn_seal))
    (root / "ZN" / "current").write_text(zn_pin)

    pins = {"GC": gc_pin, "ZN": zn_pin}
    ann_path = tmp_path / "annotations.jsonl"

    # At t0 + n + 5 with 10s lookback: GC stays on GCZ1, ZN crosses ZNZ1 -> ZNH2.
    peer_cross = second_annotations.save_annotation(
        dict(
            product="GC",
            tag="peer_roll_guard",
            polarity="positive",
            start=t0,
            end=t0 + 2 * n,
            at=t0 + n + 5,
            columns=["rsi_15", "peer_ZN_mom_15"],
            pins=pins,
        ),
        path=ann_path,
        root=root,
    )
    # At t0 + n + 20 with 10s lookback: both GC (GCZ1) and ZN (ZNH2) stay on one contract.
    peer_same = second_annotations.save_annotation(
        dict(
            product="GC",
            tag="peer_roll_guard",
            polarity="positive",
            start=t0,
            end=t0 + 2 * n,
            at=t0 + n + 20,
            columns=["rsi_15", "peer_ZN_mom_15"],
            pins=pins,
        ),
        path=ann_path,
        root=root,
    )

    comp = second_annotations.compare_annotations(
        root,
        "peer_roll_guard",
        path=ann_path,
        product="GC",
        columns=["rsi_15", "peer_ZN_mom_15"],
        pins=pins,
        lookback_seconds=10,
    )
    by_id = {ex["id"]: ex for ex in comp["examples"]}
    assert by_id[peer_cross["id"]]["deltas"] == {"rsi_15": 10.0}
    assert by_id[peer_same["id"]]["deltas"] == {"rsi_15": 10.0, "peer_ZN_mom_15": 5.0}


def test_delete_method_scoped_to_bar_handler_only():
    """Legacy server.Handler stays GET/POST only while BarHandler accepts DELETE."""
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from backtest_runner import api_server, bar_cli, json_server, server

    assert bar_cli.BarHandler is api_server.BarHandler
    assert not hasattr(json_server.JsonHandler, "do_DELETE")
    assert not hasattr(server.Handler, "do_DELETE")
    assert hasattr(api_server.BarHandler, "do_DELETE")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{srv.server_port}/api/runs", method="DELETE"
        )
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req, timeout=5)
        assert err.value.code == 501
    finally:
        srv.shutdown()
        srv.server_close()

    # BarHandler itself must reject DELETE on every path except `/api/seconds/annotations`.
    bar_srv = ThreadingHTTPServer(("127.0.0.1", 0), api_server.BarHandler)
    threading.Thread(target=bar_srv.serve_forever, daemon=True).start()
    try:
        for forbidden_path in (
            "/api/panel/catalog",
            "/api/seconds/catalog",
            "/api/catalog",
            "/api/seconds/annotations;extra?id=abcdef012345",
        ):
            req = urllib.request.Request(
                f"http://127.0.0.1:{bar_srv.server_port}{forbidden_path}", method="DELETE"
            )
            with pytest.raises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(req, timeout=5)
            assert err.value.code == 404
    finally:
        bar_srv.shutdown()
        bar_srv.server_close()


def test_find_point_and_inspect_agree_on_temporal_crossover_at_window_start(tmp_path):
    root, pins, _, _ = _build_fixture(tmp_path)
    # In _build_fixture, rsi_15 on 2021-11-22 drops to 28 at idx 15 then rises past 30.
    expr = "was_true(rsi_15 < 30, 5); crossed_above(rsi_15, 30)"
    found = second_find.find_condition(root, "GC", expr, pins=pins)
    assert found["total_stretches"] >= 1
    first = found["stretches"][0]
    cross_t = first["start"]

    # Point inspection at the exact crossover second must agree with Find.
    pt = second_inspect.read_point(root, "GC", cross_t, ["rsi_15"], pins=pins, where=expr)
    assert pt["where_defined"] is True
    assert pt["where_match"] is True

    # Window inspection whose first included decision in (start, end] is cross_t itself
    # must still evaluate causally over the full clearing date and match at cross_t.
    insp = second_inspect.inspect_window(
        root,
        "GC",
        cross_t - 1,
        cross_t + 10,
        ["rsi_15"],
        at=cross_t,
        pins=pins,
        where=expr,
    )
    assert insp["point"]["where_defined"] is True
    assert insp["point"]["where_match"] is True
    assert insp["condition"]["matched_seconds"] >= 1
    assert insp["condition"]["stretches"][0]["start"] == cross_t


def test_inspect_and_annotation_preserve_overlays_and_run_pins(tmp_path):
    """Snapshot (`inspect`) and Casebook links must preserve `pv`, `run`, and run pins."""
    from backtest_runner.json_server import Conflict

    root, pins_gc, day1_start, _ = _build_fixture(tmp_path)
    # Publish a peer ES dataset required by the replay run (even though columns omit peer_ES_*).
    n = 60
    ends_ns = np.arange(day1_start + 1, day1_start + n + 1, dtype=np.int64) * SECOND
    raw = np.zeros((n, 6), dtype=np.int64)
    raw[:, :4] = int(4700.0 * PX)
    raw[:, 4] = 5
    es_dir = root / "ES" / "days"
    es_dir.mkdir(parents=True)
    es_path = es_dir / "es_day1.npz"
    np.savez_compressed(
        es_path,
        ends=ends_ns,
        raw=raw,
        eligible=np.ones(n, dtype=bool),
        mom_60=np.ones(n, dtype=np.float32),
    )
    es_seal = dict(
        format="seconds.v1",
        product="ES",
        edition=second_data.calendar_edition(),
        calendar_code={},
        code={},
        input_version=1,
        days={
            "2021-11-22": dict(
                id="es_day1",
                status="active",
                reason=None,
                symbol="ESZ1",
                delivery="2021-12",
                previous=None,
                pending=None,
                tick=int(0.25 * PX),
                segments=[[day1_start * SECOND, (day1_start + n) * SECOND]],
                rows_sha=digest(es_path),
            )
        },
        features={"mom_60": dict(unit="atr", description="ES 60m mom", readiness="Valid")},
    )
    es_pin = fingerprint(es_seal)
    (root / "ES" / (es_pin + ".json")).write_text(json.dumps(es_seal))
    (root / "ES" / "current").write_text(es_pin)
    all_pins = {"GC": pins_gc["GC"], "ES": es_pin}

    runs_root = tmp_path / "runs"
    run_id = "peer-replay-1"
    run_dir = runs_root / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(
        json.dumps(
            dict(
                format="second-rule.v1",
                mode="replay",
                spec=dict(
                    product="GC",
                    pins=all_pins,
                    condition="rsi_low_class_15 = 1; peer_ES_mom_60 > 0",
                    inputs=["rsi_15"],
                    start="2021-11-22",
                    end="2021-11-22",
                    horizon_seconds=10,
                    side=1,
                    round_trip_ticks=0.5,
                ),
                trades=0,
                gross_ticks=0.0,
                net_ticks=0.0,
                win_rate=None,
                cost_ticks=0.5,
            )
        )
    )
    (run_dir / "trades.jsonl").write_text("")

    # Snapshot route with pv=15 and run=peer-replay-1 keeps both overlays AND the peer ES pin.
    inspect_query = {
        "product": ["GC"],
        "start": [str(day1_start)],
        "end": [str(day1_start + n)],
        "step": ["5"],
        "candle": ["1m"],
        "columns": ["rsi_15"],
        "at": [str(day1_start + 30)],
        "pv": ["15"],
        "run": [run_id],
        "pins": [json.dumps(all_pins)],
        "origin": ["http://localhost:4400"],
    }
    insp = second_data.route("inspect", inspect_query, root=root, runs_root=runs_root)
    assert insp["meta"]["pivots"] == 15
    assert insp["meta"]["run"] == run_id
    assert insp["meta"]["pins"] == all_pins
    parsed_snap = second_inspect.parse_explorer_url(insp["meta"]["explorer_url"])
    assert parsed_snap["pivots"] == 15
    assert parsed_snap["run"] == run_id
    assert parsed_snap["pins"] == all_pins
    assert "pv=15" in insp["meta"]["inspect_command"]
    assert f"run={run_id}" in insp["meta"]["inspect_command"]

    # Casebook POST preserves pv, run, and peer ES pin deterministically from submitted pins.
    ann_path = tmp_path / "annotations.jsonl"
    body = dict(
        id="abcdef012345",
        product="GC",
        tag="overlay_check",
        polarity="positive",
        note="With pivots and replay",
        start=day1_start,
        end=day1_start + n,
        at=day1_start + 30,
        candle="1m",
        step=5,
        columns=["rsi_15"],
        pivots=15,
        run=run_id,
        pins=all_pins,
    )
    saved = second_data.route(
        "annotations",
        {},
        root=root,
        method="POST",
        body=body,
        annotations_path=ann_path,
        runs_root=runs_root,
    )
    assert saved["pivots"] == 15
    assert saved["run"] == run_id
    assert saved["pins"] == all_pins
    parsed_ann = second_inspect.parse_explorer_url(saved["explorer_url"])
    assert parsed_ann["pivots"] == 15
    assert parsed_ann["run"] == run_id
    assert parsed_ann["pins"] == all_pins

    # Corrupt the replay ledger on disk: retrying the identical annotation id must remain
    # idempotent (returning the original record, no 409 Conflict and no duplicate), Snapshot
    # must still preserve all submitted pins, and a first save while unavailable must commit
    # deterministically with the same pins.
    saved_run_json = (run_dir / "run.json").read_text()
    (run_dir / "run.json").write_text("{corrupt")
    (run_dir / "trades.jsonl").write_text("{corrupt\n")

    retry_during_outage = second_data.route(
        "annotations",
        {},
        root=root,
        method="POST",
        body=body,
        annotations_path=ann_path,
        runs_root=runs_root,
    )
    assert retry_during_outage == saved
    assert len(second_inspect.list_annotations(ann_path)) == 1

    insp_during_outage = second_data.route("inspect", inspect_query, root=root, runs_root=runs_root)
    assert insp_during_outage["meta"]["pins"] == all_pins
    assert insp_during_outage["meta"]["explorer_url"] == insp["meta"]["explorer_url"]

    outage_body = {**body, "id": "abcdef012349", "note": "First save while ledger corrupt"}
    saved_during_outage = second_data.route(
        "annotations",
        {},
        root=root,
        method="POST",
        body=outage_body,
        annotations_path=ann_path,
        runs_root=runs_root,
    )
    assert saved_during_outage["pins"] == all_pins
    assert saved_during_outage["pivots"] == 15
    assert saved_during_outage["run"] == run_id

    # Restore the replay ledger and retry both ids: both remain idempotent with 2 records total.
    (run_dir / "run.json").write_text(saved_run_json)
    (run_dir / "trades.jsonl").write_text("")
    assert (
        second_data.route(
            "annotations",
            {},
            root=root,
            method="POST",
            body=body,
            annotations_path=ann_path,
            runs_root=runs_root,
        )
        == saved
    )
    assert (
        second_data.route(
            "annotations",
            {},
            root=root,
            method="POST",
            body=outage_body,
            annotations_path=ann_path,
            runs_root=runs_root,
        )
        == saved_during_outage
    )
    assert len(second_inspect.list_annotations(ann_path)) == 2

    # Actual changes to pivots, run, or submitted pins on an existing id still raise Conflict.
    for mutated in (
        {**body, "pivots": 60},
        {**body, "run": "other-replay-2"},
        {**body, "pins": {"GC": pins_gc["GC"]}},
        {**body, "pins": {"GC": pins_gc["GC"], "ES": "f" * 64}},
    ):
        with pytest.raises(Conflict):
            second_data.route(
                "annotations",
                {},
                root=root,
                method="POST",
                body=mutated,
                annotations_path=ann_path,
                runs_root=runs_root,
            )
    with pytest.raises(ValueError, match="Pivot overlay frame"):
        second_data.route(
            "annotations",
            {},
            root=root,
            method="POST",
            body={**body, "id": "abcdef012346", "pivots": 5},
            annotations_path=ann_path,
            runs_root=runs_root,
        )
    with pytest.raises(ValueError, match="Invalid replay run id"):
        second_data.route(
            "annotations",
            {},
            root=root,
            method="POST",
            body={**body, "id": "abcdef012347", "run": "../bad"},
            annotations_path=ann_path,
            runs_root=runs_root,
        )
    with pytest.raises(ValueError, match="Invalid dataset pins"):
        second_data.route(
            "annotations",
            {},
            root=root,
            method="POST",
            body={**body, "id": "abcdef012348", "pins": {"GC": pins_gc["GC"], "ES": "not-a-sha"}},
            annotations_path=ann_path,
            runs_root=runs_root,
        )


def test_inspect_rejects_focus_after_window_end(tmp_path, monkeypatch, capsys):
    """Direct inspect_window, /api/seconds/inspect, and CLI must reject `at > end`."""
    import sys

    from backtest_runner import bar_cli

    root, pins, day1_start, _ = _build_fixture(tmp_path)
    # Direct Python call: at > end rejected, at == end allowed.
    with pytest.raises(ValueError, match="cannot be after window"):
        second_inspect.inspect_window(
            root,
            "GC",
            day1_start,
            day1_start + 44,
            ["rsi_15"],
            at=day1_start + 45,
            pins=pins,
            include_events=False,
        )
    at_end = second_inspect.inspect_window(
        root,
        "GC",
        day1_start,
        day1_start + 44,
        ["rsi_15"],
        at=day1_start + 44,
        pins=pins,
        include_events=False,
    )
    assert at_end["point"]["t"] == day1_start + 44
    assert second_inspect.parse_explorer_url(at_end["meta"]["explorer_url"])["at"] == (
        day1_start + 44
    )

    # HTTP route /api/seconds/inspect rejects at > end.
    with pytest.raises(ValueError, match="cannot be after window"):
        second_data.route(
            "inspect",
            {
                "product": ["GC"],
                "start": [str(day1_start)],
                "end": [str(day1_start + 44)],
                "columns": ["rsi_15"],
                "at": [str(day1_start + 45)],
                "pins": [json.dumps(pins)],
            },
            root=root,
        )

    # CLI `second-inspect --url ... --end <earlier>` rejects URL-derived `at > end`.
    url_with_at_45 = second_inspect.build_explorer_url(
        product="GC",
        start=day1_start,
        end=day1_start + 50,
        columns=["rsi_15"],
        at=day1_start + 45,
        pivots=15,
        pins=pins,
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "research",
            "second-inspect",
            "--store",
            str(root),
            "--url",
            url_with_at_45,
            "--end",
            str(day1_start + 44),
        ],
    )
    with pytest.raises(SystemExit) as exc:
        bar_cli.main()
    assert exc.value.code == 1
    assert "cannot be after window" in capsys.readouterr().err

    # CLI with --end equal to URL-derived `at` succeeds and preserves overlays & cutoff.
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "research",
            "second-inspect",
            "--store",
            str(root),
            "--url",
            url_with_at_45,
            "--end",
            str(day1_start + 45),
            "--format",
            "json",
        ],
    )
    bar_cli.main()
    cli_report = json.loads(capsys.readouterr().out)
    assert cli_report["meta"]["end"] == day1_start + 45
    assert cli_report["point"]["t"] == day1_start + 45
    parsed_cli = second_inspect.parse_explorer_url(cli_report["meta"]["explorer_url"])
    assert parsed_cli["end"] == day1_start + 45
    assert parsed_cli["at"] == day1_start + 45
    assert parsed_cli["pivots"] == 15
