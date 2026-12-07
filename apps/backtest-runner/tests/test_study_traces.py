"""Versioned study traces, digest-preserved robustness evidence, and panel trace API."""

import hashlib
import json
import os
from pathlib import Path

import numpy as np
import pytest
from backtest_runner import bar_cli, panel, robustness, studies, study_traces
from backtest_runner.panel_chart import PanelCharts
from test_robustness import SHARED, fakes, store_all
from test_studies import stored


@pytest.fixture(scope="module")
def dev_panels(tmp_path_factory):
    """Two synthetic development panels whose manifests pass `reviewable()`."""
    root = tmp_path_factory.mktemp("panels")
    built = [
        stored(root / "GC-development-a", "GC", 3, True),
        stored(root / "CL-development-b", "CL", 4, True),
    ]
    ready = []
    for p in built:
        dates = np.load(p.folder / "base/date.npy").copy()
        dates[dates < 20100607] += 600
        np.save(p.folder / "base/date.npy", dates)
        last_y = int(dates.max()) // 10000
        manifest = p.manifest | dict(
            period="development",
            start="2010-06-07",
            end=f"{last_y}-12-31",
            rolls=[],
            rows=len(dates),
            calendar_edition="test",
        )
        (p.folder / "manifest.json").write_text(json.dumps(manifest))
        ready.append(panel.Panel(p.folder))
    return root, ready


def test_failed_verdict_evidence_survives_interrupted_and_retried_trace_rewrite(
    tmp_path, monkeypatch
):
    """Required step 4 regression: publish a failing 64-run robustness verdict, interrupt
    a trace write while rewriting one summary under the same study ID, retry it, and then
    read all 64 original summaries against their recorded digests with the failed verdict
    unchanged."""
    digest = hashlib.sha256("\n".join(SHARED).encode()).hexdigest()
    monkeypatch.setattr(robustness, "INPUTS_DIGEST", digest)
    six = fakes()
    by_name = {p.product: p for p in six}
    monkeypatch.setattr(robustness.research, "latest", lambda p, period, root: by_name[p])
    runs = robustness.declared_runs(studies._inputs(six))
    store_all(tmp_path, six, runs)

    # 1. Publish the failing 64-run robustness verdict.
    verdict_kept = robustness.run(robustness.PRODUCTS, out=tmp_path)
    verdict_path = Path(verdict_kept["folder"]) / "summary.json"
    verdict_bytes = verdict_path.read_bytes()
    verdict = json.loads(verdict_bytes)
    assert verdict["passed"] is False
    assert len(verdict["evidence"]) == 64

    # 2. Rewrite one of the 64 summaries in place under the same study ID with a trace,
    #    interrupting trace publication before `trace.json` is atomically replaced.
    _label, names, options = runs[0]
    identity = studies._identity("bracket", [by_name[n] for n in names], options)
    target_folder = Path(tmp_path) / f"bracket-{studies._study_id(identity)[:12]}"
    original_summary_bytes = (target_folder / "summary.json").read_bytes()
    original_sha = hashlib.sha256(original_summary_bytes).hexdigest()
    assert verdict["evidence"][0]["summary"] == target_folder.name
    assert verdict["evidence"][0]["sha256"] == original_sha

    fake_trace = dict(
        study="bracket",
        options=dict(horizon=60, entry="next_open", stops="gap", cost_model="base"),
        products={
            "NQ": dict(
                row=np.array([10, 25], dtype=np.int32),
                entry_row=np.array([11, 26], dtype=np.int32),
                exit_row=np.array([20, 40], dtype=np.int32),
                side=np.array([1, -1], dtype=np.int8),
                take=np.array([1, 0], dtype=np.uint8),
                ledger=np.array([1, 0], dtype=np.uint8),
                hit=np.array([1, -1], dtype=np.int8),
                forecast=np.array([0.2, -0.05], dtype=np.float32),
                chance=np.array([0.55, 0.30], dtype=np.float32),
                cost=np.array([0.05, 0.05], dtype=np.float32),
                gross=np.array([0.4, -0.2], dtype=np.float32),
                net=np.array([0.35, -0.25], dtype=np.float32),
                usd=np.array([120.0, -80.0], dtype=np.float32),
                entry_price=np.array([10000.0, 10050.0], dtype=np.float64),
                stop_price=np.array([9980.0, 10070.0], dtype=np.float64),
                target_price=np.array([10040.0, 10010.0], dtype=np.float64),
                exit_price=np.array([10040.0, 10070.0], dtype=np.float64),
            )
        },
    )
    rewritten_result = json.loads(original_summary_bytes) | dict(rewritten_for_trace=True)

    real_replace = os.replace

    def interrupt_trace_manifest(src, dst):
        if Path(dst).name == study_traces.TRACE_MANIFEST:
            raise OSError("power lost before trace.json publish")
        return real_replace(src, dst)

    with monkeypatch.context() as cut:
        cut.setattr(os, "replace", interrupt_trace_manifest)
        with pytest.raises(OSError, match="power lost"):
            studies._keep(identity, rewritten_result, tmp_path, trace=fake_trace)

    # No partial trace is visible after the interruption.
    assert not (target_folder / study_traces.TRACE_MANIFEST).exists()
    assert not list(target_folder.glob("trace-v*"))
    assert not list(target_folder.glob(".trace-v*"))
    assert study_traces.load_manifest(target_folder) is None

    # 3. Retry cleanly: the trace now publishes tied to the new summary digest.
    studies._keep(identity, rewritten_result, tmp_path, trace=fake_trace)
    loaded = study_traces.load_manifest(target_folder)
    assert loaded is not None
    _summary, manifest, new_sha = loaded
    assert new_sha != original_sha
    assert manifest["trace_version"] == study_traces.TRACE_VERSION
    assert manifest["summary_sha256"] == new_sha

    # 4. Read all 64 original summaries against their recorded digests with the failed
    #    verdict unchanged. The rewritten folder's original bytes come from evidence/.
    verified = studies.verify_verdict(verdict_path, out=tmp_path)
    assert verified["passed"] is False
    assert verified["count"] == 64
    assert verdict_path.read_bytes() == verdict_bytes
    assert Path(verified["resolved"][0]["source"]).parent.name == study_traces.EVIDENCE_DIR
    assert verified["resolved"][0]["sha256"] == original_sha
    assert "rewritten_for_trace" not in verified["resolved"][0]["summary_data"]


