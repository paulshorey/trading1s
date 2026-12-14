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

    # Merged screen metrics
    assert feats["rsi_15"]["ic_300"] == -0.015
    assert feats["rsi_15"]["t_300"] == -3.0
    assert feats["rsi_15"]["ic_900"] == -0.028
    assert feats["rsi_15"]["t_900"] == -4.6667
    assert feats["rsi_15"]["ic_3600"] == -0.041
    assert feats["rsi_15"]["t_3600"] == -5.125
    assert feats["rsi_15"]["agree_3600"] == "2/2"
    assert feats["rsi_15"]["passed"] is True
    assert feats["rsi_15"]["product_ic_3600"] == -0.048

    assert feats["mom_60"]["ic_3600"] == 0.004
    assert feats["mom_60"]["agree_3600"] == "1/2"
    assert feats["mom_60"]["passed"] is False
    assert feats["mom_60"]["product_ic_3600"] == 0.012
    assert feats["dead_const"]["ic_3600"] is None
    assert feats["dead_const"]["passed"] is None

    # Persisted atomic files & pin-matched load_audit
    expected_file = out_dir / f"GC-{pins['GC'][:12]}.json"
    assert expected_file.is_file()
    assert (out_dir / "GC-latest.json").is_file()

    loaded = second_audit.load_audit("GC", pins["GC"], output_dir=out_dir)
    assert loaded["available"] is True
    assert loaded["pin"] == pins["GC"]
    assert loaded["features"]["rsi_15"]["top_peer"] == "rsi_15_dup"

    # Mismatched pin gracefully returns available=False
    wrong_pin = "0" * 64
    missing = second_audit.load_audit("GC", wrong_pin, output_dir=out_dir)
    assert missing == {
        "available": False,
        "product": "GC",
        "pin": wrong_pin,
        "features": {},
    }

    # Missing output directory gracefully returns available=False
    no_dir = second_audit.load_audit("GC", pins["GC"], output_dir=tmp_path / "does-not-exist")
    assert no_dir["available"] is False
    assert no_dir["features"] == {}


def test_development_period_guard_refuses_confirmation_and_holdout(tmp_path):
    root, _ = _build_synthetic_store(tmp_path, rows_format="npz")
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

    # Non-development screen JSON is also rejected
    bad_screen = tmp_path / "bad_screen.json"
    bad_screen.write_text(
        json.dumps({"kind": "second_screen", "period": "confirmation", "rows": []})
    )
    with pytest.raises(ValueError, match="development"):
        second_audit.build_audit(
            root,
            ["GC"],
            sample_seconds=2,
            screen_path=bad_screen,
            output_dir=out_dir,
        )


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
