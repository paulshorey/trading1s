import json
from datetime import UTC, datetime

import numpy as np
import pytest
from backtest_runner import second_data, second_inspect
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
    assert parsed["pins"] == pins
    assert second_inspect.parse_utc("2021-11-22 14:00:00 UTC") == 1637589600
    assert second_inspect.parse_utc("2021-11-22T14:00:00Z") == 1637589600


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


def test_annotations_crud_development_guard_and_generalization(tmp_path):
    root, pins, day1_start, day2_start = _build_fixture(tmp_path)
    ann_path = tmp_path / "annotations.jsonl"
    # Post-2022 confirmation/holdout timestamps must be rejected.
    with pytest.raises(ValueError, match="development"):
        second_inspect.save_annotation(
            dict(
                product="GC",
                tag="rsi_hl",
                polarity="positive",
                start=int(datetime(2023, 2, 1, 14, 0, tzinfo=UTC).timestamp()),
                end=int(datetime(2023, 2, 1, 15, 0, tzinfo=UTC).timestamp()),
                at=int(datetime(2023, 2, 1, 14, 30, tzinfo=UTC).timestamp()),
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
    assert "Pattern Comparison" in comp["markdown"]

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