def test_bracket_and_volatility_runs_publish_verified_traces_and_serve_panel_routes(
    dev_panels, tmp_path, monkeypatch
):
    root, built = dev_panels
    out = tmp_path / "studies"
    gc = built[0]

    b_kept = studies.run(
        "bracket",
        ["GC", "CL"],
        root=root,
        out=out,
        horizon=15,
        every=15,
        first_test=2015,
        entry="next_open",
        stops="gap",
    )
    v_kept = studies.run(
        "volatility",
        ["GC", "CL"],
        root=root,
        out=out,
        horizon=15,
        every=15,
        first_test=2015,
    )
    b_folder = Path(b_kept["folder"])
    v_folder = Path(v_kept["folder"])
    b_summary, b_manifest, _ = study_traces.load_manifest(b_folder)
    _v_summary, v_manifest, _ = study_traces.load_manifest(v_folder)
    assert b_manifest["trace_version"] == study_traces.TRACE_VERSION
    assert v_manifest["trace_version"] == study_traces.TRACE_VERSION

    # Out-of-sample only: every traced decision row belongs to test years >= 2015.
    dates = np.asarray(gc.base("date"))
    with np.load(b_folder / b_manifest["generation"] / "GC.npz") as b_arr:
        assert len(b_arr["row"]) > 0
        assert (dates[b_arr["row"]] // 10000 >= 2015).all()
        # Ledger USD total in trace matches the stored summary ledger.
        led = b_arr["ledger"].astype(bool)
        assert float(b_arr["usd"][led].sum()) == pytest.approx(
            b_summary["ledger"]["GC"]["net_usd"], rel=1e-4, abs=1e-2
        )
        # Exit price matches entry_price + side * gross * unit exactly.
        unit = np.asarray(gc.base("sigma"), np.float64)[b_arr["row"]] * np.sqrt(15)
        expected_exit = b_arr["entry_price"] + b_arr["side"] * b_arr["gross"] * unit
        assert np.allclose(b_arr["exit_price"], expected_exit, rtol=1e-5, atol=1e-4)

    with np.load(v_folder / v_manifest["generation"] / "GC.npz") as v_arr:
        assert len(v_arr["row"]) > 0
        assert (dates[v_arr["row"]] // 10000 >= 2015).all()

    # Serve through PanelCharts and bar_cli.panel_route.
    charts = PanelCharts(root)
    monkeypatch.setattr(bar_cli, "panel_charts", lambda: charts)
    monkeypatch.setattr(bar_cli, "studies_dir", lambda: out)

    timeline = bar_cli.panel_route("timeline", {"product": ["GC"]})
    rev = timeline["revision"]
    listed = bar_cli.panel_route("studies", {"product": ["GC"], "revision": [rev]})
    json.dumps(listed, allow_nan=False)
    assert {s["id"] for s in listed["studies"]} == {b_folder.name, v_folder.name}

    # Stale revision returns empty list / stale marker cleanly.
    stale_list = bar_cli.panel_route("studies", {"product": ["GC"], "revision": ["old-rev"]})
    assert stale_list["revision"] == rev and stale_list["studies"] == []

    ends = np.asarray(gc.base("end_ns")) // panel.NS
    t0, t1 = int(ends[0]), int(ends[-1])

    b_resp = bar_cli.panel_route(
        "trace",
        {
            "product": ["GC"],
            "run": [b_folder.name],
            "start": [str(t0)],
            "end": [str(t1)],
            "revision": [rev],
            "limit": ["5000"],
        },
    )
    json.dumps(b_resp, allow_nan=False)
    assert b_resp["study"] == "bracket"
    assert b_resp["decisions"] is not None and len(b_resp["decisions"]["t"]) == b_resp["count"]
    assert b_resp["equity"]["trades"] == b_summary["ledger"]["GC"]["trades"]
    assert len(b_resp["forecast_series"]["t"]) > 0

    # Above decision limit: `decisions` is None with exact count, equity & forecast still returned.
    capped = bar_cli.panel_route(
        "trace",
        {
            "product": ["GC"],
            "run": [b_folder.name],
            "start": [str(t0)],
            "end": [str(t1)],
            "revision": [rev],
            "limit": ["1"],
        },
    )
    assert capped["decisions"] is None and capped["count"] > 1
    assert capped["equity"]["trades"] == b_summary["ledger"]["GC"]["trades"]

    v_resp = bar_cli.panel_route(
        "trace",
        {
            "product": ["GC"],
            "run": [v_folder.name],
            "start": [str(t0)],
            "end": [str(t1)],
            "revision": [rev],
        },
    )
    json.dumps(v_resp, allow_nan=False)
    assert v_resp["study"] == "volatility"
    assert len(v_resp["series"]["t"]) > 0

    # Security and integrity checks: traversal, tampered .npz, mismatched summary_sha256.
    with pytest.raises(ValueError, match="Invalid study run id"):
        bar_cli.panel_route(
            "trace",
            {"product": ["GC"], "run": ["../escape"], "start": [str(t0)], "end": [str(t1)]},
        )
    npz_path = v_folder / v_manifest["generation"] / "GC.npz"
    npz_path.write_bytes(npz_path.read_bytes() + b"corrupt")
    with pytest.raises(ValueError, match="digest mismatch"):
        study_traces.load_trace(charts, "GC", v_folder.name, t0, t1, out, rev)

    # Tampering summary.json invalidates its trace manifest.
    (b_folder / "summary.json").write_text((b_folder / "summary.json").read_text() + " ")
    assert study_traces.load_manifest(b_folder) is None
    after = bar_cli.panel_route("studies", {"product": ["GC"], "revision": [rev]})
    assert b_folder.name not in {s["id"] for s in after["studies"]}
