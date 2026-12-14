import json
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from http.server import ThreadingHTTPServer

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from backtest_runner import api_server, bar_cli, second_audit, second_data
from backtest_runner.feature_archive import fingerprint
from backtest_runner.second_archive import FORMAT
from backtest_runner.session_pilot import digest
from strategy_core.market import PX, SECOND


def _write_parquet_rows(path, arrays: dict[str, np.ndarray]):
    cols = {}
    for k, arr in arrays.items():
        if arr.ndim == 2:
            for j in range(arr.shape[1]):
                cols[f"{k}_{j}"] = pa.array(arr[:, j])
        else:
            cols[k] = pa.array(arr)
    pq.write_table(pa.table(cols), path)


def _build_synthetic_store(tmp_path, *, rows_format="parquet"):
    """Build a hermetic synthetic store with GC (parquet/npz) + ES (peer) + a confirmation day."""
    root = tmp_path / "seconds"
    tick = int(0.1 * PX)
    n = 120
    rng = np.random.default_rng(101)

    day_specs = [
        ("2021-11-22", int(datetime(2021, 11, 22, 14, 0, 0, tzinfo=UTC).timestamp()), "active"),
        ("2021-11-23", int(datetime(2021, 11, 23, 14, 0, 0, tzinfo=UTC).timestamp()), "active"),
        ("2021-11-24", int(datetime(2021, 11, 24, 14, 0, 0, tzinfo=UTC).timestamp()), "post_roll"),
        ("2023-06-01", int(datetime(2023, 6, 1, 14, 0, 0, tzinfo=UTC).timestamp()), "active"),
    ]

    # Build ES peer product first
    es_days = {}
    for idx_day, (day, start_s, status) in enumerate(day_specs[:2]):
        folder = root / "ES" / day
        folder.mkdir(parents=True)
        close = (4500 + np.linspace(0, 2, n)) * PX
        raw = np.zeros((n, 6), np.int64)
        raw[:, 0:4] = close.astype(np.int64)[:, None]
        raw[:, 4] = 10
        raw[:, 5] = 0
        mom_60 = rng.normal(0.0, 1.0, size=n)
        path = folder / "rows.npz"
        np.savez(path, raw=raw, mom_60=mom_60)
        es_days[day] = dict(
            day=day,
            id=day,
            rows_sha=digest(path),
            rows_format="npz",
            segments=[[start_s * SECOND, (start_s + n) * SECOND]],
            first=idx_day * n + 1,
            symbol="ESZ1",
            delivery="2021-12",
            status=status,
            reason="retain",
            previous=None,
            pending=None,
            first_other_opens={},
            tick=tick,
            warmed=[],
        )
    es_seal = dict(
        format=FORMAT,
        product="ES",
        edition=second_data.calendar_edition(),
        code=second_data.calendar_code(),
        days=es_days,
        features={
            "mom_60": dict(unit="atr", description="60m momentum", readiness="Valid endpoints"),
        },
    )
    es_pin = fingerprint(es_seal)
    (root / "ES" / (es_pin + ".json")).write_text(json.dumps(es_seal))
    (root / "ES" / "current").write_text(es_pin)

    # Build GC product with Parquet or NPZ storage
    gc_days = {}
    for idx_day, (day, start_s, status) in enumerate(day_specs):
        folder = root / "GC" / day
        folder.mkdir(parents=True)
        close = (1800 + np.linspace(0, 4, n)) * PX
        raw = np.zeros((n, 6), np.int64)
        raw[:, 0:4] = close.astype(np.int64)[:, None]
        raw[:, 4] = 5
        raw[:, 5] = 0

        base_signal = np.sin(np.linspace(0, 6.0, n)) + rng.normal(0.0, 0.05, size=n)
        rsi_15 = 50.0 + 15.0 * base_signal
        rsi_15_dup = -1.0 * rsi_15 + 100.0 + rng.normal(0.0, 0.05, size=n)
        mom_60 = rng.normal(0.0, 1.0, size=n)
        dead_const = np.full(n, 7.5)
        sparse_input = np.full(n, np.nan)
        sparse_input[:12] = rng.normal(0.0, 1.0, size=12)  # 10% valid -> mostly_missing
        low_cov = np.full(n, np.nan)
        low_cov[:60] = rng.normal(0.0, 1.0, size=60)  # 50% valid -> low_coverage

        # On the confirmation day, put unmistakable sentinel values to prove it is never read
        if day == "2023-06-01":
            dead_const = np.linspace(0.0, 100.0, n)

        arrays = dict(
            raw=raw,
            rsi_15=rsi_15,
            rsi_15_dup=rsi_15_dup,
            mom_60=mom_60,
            dead_const=dead_const,
            sparse_input=sparse_input,
            low_cov=low_cov,
        )
        if rows_format == "parquet":
            path = folder / "rows.parquet"
            _write_parquet_rows(path, arrays)
        else:
            path = folder / "rows.npz"
            np.savez(path, **arrays)

        gc_days[day] = dict(
            day=day,
            id=day,
            rows_sha=digest(path),
            rows_format=rows_format,
            segments=[[start_s * SECOND, (start_s + n) * SECOND]],
            first=idx_day * n + 1,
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

    gc_features = {
        "rsi_15": dict(unit="index_0_100", description="RSI 15m", readiness="15 closes"),
        "rsi_15_dup": dict(
            unit="index_0_100", description="Inverted RSI 15m", readiness="15 closes"
        ),
        "mom_60": dict(unit="atr", description="60m momentum", readiness="Valid endpoints"),
        "dead_const": dict(unit="ratio", description="Constant dead input", readiness="Always"),
        "sparse_input": dict(unit="ratio", description="Sparse input", readiness="Rare"),
        "low_cov": dict(unit="ratio", description="Half-covered input", readiness="Half"),
        "open_since": dict(unit="seconds", description="Seconds since open", readiness="Calendar"),
        "peer_ES_mom_60": dict(unit="atr", description="ES 60m momentum", readiness="Peer ES"),
        "peer_SI_mom_60": dict(unit="atr", description="SI 60m momentum", readiness="Peer SI"),
    }
    gc_seal = dict(
        format=FORMAT,
        product="GC",
        edition=second_data.calendar_edition(),
        code=second_data.calendar_code(),
        days=gc_days,
        features=gc_features,
    )
    gc_pin = fingerprint(gc_seal)
    (root / "GC" / (gc_pin + ".json")).write_text(json.dumps(gc_seal))
    (root / "GC" / "current").write_text(gc_pin)

    return root, {"GC": gc_pin, "ES": es_pin}


@pytest.mark.parametrize("rows_format", ["parquet", "npz"])
def test_build_audit_and_load_audit_with_screen_merge(tmp_path, rows_format):
    root, pins = _build_synthetic_store(tmp_path, rows_format=rows_format)
    out_dir = tmp_path / "audits"

    screen_path = tmp_path / "screen.json"
    screen_payload = {
        "kind": "second_screen",
        "period": "development",
        "products": ["GC", "ES"],
        "pins": pins,
        "start": "2021-11-22",
        "end": "2021-11-23",
        "horizons": [300, 900, 3600],
        "rows": [
            {
                "feature": "rsi_15",
                "horizon_seconds": 300,
                "ic": -0.015,
                "se": 0.005,
                "t_stat": -3.0,
                "products": {"GC": -0.02, "ES": -0.01},
                "pooled_products": ["GC", "ES"],
                "requested_products": 2,
                "passed": False,
            },
            {
                "feature": "rsi_15",
                "horizon_seconds": 900,
                "ic": -0.028,
                "se": 0.006,
                "t_stat": -4.6667,
                "products": {"GC": -0.032, "ES": -0.024},
                "pooled_products": ["GC", "ES"],
                "requested_products": 2,
                "passed": True,
            },
            {
                "feature": "rsi_15",
                "horizon_seconds": 3600,
                "ic": -0.041,
                "se": 0.008,
                "t_stat": -5.125,
                "products": {"GC": -0.048, "ES": -0.034},
                "pooled_products": ["GC", "ES"],
                "requested_products": 2,
                "passed": True,
            },
            {
                "feature": "mom_60",
                "horizon_seconds": 3600,
                "ic": 0.004,
                "se": 0.01,
                "t_stat": 0.4,
                "products": {"GC": 0.012, "ES": -0.004},
                "pooled_products": ["GC", "ES"],
                "requested_products": 2,
                "passed": False,
            },
        ],
    }
    screen_path.write_text(json.dumps(screen_payload))

    batch = second_audit.build_audit(
        root,
        ["GC"],
        sample_seconds=2,
        screen_path=screen_path,
        output_dir=out_dir,
    )
    report = batch["products"]["GC"]
    assert report["available"] is True
    assert report["product"] == "GC"
    assert report["pin"] == pins["GC"]
    assert report["period"] == "development"
    # Only the two active development days are sampled (post_roll and 2023-06-01 excluded).
    assert report["active_days"] == 2
    assert report["start_day"] == "2021-11-22"
    assert report["end_day"] == "2021-11-23"
    assert report["sampled_rows"] == 120  # 60 per active day at stride=2

    feats = report["features"]
    # Peer ES is pinned -> audited; peer SI is unpinned -> skipped cleanly
    assert "peer_ES_mom_60" in feats
    assert feats["peer_ES_mom_60"]["status"] == "active"
    assert "peer_SI_mom_60" not in feats
    assert report["skipped_peers"] == ["peer_SI_mom_60"]

    # Calendar clock feature included and active
    assert "open_since" in feats
    assert feats["open_since"]["status"] == "active"

    # Health statuses
    assert feats["dead_const"]["status"] == "dead_constant"
    assert feats["dead_const"]["is_constant"] is True
    assert feats["sparse_input"]["status"] == "mostly_missing"
    assert feats["low_cov"]["status"] == "low_coverage"
    assert feats["rsi_15"]["status"] == "active"

    # Redundancy cluster between rsi_15 and rsi_15_dup (negatively correlated)
    assert feats["rsi_15"]["redundant"] is True
    assert feats["rsi_15"]["top_peer"] == "rsi_15_dup"
    assert feats["rsi_15"]["top_corr"] < -0.95
    assert feats["rsi_15"]["cluster_id"] == feats["rsi_15_dup"]["cluster_id"] == 1
    assert feats["rsi_15"]["cluster_size"] == 2

    # Merged screen metrics (flat convenience + per-horizon attribution)
    assert feats["rsi_15"]["ic_300"] == -0.015
    assert feats["rsi_15"]["t_300"] == -3.0
    assert feats["rsi_15"]["passed_300"] is False
    assert feats["rsi_15"]["ic_900"] == -0.028
    assert feats["rsi_15"]["t_900"] == -4.6667
    assert feats["rsi_15"]["passed_900"] is True
    assert feats["rsi_15"]["ic_3600"] == -0.041
    assert feats["rsi_15"]["t_3600"] == -5.125
    assert feats["rsi_15"]["passed_3600"] is True
    assert feats["rsi_15"]["agree_3600"] == "2/2"
    assert feats["rsi_15"]["passed"] is True
    assert feats["rsi_15"]["passed_horizons"] == [900, 3600]
    assert feats["rsi_15"]["product_ic_3600"] == -0.048
    assert sorted(feats["rsi_15"]["screen_horizons"].keys()) == ["300", "3600", "900"]
    assert feats["rsi_15"]["screen_horizons"]["300"]["passed"] is False
    assert feats["rsi_15"]["screen_horizons"]["900"]["passed"] is True
    assert feats["rsi_15"]["screen_horizons"]["3600"]["product_ic"] == -0.048

    assert feats["mom_60"]["ic_3600"] == 0.004
    assert feats["mom_60"]["agree_3600"] == "1/2"
    assert feats["mom_60"]["passed"] is False
    assert feats["mom_60"]["passed_3600"] is False
    assert feats["mom_60"]["passed_horizons"] == []
    assert feats["mom_60"]["product_ic_3600"] == 0.012
    assert feats["dead_const"]["ic_3600"] is None
    assert feats["dead_const"]["passed"] is None
    assert feats["dead_const"]["screen_horizons"] == {}

    # Persisted atomic file (no unused -latest pointer) & strict pin-matched load_audit
    expected_file = out_dir / f"GC-{pins['GC'][:12]}.json"
    assert expected_file.is_file()
    assert not (out_dir / "GC-latest.json").exists()

    loaded = second_audit.load_audit("GC", pins["GC"], pins=pins, output_dir=out_dir)
    assert loaded["available"] is True
    assert loaded["pin"] == pins["GC"]
    assert loaded["features"]["rsi_15"]["top_peer"] == "rsi_15_dup"

    # Extra unrelated catalog pin does not invalidate the audit
    with_extra = second_audit.load_audit(
        "GC",
        pins["GC"],
        pins={**pins, "CL": "f" * 64},
        output_dir=out_dir,
    )
    assert with_extra["available"] is True

    # Missing peer/screen dependency pin returns available=False
    missing_peer = second_audit.load_audit("GC", pins["GC"], output_dir=out_dir)
    assert missing_peer["available"] is False

    # Mismatched primary pin gracefully returns available=False
    wrong_pin = "0" * 64
    missing = second_audit.load_audit(
        "GC", wrong_pin, pins={"GC": wrong_pin, "ES": pins["ES"]}, output_dir=out_dir
    )
    assert missing == {
        "available": False,
        "product": "GC",
        "pin": wrong_pin,
        "features": {},
    }

    # Missing output directory gracefully returns available=False
    no_dir = second_audit.load_audit(
        "GC", pins["GC"], pins=pins, output_dir=tmp_path / "does-not-exist"
    )
    assert no_dir["available"] is False
    assert no_dir["features"] == {}


def test_development_period_guard_refuses_confirmation_and_holdout(tmp_path):
    root, pins = _build_synthetic_store(tmp_path, rows_format="npz")
    out_dir = tmp_path / "audits"

    with pytest.raises(ValueError, match="development period"):
        second_audit.build_audit(
            root,
            ["GC"],
            end_day="2023-06-01",
            sample_seconds=2,
            output_dir=out_dir,
        )

    with pytest.raises(ValueError, match="holdout"):
        second_audit.build_audit(
            root,
            ["GC"],
            end_day="2026-09-01",
            sample_seconds=2,
            output_dir=out_dir,
        )

    base_valid_screen = {
        "kind": "second_screen",
        "period": "development",
        "products": ["GC", "ES"],
        "pins": pins,
        "start": "2021-11-22",
        "end": "2021-11-23",
        "horizons": [3600],
        "rows": [],
    }

    invalid_screens = [
        ({**base_valid_screen, "period": "confirmation"}, "development"),
        ({k: v for k, v in base_valid_screen.items() if k != "period"}, "development"),
        ({**base_valid_screen, "period": None}, "development"),
        ({**base_valid_screen, "kind": "second_fit"}, "second_screen"),
        (
            {**base_valid_screen, "start": "2023-01-03", "end": "2023-06-30"},
            "development period",
        ),
        ({**base_valid_screen, "start": "2026-09-01", "end": "2026-09-05"}, "holdout"),
        ({**base_valid_screen, "start": "2021-11-23", "end": "2021-11-22"}, "before start"),
    ]
    for idx, (payload, match) in enumerate(invalid_screens):
        bad_screen = tmp_path / f"bad_screen_{idx}.json"
        bad_screen.write_text(json.dumps(payload))
        with pytest.raises(ValueError, match=match):
            second_audit.build_audit(
                root,
                ["GC"],
                sample_seconds=2,
                screen_path=bad_screen,
                output_dir=out_dir,
            )
    assert not out_dir.exists()

    # Persisted non-development / out-of-period audit with matching product+pin is refused on read.
    out_dir.mkdir(parents=True)
    target = out_dir / f"GC-{pins['GC'][:12]}.json"
    tampered_audit = {
        "kind": "second_audit",
        "available": True,
        "product": "GC",
        "pin": pins["GC"],
        "pins": pins,
        "period": "confirmation",
        "start_day": "2023-01-03",
        "end_day": "2023-06-30",
        "sampled_rows": 120,
        "features": {"rsi_15": {"status": "active"}},
    }
    target.write_text(json.dumps(tampered_audit))
    assert (
        second_audit.load_audit("GC", pins["GC"], pins=pins, output_dir=out_dir)["available"]
        is False
    )
    assert (
        second_audit.audit_route({"product": ["GC"]}, root=root, output_dir=out_dir)["available"]
        is False
    )

    # A persisted audit declaring development with confirmation dates is also refused.
    tampered_audit["period"] = "development"
    target.write_text(json.dumps(tampered_audit))
    assert (
        second_audit.load_audit("GC", pins["GC"], pins=pins, output_dir=out_dir)["available"]
        is False
    )

    # Corrected retry succeeds and API subsequently serves only the validated result.
    good_screen = tmp_path / "good_screen.json"
    good_screen.write_text(json.dumps(base_valid_screen))
    second_audit.build_audit(
        root,
        ["GC"],
        sample_seconds=2,
        screen_path=good_screen,
        output_dir=out_dir,
    )
    served = second_audit.audit_route({"product": ["GC"]}, root=root, output_dir=out_dir)
    assert served["available"] is True
    assert served["period"] == "development"
    assert served["start_day"] == "2021-11-22"


def test_strict_dependency_and_screen_pin_matching(tmp_path):
    root, pins = _build_synthetic_store(tmp_path, rows_format="npz")
    out_dir = tmp_path / "audits"

    base_screen = {
        "kind": "second_screen",
        "period": "development",
        "products": ["GC", "ES"],
        "pins": dict(pins),
        "start": "2021-11-22",
        "end": "2021-11-23",
        "horizons": [3600],
        "rows": [],
    }

    # 1. Mismatched primary product pin in screen -> rejected before publishing.
    stale_gc_screen = tmp_path / "stale_gc_screen.json"
    stale_gc_screen.write_text(
        json.dumps({**base_screen, "pins": {"GC": "a" * 64, "ES": pins["ES"]}})
    )
    with pytest.raises(ValueError, match="does not match audit pin"):
        second_audit.build_audit(
            root, ["GC"], sample_seconds=2, screen_path=stale_gc_screen, output_dir=out_dir
        )

    # 2. Screen that omits the audited product -> rejected before publishing.
    es_only_screen = tmp_path / "es_only_screen.json"
    es_only_screen.write_text(
        json.dumps({**base_screen, "products": ["ES"], "pins": {"ES": pins["ES"]}})
    )
    with pytest.raises(ValueError, match="do not include 'GC'"):
        second_audit.build_audit(
            root, ["GC"], sample_seconds=2, screen_path=es_only_screen, output_dir=out_dir
        )

    # 3. Mismatched contributing/dependency pin in screen -> rejected before publishing.
    stale_es_screen = tmp_path / "stale_es_screen.json"
    stale_es_screen.write_text(
        json.dumps({**base_screen, "pins": {"GC": pins["GC"], "ES": "b" * 64}})
    )
    with pytest.raises(ValueError, match="dependency pin for ES"):
        second_audit.build_audit(
            root, ["GC"], sample_seconds=2, screen_path=stale_es_screen, output_dir=out_dir
        )
    assert not out_dir.exists()

    # Build a valid audit with matching GC+ES pins.
    good_screen = tmp_path / "good_screen.json"
    good_screen.write_text(json.dumps(base_screen))
    second_audit.build_audit(
        root, ["GC"], sample_seconds=2, screen_path=good_screen, output_dir=out_dir
    )
    assert (
        second_audit.audit_route({"product": ["GC"]}, root=root, output_dir=out_dir)["available"]
        is True
    )

    # 4. Explicit request with missing peer pin -> unavailable.
    missing_peer_resp = second_audit.audit_route(
        {"product": ["GC"], "pins": [json.dumps({"GC": pins["GC"]})]},
        root=root,
        output_dir=out_dir,
    )
    assert missing_peer_resp["available"] is False

    # 5. Explicit request with changed peer pin while primary pin is unchanged -> unavailable.
    changed_peer_resp = second_audit.audit_route(
        {"product": ["GC"], "pins": [json.dumps({"GC": pins["GC"], "ES": "c" * 64})]},
        root=root,
        output_dir=out_dir,
    )
    assert changed_peer_resp["available"] is False

    # 6. Republish ES to a new revision; default GET without explicit pins becomes unavailable.
    es_seal = json.loads((root / "ES" / f"{pins['ES']}.json").read_text())
    es_seal["features"]["mom_60"]["description"] = "60m momentum v2"
    new_es_pin = fingerprint(es_seal)
    assert new_es_pin != pins["ES"]
    (root / "ES" / f"{new_es_pin}.json").write_text(json.dumps(es_seal))
    (root / "ES" / "current").write_text(new_es_pin)

    after_republish = second_audit.audit_route({"product": ["GC"]}, root=root, output_dir=out_dir)
    assert after_republish["available"] is False

    # 7. Rebuilding against the updated snapshot restores availability cleanly.
    updated_screen = tmp_path / "updated_screen.json"
    updated_screen.write_text(
        json.dumps({**base_screen, "pins": {"GC": pins["GC"], "ES": new_es_pin}})
    )
    second_audit.build_audit(
        root, ["GC"], sample_seconds=2, screen_path=updated_screen, output_dir=out_dir
    )
    recovered = second_audit.audit_route({"product": ["GC"]}, root=root, output_dir=out_dir)
    assert recovered["available"] is True
    assert recovered["pins"]["ES"] == new_es_pin


def test_empty_sample_refused_and_preserves_previous_report(tmp_path):
    root, _ = _build_synthetic_store(tmp_path, rows_format="npz")
    out_dir = tmp_path / "audits"

    # Default sample_seconds=300 yields 0 sampled rows on 2x120s synthetic fixture -> refused.
    with pytest.raises(ValueError, match="No eligible development rows survived sampling"):
        second_audit.build_audit(root, ["GC"], output_dir=out_dir)
    assert not out_dir.exists()

    # Build valid report at sample_seconds=2.
    valid = second_audit.build_audit(root, ["GC"], sample_seconds=2, output_dir=out_dir)
    assert valid["products"]["GC"]["sampled_rows"] == 120
    assert valid["products"]["GC"]["features"]["rsi_15"]["status"] == "active"

    # A subsequent empty-sample rebuild fails and preserves the previous valid report untouched.
    with pytest.raises(ValueError, match="No eligible development rows survived sampling"):
        second_audit.build_audit(root, ["GC"], sample_seconds=300, output_dir=out_dir)
    served = second_audit.audit_route({"product": ["GC"]}, root=root, output_dir=out_dir)
    assert served["available"] is True
    assert served["sampled_rows"] == 120
    assert served["features"]["rsi_15"]["status"] == "active"


def test_per_horizon_screen_pass_and_partial_horizon_metrics(tmp_path):
    root, pins = _build_synthetic_store(tmp_path, rows_format="npz")
    out_dir = tmp_path / "audits"

    screen_path = tmp_path / "horizons_screen.json"
    screen_payload = {
        "kind": "second_screen",
        "period": "development",
        "products": ["GC", "ES"],
        "pins": pins,
        "start": "2021-11-22",
        "end": "2021-11-23",
        "horizons": [60, 300, 900, 3600],
        "rows": [
            # Passing 60s, failing 300s/900s/3600s
            {
                "feature": "mom_60",
                "horizon_seconds": 60,
                "ic": 0.025,
                "t_stat": 5.0,
                "products": {"GC": 0.028, "ES": 0.022},
                "pooled_products": ["GC", "ES"],
                "requested_products": 2,
                "passed": True,
            },
            {
                "feature": "mom_60",
                "horizon_seconds": 3600,
                "ic": -0.001,
                "t_stat": -0.2,
                "products": {"GC": -0.002, "ES": 0.0},
                "pooled_products": ["GC", "ES"],
                "requested_products": 2,
                "passed": False,
            },
            # Strong 300s-only result
            {
                "feature": "low_cov",
                "horizon_seconds": 300,
                "ic": 0.018,
                "t_stat": 3.2,
                "products": {"GC": 0.021, "ES": 0.015},
                "pooled_products": ["GC", "ES"],
                "requested_products": 2,
                "passed": False,
            },
            # 3600s-only result (no 900s row)
            {
                "feature": "rsi_15",
                "horizon_seconds": 3600,
                "ic": -0.041,
                "t_stat": -5.125,
                "products": {"GC": -0.048, "ES": -0.034},
                "pooled_products": ["GC", "ES"],
                "requested_products": 2,
                "passed": True,
            },
        ],
    }
    screen_path.write_text(json.dumps(screen_payload))

    report = second_audit.build_audit(
        root, ["GC"], sample_seconds=2, screen_path=screen_path, output_dir=out_dir
    )["products"]["GC"]
    feats = report["features"]

    # mom_60 passed ONLY at 60s, NOT at 3600s
    assert feats["mom_60"]["passed"] is True
    assert feats["mom_60"]["passed_horizons"] == [60]
    assert feats["mom_60"]["passed_3600"] is False
    assert feats["mom_60"]["screen_horizons"]["60"]["passed"] is True
    assert feats["mom_60"]["screen_horizons"]["3600"]["passed"] is False

    # low_cov has only 300s metrics
    assert list(feats["low_cov"]["screen_horizons"].keys()) == ["300"]
    assert feats["low_cov"]["screen_horizons"]["300"]["t_stat"] == 3.2
    assert feats["low_cov"]["ic_3600"] is None

    # rsi_15 has 3600s-only with product_ic populated independently of 900s
    assert list(feats["rsi_15"]["screen_horizons"].keys()) == ["3600"]
    assert feats["rsi_15"]["ic_900"] is None
    assert feats["rsi_15"]["product_ic_3600"] == -0.048
    assert feats["rsi_15"]["screen_horizons"]["3600"]["product_ic"] == -0.048
    assert feats["rsi_15"]["passed_3600"] is True


def test_broken_explicit_peer_pin_fails_and_preserves_prior_report(tmp_path):
    root, pins = _build_synthetic_store(tmp_path, rows_format="npz")
    out_dir = tmp_path / "audits"

    # 1. Publish a valid report containing peer ES.
    initial = second_audit.build_audit(root, ["GC"], sample_seconds=2, output_dir=out_dir)
    assert "peer_ES_mom_60" in initial["products"]["GC"]["features"]
    assert initial["products"]["GC"]["pins"] == pins

    # 2. Retry with a well-formed but nonexistent ES peer pin -> fails & preserves prior report.
    missing_es_pin = "e" * 64
    with pytest.raises(FileNotFoundError):
        second_audit.build_audit(
            root,
            ["GC"],
            sample_seconds=2,
            pins={"GC": pins["GC"], "ES": missing_es_pin},
            output_dir=out_dir,
        )

    # 3. Retry with an ES manifest whose fingerprint fails verification -> fails & preserves prior.
    bad_es_pin = "d" * 64
    es_seal = json.loads((root / "ES" / f"{pins['ES']}.json").read_text())
    es_seal["features"]["mom_60"]["description"] = "tampered without matching fingerprint"
    (root / "ES" / f"{bad_es_pin}.json").write_text(json.dumps(es_seal))
    with pytest.raises(ValueError, match="Invalid decision dataset"):
        second_audit.build_audit(
            root,
            ["GC"],
            sample_seconds=2,
            pins={"GC": pins["GC"], "ES": bad_es_pin},
            output_dir=out_dir,
        )

    # 4. Original snapshot still serves original peer metrics untouched.
    served = second_audit.audit_route(
        {"product": ["GC"], "pins": [json.dumps(pins)]}, root=root, output_dir=out_dir
    )
    assert served["available"] is True
    assert "peer_ES_mom_60" in served["features"]
    assert served["pins"]["ES"] == pins["ES"]

    # 5. Valid replacement ES revision succeeds and updates read-back.
    es_seal_v2 = json.loads((root / "ES" / f"{pins['ES']}.json").read_text())
    es_seal_v2["features"]["mom_60"]["description"] = "60m momentum v2"
    new_es_pin = fingerprint(es_seal_v2)
    (root / "ES" / f"{new_es_pin}.json").write_text(json.dumps(es_seal_v2))
    updated_pins = {"GC": pins["GC"], "ES": new_es_pin}
    second_audit.build_audit(root, ["GC"], sample_seconds=2, pins=updated_pins, output_dir=out_dir)
    served_v2 = second_audit.audit_route(
        {"product": ["GC"], "pins": [json.dumps(updated_pins)]}, root=root, output_dir=out_dir
    )
    assert served_v2["available"] is True
    assert "peer_ES_mom_60" in served_v2["features"]
    assert served_v2["pins"]["ES"] == new_es_pin

    # 6. An intact older ES manifest lacking mom_60 still skips cleanly AND records ES as a
    #    dependency so switching to a newer ES revision invalidates the cached partial audit.
    es_seal_v3 = json.loads((root / "ES" / f"{pins['ES']}.json").read_text())
    es_seal_v3["features"] = {}
    no_mom_es_pin = fingerprint(es_seal_v3)
    (root / "ES" / f"{no_mom_es_pin}.json").write_text(json.dumps(es_seal_v3))
    skip_dir = tmp_path / "audits-skip"
    old_pins = {"GC": pins["GC"], "ES": no_mom_es_pin}
    skipped = second_audit.build_audit(
        root,
        ["GC"],
        sample_seconds=2,
        pins=old_pins,
        output_dir=skip_dir,
    )["products"]["GC"]
    assert "peer_ES_mom_60" in skipped["skipped_peers"]
    assert skipped["pins"]["ES"] == no_mom_es_pin

    # Reading against the older snapshot serves the skipped-peer audit.
    old_served = second_audit.audit_route(
        {"product": ["GC"], "pins": [json.dumps(old_pins)]}, root=root, output_dir=skip_dir
    )
    assert old_served["available"] is True
    assert "peer_ES_mom_60" in old_served["skipped_peers"]

    # Reading against a newer ES revision that includes mom_60 invalidates the old audit.
    newer_served = second_audit.audit_route(
        {"product": ["GC"], "pins": [json.dumps(pins)]}, root=root, output_dir=skip_dir
    )
    assert newer_served["available"] is False

    # Rebuilding against the newer ES revision restores availability and includes peer_ES_mom_60.
    second_audit.build_audit(root, ["GC"], sample_seconds=2, pins=pins, output_dir=skip_dir)
    rebuilt_served = second_audit.audit_route(
        {"product": ["GC"], "pins": [json.dumps(pins)]}, root=root, output_dir=skip_dir
    )
    assert rebuilt_served["available"] is True
    assert "peer_ES_mom_60" in rebuilt_served["features"]
    assert "peer_ES_mom_60" not in rebuilt_served["skipped_peers"]


def test_screen_provenance_preserves_request_parameters_and_digest(tmp_path):
    root, pins = _build_synthetic_store(tmp_path, rows_format="npz")

    common_base = {
        "kind": "second_screen",
        "period": "development",
        "products": ["GC", "ES"],
        "pins": pins,
        "start": "2021-11-22",
        "end": "2021-11-23",
        "horizons": [3600],
        "units": "horizon volatility units",
        "provenance": {"code": "abc123", "uv_lock": "def456"},
        "rows": [],
    }
    screen_a = tmp_path / "screen_a.json"
    screen_a.write_text(
        json.dumps(
            {
                **common_base,
                "sample_seconds": 60,
                "common_rows": False,
                "min_rows": 500,
                "resamples": 200,
                "seed": 11,
                "request": {"features": None, "sample_seconds": 60, "common_rows": False},
            }
        )
    )
    screen_b = tmp_path / "screen_b.json"
    screen_b.write_text(
        json.dumps(
            {
                **common_base,
                "sample_seconds": 300,
                "common_rows": True,
                "min_rows": 1000,
                "resamples": 400,
                "seed": 22,
                "request": {
                    "features": ["rsi_15", "mom_60"],
                    "sample_seconds": 300,
                    "common_rows": True,
                },
            }
        )
    )

    rep_a = second_audit.build_audit(
        root,
        ["GC"],
        sample_seconds=2,
        threshold=0.925,
        screen_path=screen_a,
        output_dir=tmp_path / "out_a",
    )["products"]["GC"]
    rep_b = second_audit.build_audit(
        root,
        ["GC"],
        sample_seconds=2,
        threshold=0.925,
        screen_path=screen_b,
        output_dir=tmp_path / "out_b",
    )["products"]["GC"]

    assert rep_a["redundancy_threshold"] == 0.925
    assert rep_a["screen"]["sample_seconds"] == 60
    assert rep_a["screen"]["common_rows"] is False
    assert rep_a["screen"]["units"] == "horizon volatility units"
    assert rep_a["screen"]["provenance"] == {"code": "abc123", "uv_lock": "def456"}
    assert rep_b["screen"]["sample_seconds"] == 300
    assert rep_b["screen"]["common_rows"] is True
    assert rep_b["screen"]["request"]["features"] == ["rsi_15", "mom_60"]
    assert rep_a["screen"]["report_sha256"] != rep_b["screen"]["report_sha256"]
    assert len(rep_a["screen"]["report_sha256"]) == 64


def test_unpinned_peer_becoming_available_invalidates_partial_audit(tmp_path):
    root, pins = _build_synthetic_store(tmp_path, rows_format="npz")
    out_dir = tmp_path / "audits"
    gc_only = {"GC": pins["GC"]}

    # 1. Build with GC pinned and ES absent -> succeeds with ES peer skipped.
    partial = second_audit.build_audit(
        root, ["GC"], sample_seconds=2, pins=gc_only, output_dir=out_dir
    )["products"]["GC"]
    assert partial["pins"] == gc_only
    assert "peer_ES_mom_60" in partial["skipped_peers"]
    assert "peer_ES_mom_60" not in partial["features"]

    # 2. GET against the same GC-only snapshot -> available.
    same = second_audit.audit_route(
        {"product": ["GC"], "pins": [json.dumps(gc_only)]}, root=root, output_dir=out_dir
    )
    assert same["available"] is True

    # 3. GET after adding an unrelated CL pin -> still available.
    with_unrelated = second_audit.audit_route(
        {"product": ["GC"], "pins": [json.dumps({**gc_only, "CL": "f" * 64})]},
        root=root,
        output_dir=out_dir,
    )
    assert with_unrelated["available"] is True

    # 4. GET after adding the real ES pin (explicit or default catalog revisions) -> unavailable.
    with_es_explicit = second_audit.audit_route(
        {"product": ["GC"], "pins": [json.dumps(pins)]}, root=root, output_dir=out_dir
    )
    assert with_es_explicit["available"] is False
    with_es_default = second_audit.audit_route({"product": ["GC"]}, root=root, output_dir=out_dir)
    assert with_es_default["available"] is False

    # 5. Failed rebuild with nonexistent ES revision preserves the GC-only report.
    with pytest.raises(FileNotFoundError):
        second_audit.build_audit(
            root,
            ["GC"],
            sample_seconds=2,
            pins={"GC": pins["GC"], "ES": "e" * 64},
            output_dir=out_dir,
        )
    still_readable = second_audit.audit_route(
        {"product": ["GC"], "pins": [json.dumps(gc_only)]}, root=root, output_dir=out_dir
    )
    assert still_readable["available"] is True

    # 6. Retry with valid ES revision succeeds and serves audited ES features.
    second_audit.build_audit(root, ["GC"], sample_seconds=2, pins=pins, output_dir=out_dir)
    full = second_audit.audit_route(
        {"product": ["GC"], "pins": [json.dumps(pins)]}, root=root, output_dir=out_dir
    )
    assert full["available"] is True
    assert full["pins"] == pins
    assert "peer_ES_mom_60" in full["features"]
    assert "peer_ES_mom_60" not in full["skipped_peers"]

    # 7. GET against the original GC-only snapshot after replacement -> unavailable.
    old_after_replace = second_audit.audit_route(
        {"product": ["GC"], "pins": [json.dumps(gc_only)]}, root=root, output_dir=out_dir
    )
    assert old_after_replace["available"] is False


def test_second_audit_cli_and_http_route(tmp_path, monkeypatch, capsys):
    root, pins = _build_synthetic_store(tmp_path, rows_format="parquet")
    out_dir = tmp_path / "audits"

    monkeypatch.setattr(second_data, "STORE", root)
    monkeypatch.setattr(second_audit, "AUDIT_DIR", out_dir)

    server = ThreadingHTTPServer(("127.0.0.1", 0), api_server.BarHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_port}/api/seconds/audit"
        query = urllib.parse.urlencode({"product": "GC", "pins": json.dumps(pins)})

        # Before building an audit, GET /api/seconds/audit returns available=False gracefully.
        with urllib.request.urlopen(f"{base}?{query}") as resp:
            assert resp.status == 200
            before = json.loads(resp.read().decode())
        assert before == {
            "available": False,
            "product": "GC",
            "pin": pins["GC"],
            "features": {},
        }

        # Run CLI subcommand `research second-audit`
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "research",
                "second-audit",
                "GC",
                "--sample-seconds",
                "2",
                "--store",
                str(root),
                "--output",
                str(out_dir),
            ],
        )
        bar_cli.main()
        cli_out = json.loads(capsys.readouterr().out)
        assert cli_out["kind"] == "second_audit_batch"
        assert cli_out["products"]["GC"]["summary"]["redundant"] == 2

        # After building, GET /api/seconds/audit returns the pin-matched audit JSON.
        with urllib.request.urlopen(f"{base}?{query}") as resp:
            assert resp.status == 200
            after = json.loads(resp.read().decode())
        assert after["available"] is True
        assert after["product"] == "GC"
        assert after["pin"] == pins["GC"]
        assert after["features"]["dead_const"]["status"] == "dead_constant"
        assert after["features"]["rsi_15"]["redundant"] is True

        # Missing `pins` falls back to store revisions cleanly.
        with urllib.request.urlopen(f"{base}?product=GC") as resp:
            assert resp.status == 200
            default_pins_resp = json.loads(resp.read().decode())
        assert default_pins_resp["available"] is True
        assert default_pins_resp["pin"] == pins["GC"]

        # Unknown product returns HTTP 400.
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(f"{base}?product=NOPE")
        assert err.value.code == 400
    finally:
        server.shutdown()
        server.server_close()


def test_second_inspect_cli_forwards_pivot_sensitivity_and_derived_pivots(monkeypatch, capsys):
    captured = {}

    def fake_inspect_window(root, product, start, end, columns, **kwargs):
        captured["product"] = product
        captured["start"] = start
        captured["end"] = end
        captured["columns"] = columns
        captured.update(kwargs)
        return {"ok": True}

    from backtest_runner import second_inspect

    monkeypatch.setattr(second_inspect, "inspect_window", fake_inspect_window)
    url = "/signals/#p=GC&a=1637589600&b=1637593200&c=rsi_15,mom_60&pv=15&pvs=0.5&dpv=mom_60"
    monkeypatch.setattr(
        sys,
        "argv",
        ["research", "second-inspect", "--url", url, "--format", "json"],
    )
    bar_cli.main()
    assert json.loads(capsys.readouterr().out) == {"ok": True}
    assert captured["product"] == "GC"
    assert captured["pivots"] == 15
    assert captured["pivot_sensitivity"] == 0.5
    assert captured["derived_pivots"] == "mom_60"
