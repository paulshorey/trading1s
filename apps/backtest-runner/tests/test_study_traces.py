"""Versioned study traces, digest-preserved robustness evidence, and panel trace API."""

import fcntl
import hashlib
import json
import os
import shutil
import threading
from pathlib import Path

import numpy as np
import pytest
from backtest_runner import api_server, bar_cli, panel, robustness, studies, study_traces
from backtest_runner.panel_chart import CUTOFF_NS, PanelCharts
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
    # Remove any pre-existing evidence archive so all 64 summaries start as legacy
    # pre-Step-4 `summary.json` files on disk (matching the real historical verdict).
    shutil.rmtree(tmp_path / study_traces.EVIDENCE_DIR, ignore_errors=True)
    assert not (tmp_path / study_traces.EVIDENCE_DIR).exists()

    # 1. Publish the failing 64-run robustness verdict, then simulate a legacy pre-Step-4
    #    store where neither the 64 summaries nor the verdict have been copied into
    #    `evidence/` yet.
    verdict_kept = robustness.run(robustness.PRODUCTS, out=tmp_path)
    verdict_path = Path(verdict_kept["folder"]) / "summary.json"
    verdict_bytes = verdict_path.read_bytes()
    verdict = json.loads(verdict_bytes)
    assert verdict["passed"] is False
    assert len(verdict["evidence"]) == 64
    shutil.rmtree(tmp_path / study_traces.EVIDENCE_DIR)
    assert not (tmp_path / study_traces.EVIDENCE_DIR).exists()

    # 1b. Run the idempotent copy-only archival pass (via the CLI entry point and Python
    #     helper) on the legacy store: if syncing `evidence/` fails on the first attempt,
    #     an idempotent retry still completes directory syncs on both `evidence/` and the
    #     studies root before reporting success, without altering the verdict.
    import sys

    ev_dir = tmp_path / study_traces.EVIDENCE_DIR
    real_fsync_dir = study_traces._fsync_dir
    sync_failed_once = False

    def fail_evidence_dir_sync_once(path):
        nonlocal sync_failed_once
        if Path(path) == ev_dir and not sync_failed_once:
            sync_failed_once = True
            raise OSError("simulated evidence dir sync failure")
        return real_fsync_dir(path)

    with monkeypatch.context() as sync_cut:
        sync_cut.setattr(study_traces, "_fsync_dir", fail_evidence_dir_sync_once)
        with pytest.raises(OSError, match="simulated evidence dir sync failure"):
            studies.archive_evidence(tmp_path)

    synced_dirs: list[Path] = []

    def record_fsync_dir(path):
        synced_dirs.append(Path(path))
        return real_fsync_dir(path)

    with monkeypatch.context() as cli_ctx:
        cli_ctx.setattr(study_traces, "_fsync_dir", record_fsync_dir)
        cli_ctx.setattr(sys, "argv", ["research", "archive-evidence", "--out", str(tmp_path)])
        bar_cli.main()
    assert verdict_path.read_bytes() == verdict_bytes
    assert len(list(ev_dir.glob("*.json"))) == 65
    assert ev_dir in synced_dirs and tmp_path in synced_dirs
    synced_dirs.clear()
    with monkeypatch.context() as pass2_ctx:
        pass2_ctx.setattr(study_traces, "_fsync_dir", record_fsync_dir)
        pass2 = studies.archive_evidence(tmp_path)
    assert pass2 == dict(archived=0, existing=65, total=65)
    assert ev_dir in synced_dirs and tmp_path in synced_dirs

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
            raise OSError("writer interrupted before trace.json publish")
        return real_replace(src, dst)

    with monkeypatch.context() as cut:
        cut.setattr(os, "replace", interrupt_trace_manifest)
        with pytest.raises(OSError, match="writer interrupted"):
            studies._keep(identity, rewritten_result, tmp_path, trace=fake_trace)

    # No partial trace is visible after the interruption, summary.json rolled back to its
    # original bytes, and all 64 original digests remain verifiable immediately.
    assert not (target_folder / study_traces.TRACE_MANIFEST).exists()
    assert not list(target_folder.glob("trace-v*"))
    assert not list(target_folder.glob(".trace-v*"))
    assert study_traces.load_manifest(target_folder) is None
    assert (target_folder / "summary.json").read_bytes() == original_summary_bytes
    assert studies.verify_verdict(verdict_path, out=tmp_path)["count"] == 64

    # 3. Retry cleanly: the trace now publishes tied to the new summary digest.
    studies._keep(identity, rewritten_result, tmp_path, trace=fake_trace)
    loaded = study_traces.load_manifest(target_folder)
    assert loaded is not None
    _summary, manifest, new_sha = loaded
    assert new_sha != original_sha
    assert manifest["trace_version"] == study_traces.TRACE_VERSION
    assert manifest["summary_sha256"] == new_sha

    # 3b. A subsequent failed rewrite of an ALREADY-WORKING trace must leave the existing
    #     trace online and unchanged (rolling back summary.json on trace.json failure).
    second_result = rewritten_result | dict(second_attempt=True)
    with monkeypatch.context() as cut:
        cut.setattr(os, "replace", interrupt_trace_manifest)
        with pytest.raises(OSError, match="writer interrupted"):
            studies._keep(identity, second_result, tmp_path, trace=fake_trace)
    still_online = study_traces.load_manifest(target_folder)
    assert still_online is not None and still_online[2] == new_sha

    # 3c. Writer paused/killed AFTER `trace.json` commits and BEFORE `summary.json` updates:
    #     `trace.json` is the single authoritative commit pointer, so chart readers
    #     (`load_manifest`), `studies.stored`, and a fresh `robustness.check` must ALL
    #     resolve the same committed summary B before retry — and agree again after retry.
    third_result = rewritten_result | dict(third_commit=True)
    orig_write_atomic = study_traces._write_atomic

    def crash_on_summary_compat(path, payload, **kwargs):
        if Path(path) == target_folder / "summary.json":
            raise OSError("writer exited after trace.json commit")
        return orig_write_atomic(path, payload, **kwargs)

    with monkeypatch.context() as cut:
        cut.setattr(study_traces, "_write_atomic", crash_on_summary_compat)
        with pytest.raises(OSError, match=r"writer exited after trace\.json commit"):
            studies._keep(identity, third_result, tmp_path, trace=fake_trace)
    after_crash = study_traces.load_manifest(target_folder)
    assert after_crash is not None
    assert after_crash[0].get("third_commit") is True
    third_sha = after_crash[2]
    assert third_sha == after_crash[1]["summary_sha256"]
    # Compatibility summary.json still holds the older bytes, yet `studies.stored` and a
    # fresh `robustness.check` both read the exact same committed summary B via `trace.json`.
    assert hashlib.sha256((target_folder / "summary.json").read_bytes()).hexdigest() != third_sha
    stored_after_crash = studies.stored("bracket", [by_name[n] for n in names], tmp_path, **options)
    assert stored_after_crash is not None and stored_after_crash.get("third_commit") is True
    fresh_before_retry = robustness.check(six, out=tmp_path)
    assert fresh_before_retry["evidence"][0]["sha256"] == third_sha

    # Retrying cleanly brings `summary.json` in line; all current readers still agree on B.
    studies._keep(identity, third_result, tmp_path, trace=fake_trace)
    assert hashlib.sha256((target_folder / "summary.json").read_bytes()).hexdigest() == third_sha
    assert study_traces.load_manifest(target_folder)[2] == third_sha
    assert (
        studies.stored("bracket", [by_name[n] for n in names], tmp_path, **options).get(
            "third_commit"
        )
        is True
    )
    assert robustness.check(six, out=tmp_path)["evidence"][0]["sha256"] == third_sha

    # 3d. If `_fsync_dir(target_folder)` fails AFTER `os.replace(staged_manifest, trace.json)`
    #     succeeds, the newly published generation directory must NOT be deleted (otherwise
    #     the live `trace.json` would dangle); readers must keep resolving the new commit
    #     and a retry must succeed cleanly.
    fourth_result = rewritten_result | dict(fourth_commit=True)
    fourth_payload = json.dumps(identity | fourth_result, indent=1, default=float).encode("utf-8")
    fourth_sha = hashlib.sha256(fourth_payload).hexdigest()

    def fail_post_rename_sync(path):
        if Path(path) == target_folder:
            manifest_path = target_folder / study_traces.TRACE_MANIFEST
            if (
                manifest_path.is_file()
                and json.loads(manifest_path.read_text()).get("summary_sha256") == fourth_sha
            ):
                raise OSError("dir sync failed after trace.json rename")
        return real_fsync_dir(path)

    with monkeypatch.context() as sync_cut:
        sync_cut.setattr(study_traces, "_fsync_dir", fail_post_rename_sync)
        with pytest.raises(OSError, match=r"dir sync failed after trace\.json rename"):
            studies._keep(identity, fourth_result, tmp_path, trace=fake_trace)
    after_sync_fail = study_traces.load_manifest(target_folder)
    assert after_sync_fail is not None and after_sync_fail[2] == fourth_sha
    assert (target_folder / after_sync_fail[1]["generation"]).is_dir()
    assert (
        studies.stored("bracket", [by_name[n] for n in names], tmp_path, **options).get(
            "fourth_commit"
        )
        is True
    )
    assert robustness.check(six, out=tmp_path)["evidence"][0]["sha256"] == fourth_sha
    studies._keep(identity, fourth_result, tmp_path, trace=fake_trace)
    assert hashlib.sha256((target_folder / "summary.json").read_bytes()).hexdigest() == fourth_sha
    assert study_traces.load_manifest(target_folder)[2] == fourth_sha

    # 4. Read all 64 original summaries against their recorded digests with the failed
    #    verdict unchanged, and verify every single original digest exists directly under
    #    `evidence/<sha256>.json`.
    verified = studies.verify_verdict(verdict_path, out=tmp_path)
    assert verified["passed"] is False
    assert verified["count"] == 64
    assert verdict_path.read_bytes() == verdict_bytes
    assert Path(verified["resolved"][0]["source"]).parent.name == study_traces.EVIDENCE_DIR
    assert verified["resolved"][0]["sha256"] == original_sha
    assert "rewritten_for_trace" not in verified["resolved"][0]["summary_data"]
    for item in verdict["evidence"]:
        archived_file = ev_dir / f"{item['sha256']}.json"
        assert archived_file.is_file()
        assert hashlib.sha256(archived_file.read_bytes()).hexdigest() == item["sha256"]

    # 5. Direct `_keep` retry after `evidence/` creation sync fails: remove `evidence/`
    #    on a legacy summary, fail the dir sync when `evidence/` is first created (before
    #    any digest file is written), then retry `_keep` with distinct bytes and confirm
    #    the studies root and `evidence/` are both synced and both digests are archived.
    direct_root = tmp_path / "direct_retry"
    direct_id = studies._identity("bracket", [six[1]], dict(horizon=60, offset=0, seed=77))
    direct_v1 = studies._keep(direct_id, dict(folds=[dict(test_year=2015)], rev=1), direct_root)
    direct_folder = Path(direct_v1["folder"])
    direct_old_bytes = (direct_folder / "summary.json").read_bytes()
    direct_old_sha = hashlib.sha256(direct_old_bytes).hexdigest()
    direct_ev = direct_root / study_traces.EVIDENCE_DIR
    shutil.rmtree(direct_ev)
    assert not direct_ev.exists()

    def fail_on_direct_ev_create(path):
        if Path(path) == direct_ev:
            raise OSError("direct evidence dir creation sync failed")
        return real_fsync_dir(path)

    with monkeypatch.context() as cut:
        cut.setattr(study_traces, "_fsync_dir", fail_on_direct_ev_create)
        with pytest.raises(OSError, match="direct evidence dir creation sync failed"):
            studies._keep(direct_id, dict(folds=[dict(test_year=2015)], rev=2), direct_root)
    # `evidence/` now exists empty while the legacy summary is untouched.
    assert direct_ev.is_dir() and not list(direct_ev.glob("*.json"))
    assert (direct_folder / "summary.json").read_bytes() == direct_old_bytes

    direct_synced: list[Path] = []
    with monkeypatch.context() as rec:
        rec.setattr(
            study_traces,
            "_fsync_dir",
            lambda p: (direct_synced.append(Path(p)), real_fsync_dir(p))[1],
        )
        studies._keep(direct_id, dict(folds=[dict(test_year=2015)], rev=2), direct_root)
    direct_new_sha = hashlib.sha256((direct_folder / "summary.json").read_bytes()).hexdigest()
    assert direct_new_sha != direct_old_sha
    assert direct_ev in direct_synced and direct_root in direct_synced
    assert (direct_ev / f"{direct_old_sha}.json").read_bytes() == direct_old_bytes
    assert (direct_ev / f"{direct_new_sha}.json").is_file()

    # 6. Staging dir-sync failure right after `os.replace(staging_dir, final_dir)` must
    #    clean up `final_dir` (since `trace.json` was not updated yet) and leave zero
    #    orphan `trace-v1-*` directories on disk.
    orphan_root = tmp_path / "orphan_stage"
    orphan_id = studies._identity("bracket", [six[1]], dict(horizon=60, offset=0, seed=78))
    orphan_folder = orphan_root / f"bracket-{studies._study_id(orphan_id)[:12]}"

    def fail_stage_folder_sync(path):
        if Path(path) == orphan_folder and list(orphan_folder.glob("trace-v*")):
            raise OSError("stage folder sync failed")
        return real_fsync_dir(path)

    with monkeypatch.context() as cut:
        cut.setattr(study_traces, "_fsync_dir", fail_stage_folder_sync)
        with pytest.raises(OSError, match="stage folder sync failed"):
            studies._keep(
                orphan_id,
                dict(folds=[dict(test_year=2015)]),
                orphan_root,
                trace=fake_trace,
            )
    assert not list(orphan_folder.glob("trace-v*"))
    assert not list(orphan_folder.glob(".trace-v*"))
    assert not (orphan_folder / study_traces.TRACE_MANIFEST).exists()

    # 7. First-use nested `--out` retry after syncing an existing ancestor fails with
    #    EACCES (even if that ancestor also becomes non-writable): keeping the permission
    #    fault active on the second `_keep` attempt MUST STILL FAIL rather than narrowing
    #    the sync boundary, and once sync is restored the retry syncs `fresh_root`,
    #    `fresh_parent`, `fresh_out`, and `evidence/` before returning success.
    import errno as _errno

    fresh_root = tmp_path / "fresh_root"
    fresh_root.mkdir()
    fresh_parent = fresh_root / "fresh_parent"
    fresh_out = fresh_parent / "brand_new_out"
    assert not fresh_parent.exists()
    fresh_id = studies._identity("bracket", [six[1]], dict(horizon=60, offset=0, seed=79))
    real_access = os.access

    def eacces_on_fresh_root(path):
        if Path(path) == fresh_root.resolve():
            raise PermissionError(_errno.EACCES, "fresh ancestor dir sync denied", str(path))
        return real_fsync_dir(path)

    def non_writable_fresh_root(path, mode):
        if Path(path) == fresh_root.resolve() and mode == os.W_OK:
            return False
        return real_access(path, mode)

    # Attempt 1: creates `fresh_parent` and `fresh_out`, then fails syncing `fresh_root`.
    with monkeypatch.context() as cut:
        cut.setattr(study_traces, "_fsync_dir", eacces_on_fresh_root)
        with pytest.raises(PermissionError, match="fresh ancestor dir sync denied"):
            studies._keep(fresh_id, dict(folds=[dict(test_year=2015)], rev=1), fresh_out)
    assert fresh_parent.is_dir() and fresh_out.is_dir()

    # Attempt 2: directories already exist AND `fresh_root` is now non-writable + EACCES;
    # `_keep` MUST STILL fail (never silently skip `fresh_root` on retry).
    with monkeypatch.context() as cut:
        cut.setattr(os, "access", non_writable_fresh_root)
        cut.setattr(study_traces, "_fsync_dir", eacces_on_fresh_root)
        with pytest.raises(PermissionError, match="fresh ancestor dir sync denied"):
            studies._keep(fresh_id, dict(folds=[dict(test_year=2015)], rev=1), fresh_out)

    # Attempt 3: fault cleared -> succeeds and syncs the full chain through `fresh_root`.
    fresh_synced: list[Path] = []
    with monkeypatch.context() as rec:
        rec.setattr(
            study_traces,
            "_fsync_dir",
            lambda p: (fresh_synced.append(Path(p)), real_fsync_dir(p))[1],
        )
        studies._keep(fresh_id, dict(folds=[dict(test_year=2015)], rev=1), fresh_out)
    assert fresh_root.resolve() in fresh_synced
    assert fresh_parent.resolve() in fresh_synced
    assert fresh_out.resolve() in fresh_synced
    assert (fresh_out / study_traces.EVIDENCE_DIR).resolve() in fresh_synced

    # 8. `robustness.run` refuses to publish a verdict if a legacy unarchived evidence
    #    summary mutates between `check()` and publication, leaves no verdict on disk,
    #    and succeeds cleanly on retry with all 64 digests archived under `evidence/`.
    race_root = tmp_path / "race_verdict"
    store_all(race_root, six, runs)
    shutil.rmtree(race_root / study_traces.EVIDENCE_DIR, ignore_errors=True)
    real_check = robustness.check
    mutated_once = False

    def mutate_after_check(panels_arg, root_arg=robustness.research.PANELS, out_arg=None):
        nonlocal mutated_once
        found = real_check(panels_arg, root_arg, out_arg)
        if not mutated_once:
            mutated_once = True
            target = Path(out_arg) / found["evidence"][0]["summary"] / "summary.json"
            target.write_bytes(target.read_bytes() + b"\n")
        return found

    mutate_after_check.__doc__ = real_check.__doc__

    with monkeypatch.context() as race_ctx:
        race_ctx.setattr(robustness, "check", mutate_after_check)
        with pytest.raises(ValueError, match="changed before verdict publication"):
            robustness.run(robustness.PRODUCTS, out=race_root)
    assert not list(race_root.glob("robustness-*"))
    retried = robustness.run(robustness.PRODUCTS, out=race_root)
    retried_verdict = json.loads((Path(retried["folder"]) / "summary.json").read_bytes())
    assert len(retried_verdict["evidence"]) == 64
    for item in retried_verdict["evidence"]:
        ev_file = race_root / study_traces.EVIDENCE_DIR / f"{item['sha256']}.json"
        assert ev_file.is_file()
        assert hashlib.sha256(ev_file.read_bytes()).hexdigest() == item["sha256"]


def test_robustness_check_rejects_aba_rollback_interleaving(tmp_path, monkeypatch):
    digest = hashlib.sha256("\n".join(SHARED).encode()).hexdigest()
    monkeypatch.setattr(robustness, "INPUTS_DIGEST", digest)
    six = fakes()
    runs = robustness.declared_runs(studies._inputs(six))
    store_all(tmp_path, six, runs)

    # Simulate A -> B -> A: `summary.json` equals A before and after, while the middle
    # `studies.stored` read observed B.
    real_stored = studies.stored
    tripped = False

    def observe_b(name, panels, out, **options):
        nonlocal tripped
        found = real_stored(name, panels, out, **options)
        if not tripped:
            tripped = True
            return found | dict(offset=99)
        return found

    monkeypatch.setattr(studies, "stored", observe_b)
    with pytest.raises(ValueError, match="pooled run changed while it was read"):
        robustness.check(six, out=tmp_path)


def test_concurrent_trace_publications_serialize_and_retain_published_generations(
    tmp_path, monkeypatch
):
    six = fakes()
    identity = studies._identity("bracket", [six[1]], dict(horizon=60, offset=0, seed=7))
    folder = tmp_path / f"bracket-{studies._study_id(identity)[:12]}"
    trace_payload = dict(
        study="bracket",
        options=dict(horizon=60, entry="close", stops="level", cost_model="base"),
        products={"NQ": dict(row=np.array([1], dtype=np.int32))},
    )
    a_staging = threading.Event()
    release_a = threading.Event()
    orig_stage = study_traces.stage_trace
    first = True
    gate = threading.Lock()

    def pause_first(*args, **kwargs):
        nonlocal first
        wait_here = False
        with gate:
            if first:
                first = False
                wait_here = True
        if wait_here:
            a_staging.set()
            assert release_a.wait(timeout=10)
        return orig_stage(*args, **kwargs)

    monkeypatch.setattr(study_traces, "stage_trace", pause_first)
    errors = []

    def worker(tag):
        try:
            studies._keep(identity, dict(tag=tag), tmp_path, trace=trace_payload)
        except BaseException as exc:
            errors.append(exc)

    thread_a = threading.Thread(target=worker, args=("a",))
    thread_a.start()
    assert a_staging.wait(timeout=10)
    # Deterministic lock proof: while A publishes, `.publish.lock` is exclusively held.
    with open(folder / ".publish.lock", "a+") as probe, pytest.raises(BlockingIOError):
        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
    thread_b = threading.Thread(target=worker, args=("b",))
    thread_b.start()
    release_a.set()
    thread_a.join(timeout=15)
    thread_b.join(timeout=15)
    assert not errors
    # Both published generations are retained (never deleted underneath readers), and
    # the live manifest resolves cleanly.
    gens = sorted(d.name for d in folder.glob("trace-v*") if d.is_dir())
    assert len(gens) == 2
    loaded = study_traces.load_manifest(folder)
    assert loaded is not None and loaded[1]["generation"] in gens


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
    monkeypatch.setattr(api_server, "panel_charts", lambda: charts)
    monkeypatch.setattr(api_server, "studies_dir", lambda: out)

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

    # Server-enforced hard decision cap: requesting a huge `limit` above DECISION_LIMIT
    # still clamps on the server and omits `decisions` when `count > DECISION_LIMIT`.
    with monkeypatch.context() as cap_ctx:
        cap_ctx.setattr(study_traces, "DECISION_LIMIT", 2)
        clamped = bar_cli.panel_route(
            "trace",
            {
                "product": ["GC"],
                "run": [b_folder.name],
                "start": [str(t0)],
                "end": [str(t1)],
                "revision": [rev],
                "limit": ["999999"],
            },
        )
    assert clamped["decisions"] is None and clamped["count"] > 2

    # Immutable generation cache: a repeated trace read on the same unchanged generation
    # reuses cached arrays and equity without calling `np.load` again.
    np_loads = 0
    real_np_load = study_traces.np.load

    def counting_load(*args, **kwargs):
        nonlocal np_loads
        np_loads += 1
        return real_np_load(*args, **kwargs)

    with monkeypatch.context() as cache_ctx:
        cache_ctx.setattr(study_traces.np, "load", counting_load)
        cached_resp = study_traces.load_trace(charts, "GC", b_folder.name, t0, t1, out, rev)
    assert np_loads == 0
    assert cached_resp["equity"]["trades"] == b_summary["ledger"]["GC"]["trades"]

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

    # Pinned digest mismatch returns stale + digest_changed cleanly.
    mismatch = bar_cli.panel_route(
        "trace",
        {
            "product": ["GC"],
            "run": [b_folder.name],
            "start": [str(t0)],
            "end": [str(t1)],
            "revision": [rev],
            "digest": ["0" * 64],
        },
    )
    assert mismatch["stale"] is True and mismatch["digest_changed"] is True
    assert mismatch["summary_sha256"] == b_manifest["summary_sha256"]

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
    listed_after_corrupt = bar_cli.panel_route("studies", {"product": ["GC"], "revision": [rev]})
    assert v_folder.name not in {s["id"] for s in listed_after_corrupt["studies"]}

    # Pointing trace.json at a REAL valid archived summary digest from a DIFFERENT run
    # (different study_id / options) must also be rejected cleanly.
    other_id = studies._identity("bracket", [gc, built[1]], dict(horizon=60, entry="next_open"))
    other_kept = studies._keep(other_id, dict(folds=[dict(test_year=2015)]), out)
    other_sha = hashlib.sha256(
        (Path(other_kept["folder"]) / "summary.json").read_bytes()
    ).hexdigest()
    assert (out / study_traces.EVIDENCE_DIR / f"{other_sha}.json").is_file()
    swapped_manifest = b_manifest | dict(summary_sha256=other_sha)
    (b_folder / study_traces.TRACE_MANIFEST).write_text(json.dumps(swapped_manifest))
    assert study_traces.load_manifest(b_folder) is None
    after = bar_cli.panel_route("studies", {"product": ["GC"], "revision": [rev]})
    assert b_folder.name not in {s["id"] for s in after["studies"]}


def test_pooled_study_refuses_out_of_period_other_product_and_peer_refresh_invalidates_trace(
    dev_panels, tmp_path
):
    root, built = dev_panels
    # Copy both panels to a private root and plant one 2023 UTC row in CL only.
    bad_root = tmp_path / "bad_panels"
    shutil.copytree(root, bad_root)
    cl_dir = bad_root / "CL-development-b"
    ends = np.load(cl_dir / "base/end_ns.npy").copy()
    ends[-1] = CUTOFF_NS
    np.save(cl_dir / "base/end_ns.npy", ends)
    out = tmp_path / "studies"
    for name in ("volatility", "bracket"):
        with pytest.raises(ValueError, match="development"):
            studies.run(name, ["GC", "CL"], root=bad_root, out=out, horizon=15, first_test=2015)

    # Refreshing a product's peer manifest while keeping base `panel_id` unchanged must
    # invalidate earlier traces built against the superseded peers.
    peer_root = tmp_path / "peer_panels"
    shutil.copytree(root, peer_root)
    gc_dir = peer_root / "GC-development-a"
    kept = studies.run("volatility", ["GC"], root=peer_root, out=out, horizon=15, first_test=2015)
    run_id = Path(kept["folder"]).name
    charts = PanelCharts(peer_root)
    listed = study_traces.list_studies(charts, "GC", out)
    assert [s["id"] for s in listed["studies"]] == [run_id]

    # Change recorded peer panel ID without changing GC's base panel_id.
    gc_manifest_path = gc_dir / "manifest.json"
    gc_manifest = json.loads(gc_manifest_path.read_text()) | dict(peers=dict(ZN="new-zn-peer"))
    gc_manifest_path.write_text(json.dumps(gc_manifest))
    charts_after = PanelCharts(peer_root)
    assert study_traces.list_studies(charts_after, "GC", out)["studies"] == []
    ends_gc = np.asarray(built[0].base("end_ns")) // panel.NS
    with pytest.raises(ValueError, match="not built on the current GC panel"):
        study_traces.load_trace(charts_after, "GC", run_id, int(ends_gc[0]), int(ends_gc[-1]), out)


def test_next_open_entry_uses_bar_open_boundary_for_first_bar_exit_and_across_closure(
    dev_panels, tmp_path
):
    root, built = dev_panels
    gc = built[0]
    ends_ns = np.asarray(gc.base("end_ns"), dtype=np.int64)
    dates = np.asarray(gc.base("date"), dtype=np.int64)
    years = dates // 10000
    diffs = np.diff(ends_ns)
    # Pick rows whose clearing year matches the declared out-of-sample test year (2015):
    # one consecutive minute (60s apart) and one post-closure jump (> 60s apart).
    in_2015 = np.flatnonzero(years[:-1] == 2015)
    consec = int(in_2015[diffs[in_2015] == panel.MINUTE][0])
    closure = int(in_2015[diffs[in_2015] > panel.MINUTE][0])
    pre_fold_row = int(np.flatnonzero(years == 2014)[0])

    out = tmp_path / "studies"
    identity = studies._identity("bracket", [gc], dict(horizon=15, entry="next_open", stops="gap"))
    fake_trace = dict(
        study="bracket",
        options=dict(horizon=15, entry="next_open", stops="gap", cost_model="base"),
        products={
            "GC": dict(
                # Trade 0: consecutive bar, exits in the VERY FIRST bar (hit=+1 -> 60s duration).
                # Trade 1: decision right before closure, enters at reopen bar's open.
                # Trade 2: immediate beyond-bracket exit at open (hit=0, exit_row==entry_row).
                # Trade 3: later-bar gap stop filled at bar open (hit=-1, exit_at_open=1).
                row=np.array([consec, closure, consec + 2, consec + 5], dtype=np.int32),
                entry_row=np.array(
                    [consec + 1, closure + 1, consec + 3, consec + 6], dtype=np.int32
                ),
                exit_row=np.array(
                    [consec + 1, closure + 2, consec + 3, consec + 9], dtype=np.int32
                ),
                side=np.array([1, -1, 1, 1], dtype=np.int8),
                take=np.array([1, 1, 1, 1], dtype=np.uint8),
                ledger=np.array([1, 1, 0, 1], dtype=np.uint8),
                hit=np.array([1, -1, 0, -1], dtype=np.int8),
                exit_at_open=np.array([0, 0, 0, 1], dtype=np.uint8),
                forecast=np.array([0.2, 0.2, 0.2, 0.2], dtype=np.float32),
                chance=np.array([0.6, 0.6, 0.6, 0.6], dtype=np.float32),
                cost=np.array([0.05, 0.05, 0.05, 0.05], dtype=np.float32),
                gross=np.array([2.0, -1.0, 0.0, -1.4], dtype=np.float32),
                net=np.array([1.95, -1.05, -0.05, -1.45], dtype=np.float32),
                usd=np.array([200.0, -100.0, -5.0, -145.0], dtype=np.float32),
                entry_price=np.array([1800.0, 1810.0, 1820.0, 1830.0], dtype=np.float64),
                stop_price=np.array([1795.0, 1815.0, 1815.0, 1825.0], dtype=np.float64),
                target_price=np.array([1810.0, 1800.0, 1830.0, 1840.0], dtype=np.float64),
                exit_price=np.array([1810.0, 1815.0, 1820.0, 1823.0], dtype=np.float64),
            )
        },
    )
    kept = studies._keep(identity, dict(folds=[dict(test_year=2015)]), out, trace=fake_trace)
    charts = PanelCharts(root)
    resp = study_traces.load_trace(
        charts,
        "GC",
        Path(kept["folder"]).name,
        int(ends_ns[0] // panel.NS),
        int(ends_ns[-1] // panel.NS),
        out,
    )
    d = resp["decisions"]
    # First-bar exit: entry_t is open of `consec + 1` (60s before exit_t), not collapsed to 0.
    assert d["t"][0] == int(ends_ns[consec] // panel.NS)
    assert d["entry_t"][0] == int((ends_ns[consec + 1] - panel.MINUTE) // panel.NS)
    assert d["exit_t"][0] == int(ends_ns[consec + 1] // panel.NS)
    assert d["exit_t"][0] - d["entry_t"][0] == 60
    # Across closure: entry_t is reopen bar's open (> decision_t, 60s before reopen bar's close).
    assert d["t"][1] == int(ends_ns[closure] // panel.NS)
    assert d["entry_t"][1] == int((ends_ns[closure + 1] - panel.MINUTE) // panel.NS)
    assert d["entry_t"][1] > d["t"][1]
    assert d["exit_t"][1] == int(ends_ns[closure + 2] // panel.NS)
    # Immediate beyond-bracket exit: exit_t equals entry_t (opening boundary, zero duration).
    assert d["entry_t"][2] == int((ends_ns[consec + 3] - panel.MINUTE) // panel.NS)
    assert d["exit_t"][2] == d["entry_t"][2]
    # Later-bar gap stop: exit_t is the stop bar's opening boundary (`end_ns - 60s`).
    assert d["exit_t"][3] == int((ends_ns[consec + 9] - panel.MINUTE) // panel.NS)

    # Earlier v1 trace without `exit_at_open` recovers the same gap-stop open boundary
    # from `side`, `stop_price`, `exit_price`, and `hit`.
    legacy_products = {
        "GC": {k: v for k, v in fake_trace["products"]["GC"].items() if k != "exit_at_open"}
    }
    legacy_id = studies._identity(
        "bracket", [gc], dict(horizon=15, entry="next_open", stops="gap", seed=99)
    )
    legacy_kept = studies._keep(
        legacy_id,
        dict(folds=[dict(test_year=2015)]),
        out,
        trace=fake_trace | dict(products=legacy_products),
    )
    legacy_resp = study_traces.load_trace(
        charts,
        "GC",
        Path(legacy_kept["folder"]).name,
        int(ends_ns[0] // panel.NS),
        int(ends_ns[-1] // panel.NS),
        out,
    )
    assert legacy_resp["decisions"]["exit_t"][3] == d["exit_t"][3]

    # Out-of-sample guard: a trace containing an otherwise valid pre-fold (training-year)
    # decision row must be rejected on read for both bracket and volatility studies.
    bad_bracket_products = {
        "GC": fake_trace["products"]["GC"]
        | dict(
            row=np.array([pre_fold_row, closure, consec + 2, consec + 5], dtype=np.int32),
            entry_row=np.array(
                [pre_fold_row + 1, closure + 1, consec + 3, consec + 6], dtype=np.int32
            ),
            exit_row=np.array(
                [pre_fold_row + 1, closure + 2, consec + 3, consec + 9], dtype=np.int32
            ),
        )
    }
    bad_b_id = studies._identity(
        "bracket", [gc], dict(horizon=15, entry="next_open", stops="gap", seed=101)
    )
    bad_b_kept = studies._keep(
        bad_b_id,
        dict(folds=[dict(test_year=2015)]),
        out,
        trace=fake_trace | dict(products=bad_bracket_products),
    )
    bad_b_run = Path(bad_b_kept["folder"]).name
    assert bad_b_run not in {
        s["id"] for s in study_traces.list_studies(charts, "GC", out)["studies"]
    }
    with pytest.raises(ValueError, match="outside declared out-of-sample test years"):
        study_traces.load_trace(
            charts,
            "GC",
            bad_b_run,
            int(ends_ns[0] // panel.NS),
            int(ends_ns[-1] // panel.NS),
            out,
        )

    bad_v_id = studies._identity("volatility", [gc], dict(horizon=15, seed=101))
    bad_v_trace = dict(
        study="volatility",
        options=dict(horizon=15),
        products={
            "GC": dict(
                row=np.array([pre_fold_row, consec], dtype=np.int32),
                forecast=np.array([0.1, 0.2], dtype=np.float32),
                clock=np.array([0.05, 0.1], dtype=np.float32),
                actual=np.array([0.12, 0.18], dtype=np.float32),
            )
        },
    )
    bad_v_kept = studies._keep(bad_v_id, dict(folds=[dict(test_year=2015)]), out, trace=bad_v_trace)
    bad_v_run = Path(bad_v_kept["folder"]).name
    assert bad_v_run not in {
        s["id"] for s in study_traces.list_studies(charts, "GC", out)["studies"]
    }
    with pytest.raises(ValueError, match="outside declared out-of-sample test years"):
        study_traces.load_trace(
            charts,
            "GC",
            bad_v_run,
            int(ends_ns[0] // panel.NS),
            int(ends_ns[-1] // panel.NS),
            out,
        )


def test_combine_publish_archives_legacy_overwritten_and_new_summaries(dev_panels, tmp_path):
    from backtest_runner import combine

    _, built = dev_panels
    out = tmp_path / "studies"
    identity = studies._identity("combine", built, dict(horizon=15))
    first = combine._publish(identity, dict(run=1), out)
    folder = Path(first["folder"])
    sha_first = hashlib.sha256((folder / "summary.json").read_bytes()).hexdigest()
    # Remove evidence/ so the first summary is a legacy pre-archive summary.json.
    shutil.rmtree(out / study_traces.EVIDENCE_DIR)
    assert not (out / study_traces.EVIDENCE_DIR).exists()
    combine._publish(identity, dict(run=2), out)
    sha_second = hashlib.sha256((folder / "summary.json").read_bytes()).hexdigest()
    assert sha_first != sha_second
    # Read both directly from evidence/<sha>.json to prove both were archived.
    ev = out / study_traces.EVIDENCE_DIR
    assert json.loads((ev / f"{sha_first}.json").read_bytes())["run"] == 1
    assert json.loads((ev / f"{sha_second}.json").read_bytes())["run"] == 2


def test_catalog_omits_malformed_manifest_and_incomplete_arrays_while_keeping_healthy_sibling(
    dev_panels, tmp_path
):
    root, built = dev_panels
    gc = built[0]
    out = tmp_path / "studies"
    dates = np.asarray(gc.base("date"), dtype=np.int64)
    in_2015 = int(np.flatnonzero(dates // 10000 == 2015)[0])
    ends_ns = np.asarray(gc.base("end_ns"), dtype=np.int64)
    t0, t1 = int(ends_ns[0] // panel.NS), int(ends_ns[-1] // panel.NS)

    # 1. One healthy traced volatility run.
    healthy_kept = studies.run(
        "volatility",
        ["GC"],
        root=root,
        out=out,
        horizon=15,
        every=15,
        first_test=2015,
    )
    healthy_id = Path(healthy_kept["folder"]).name

    # 2. A malformed folder whose `trace.json` contains a JSON list `[]`.
    list_folder = out / "volatility-000000000000"
    list_folder.mkdir(parents=True, exist_ok=True)
    (list_folder / study_traces.TRACE_MANIFEST).write_text("[]", encoding="utf-8")

    # 3. A digest-valid volatility trace whose `.npz` holds only an in-fold `row` array.
    incomplete_id = studies._identity("volatility", [gc], dict(horizon=15, seed=202))
    incomplete_kept = studies._keep(
        incomplete_id,
        dict(folds=[dict(test_year=2015)]),
        out,
        trace=dict(
            study="volatility",
            options=dict(horizon=15),
            products={"GC": dict(row=np.array([in_2015], dtype=np.int32))},
        ),
    )
    incomplete_run = Path(incomplete_kept["folder"]).name

    # 4. A digest-valid bracket trace with a non-1D array shape.
    bad_shape_id = studies._identity("bracket", [gc], dict(horizon=15, seed=203))
    bad_shape_arrays = {
        name: np.array([in_2015], dtype=np.int32)
        if name in ("row", "entry_row", "exit_row")
        else np.array([1], dtype=np.int8)
        if name in (*study_traces.BRACKET_INT_ARRAYS, *study_traces.BRACKET_BOOL_INT_ARRAYS)
        else np.array([1.0], dtype=np.float32)
        for name in study_traces.BRACKET_REQUIRED_ARRAYS
    }
    bad_shape_arrays["forecast"] = np.array([[0.2]], dtype=np.float32)
    bad_shape_kept = studies._keep(
        bad_shape_id,
        dict(folds=[dict(test_year=2015)]),
        out,
        trace=dict(
            study="bracket",
            options=dict(horizon=15, entry="close", stops="level", cost_model="base"),
            products={"GC": bad_shape_arrays},
        ),
    )
    bad_shape_run = Path(bad_shape_kept["folder"]).name

    # 5. A digest-valid volatility trace with non-numeric (string) forecast dtype.
    bad_dtype_id = studies._identity("volatility", [gc], dict(horizon=15, seed=204))
    bad_dtype_kept = studies._keep(
        bad_dtype_id,
        dict(folds=[dict(test_year=2015)]),
        out,
        trace=dict(
            study="volatility",
            options=dict(horizon=15),
            products={
                "GC": dict(
                    row=np.array([in_2015], dtype=np.int32),
                    forecast=np.array(["bad"]),
                    clock=np.array([0.1], dtype=np.float32),
                    actual=np.array([0.2], dtype=np.float32),
                )
            },
        ),
    )
    bad_dtype_run = Path(bad_dtype_kept["folder"]).name

    # 6. A digest-valid volatility trace whose manifest sets `"created_at": null`.
    null_created_id = studies._identity("volatility", [gc], dict(horizon=15, seed=205))
    null_created_kept = studies._keep(
        null_created_id,
        dict(folds=[dict(test_year=2015)]),
        out,
        trace=dict(
            study="volatility",
            options=dict(horizon=15),
            products={
                "GC": dict(
                    row=np.array([in_2015], dtype=np.int32),
                    forecast=np.array([0.1], dtype=np.float32),
                    clock=np.array([0.1], dtype=np.float32),
                    actual=np.array([0.2], dtype=np.float32),
                )
            },
        ),
    )
    null_created_folder = Path(null_created_kept["folder"])
    null_manifest = json.loads(
        (null_created_folder / study_traces.TRACE_MANIFEST).read_text(encoding="utf-8")
    ) | dict(created_at=None)
    (null_created_folder / study_traces.TRACE_MANIFEST).write_text(
        json.dumps(null_manifest), encoding="utf-8"
    )

    # 7. A digest-valid volatility summary with `"mean": []` (non-mapping nested field).
    bad_mean_id = studies._identity("volatility", [gc], dict(horizon=15, seed=206))
    bad_mean_kept = studies._keep(
        bad_mean_id,
        dict(folds=[dict(test_year=2015)], mean=[]),
        out,
        trace=dict(
            study="volatility",
            options=dict(horizon=15),
            products={
                "GC": dict(
                    row=np.array([in_2015], dtype=np.int32),
                    forecast=np.array([0.1], dtype=np.float32),
                    clock=np.array([0.1], dtype=np.float32),
                    actual=np.array([0.2], dtype=np.float32),
                )
            },
        ),
    )
    bad_mean_run = Path(bad_mean_kept["folder"]).name

    # 8. A digest-valid summary whose `panels` list mixes a valid `[product, panel_id]`
    #    pair with an empty `[]` entry (must not raise IndexError when building catalog).
    bad_panels_id = studies._identity("volatility", [gc], dict(horizon=15, seed=207))
    bad_panels_id = bad_panels_id | dict(panels=[*bad_panels_id["panels"], []])
    bad_panels_kept = studies._keep(
        bad_panels_id,
        dict(folds=[dict(test_year=2015)]),
        out,
        trace=dict(
            study="volatility",
            options=dict(horizon=15),
            products={
                "GC": dict(
                    row=np.array([in_2015], dtype=np.int32),
                    forecast=np.array([0.1], dtype=np.float32),
                    clock=np.array([0.1], dtype=np.float32),
                    actual=np.array([0.2], dtype=np.float32),
                )
            },
        ),
    )
    bad_panels_run = Path(bad_panels_kept["folder"]).name

    # 9. A digest-valid bracket summary with explicit `"ledger": null` (malformed mapping).
    null_ledger_id = studies._identity("bracket", [gc], dict(horizon=15, seed=208))
    good_bracket_arrays = {
        name: np.array([in_2015], dtype=np.int32)
        if name in ("row", "entry_row", "exit_row")
        else np.array([1], dtype=np.int8)
        if name in (*study_traces.BRACKET_INT_ARRAYS, *study_traces.BRACKET_BOOL_INT_ARRAYS)
        else np.array([1.0], dtype=np.float32)
        for name in study_traces.BRACKET_REQUIRED_ARRAYS
    }
    null_ledger_kept = studies._keep(
        null_ledger_id,
        dict(folds=[dict(test_year=2015)], ledger=None),
        out,
        trace=dict(
            study="bracket",
            options=dict(horizon=15, entry="close", stops="level", cost_model="base"),
            products={"GC": good_bracket_arrays},
        ),
    )
    null_ledger_run = Path(null_ledger_kept["folder"]).name

    # 10. A digest-valid trace whose manifest sets `products.GC.rows` to JSON `1e309`
    #     (parsed as `inf`, which previously raised `OverflowError` during `int()`).
    inf_rows_id = studies._identity("volatility", [gc], dict(horizon=15, seed=209))
    inf_rows_kept = studies._keep(
        inf_rows_id,
        dict(folds=[dict(test_year=2015)]),
        out,
        trace=dict(
            study="volatility",
            options=dict(horizon=15),
            products={
                "GC": dict(
                    row=np.array([in_2015], dtype=np.int32),
                    forecast=np.array([0.1], dtype=np.float32),
                    clock=np.array([0.1], dtype=np.float32),
                    actual=np.array([0.2], dtype=np.float32),
                )
            },
        ),
    )
    inf_rows_folder = Path(inf_rows_kept["folder"])
    raw_manifest_text = (inf_rows_folder / study_traces.TRACE_MANIFEST).read_text(encoding="utf-8")
    inf_gen = json.loads(raw_manifest_text)["generation"]
    (inf_rows_folder / study_traces.TRACE_MANIFEST).write_text(
        raw_manifest_text.replace('"rows": 1', '"rows": 1e309'), encoding="utf-8"
    )
    inf_gen_path = inf_rows_folder / inf_gen / study_traces.GENERATION_META
    inf_gen_path.write_text(
        inf_gen_path.read_text(encoding="utf-8").replace('"rows": 1', '"rows": 1e309'),
        encoding="utf-8",
    )
    inf_rows_run = inf_rows_folder.name

    # 11. A digest-valid trace whose manifest `products.GC.rows` disagrees with `len(row)`.
    mismatch_rows_id = studies._identity("volatility", [gc], dict(horizon=15, seed=210))
    mismatch_rows_kept = studies._keep(
        mismatch_rows_id,
        dict(folds=[dict(test_year=2015)]),
        out,
        trace=dict(
            study="volatility",
            options=dict(horizon=15),
            products={
                "GC": dict(
                    row=np.array([in_2015], dtype=np.int32),
                    forecast=np.array([0.1], dtype=np.float32),
                    clock=np.array([0.1], dtype=np.float32),
                    actual=np.array([0.2], dtype=np.float32),
                )
            },
        ),
    )
    mismatch_rows_folder = Path(mismatch_rows_kept["folder"])
    mismatch_manifest = json.loads(
        (mismatch_rows_folder / study_traces.TRACE_MANIFEST).read_text(encoding="utf-8")
    )
    mismatch_manifest["products"]["GC"]["rows"] = 99
    (mismatch_rows_folder / study_traces.TRACE_MANIFEST).write_text(
        json.dumps(mismatch_manifest), encoding="utf-8"
    )
    mismatch_gen_path = (
        mismatch_rows_folder / mismatch_manifest["generation"] / study_traces.GENERATION_META
    )
    mismatch_gen = json.loads(mismatch_gen_path.read_text(encoding="utf-8"))
    mismatch_gen["products"]["GC"]["rows"] = 99
    mismatch_gen_path.write_text(json.dumps(mismatch_gen), encoding="utf-8")
    mismatch_rows_run = mismatch_rows_folder.name

    # 12. Digest-valid volatility and bracket traces with `"horizon": 1e309`, deleted
    #     `options.horizon`, contradictory positive `options.horizon` (240 vs 15), or
    #     contradictory bracket `options.entry` (`close` vs `next_open`) must all be
    #     rejected by the shared manifest reader for BOTH endpoints (even after warm cache).
    bad_horizon_runs = []
    for st_name, st_opts, st_products, st_seed in (
        (
            "volatility",
            dict(horizon=15),
            {
                "GC": dict(
                    row=np.array([in_2015], dtype=np.int32),
                    forecast=np.array([0.1], dtype=np.float32),
                    clock=np.array([0.1], dtype=np.float32),
                    actual=np.array([0.2], dtype=np.float32),
                )
            },
            211,
        ),
        (
            "bracket",
            dict(horizon=15, entry="close", stops="level", cost_model="base"),
            {"GC": good_bracket_arrays},
            212,
        ),
    ):
        bh_id = studies._identity(st_name, [gc], dict(horizon=15, seed=st_seed))
        bh_kept = studies._keep(
            bh_id,
            dict(folds=[dict(test_year=2015)]),
            out,
            trace=dict(study=st_name, options=st_opts, products=st_products),
        )
        bh_folder = Path(bh_kept["folder"])
        raw_bh = (bh_folder / study_traces.TRACE_MANIFEST).read_text(encoding="utf-8")
        (bh_folder / study_traces.TRACE_MANIFEST).write_text(
            raw_bh.replace('"horizon": 15', '"horizon": 1e309'), encoding="utf-8"
        )
        bad_horizon_runs.append(bh_folder.name)

    # Deleted horizon and contradictory positive horizon (240 vs 15).
    for extra_seed, mutate in (
        (213, lambda m: m["options"].pop("horizon")),
        (214, lambda m: m["options"].__setitem__("horizon", 240)),
    ):
        ex_id = studies._identity("volatility", [gc], dict(horizon=15, seed=extra_seed))
        ex_kept = studies._keep(
            ex_id,
            dict(folds=[dict(test_year=2015)]),
            out,
            trace=dict(
                study="volatility",
                options=dict(horizon=15),
                products={
                    "GC": dict(
                        row=np.array([in_2015], dtype=np.int32),
                        forecast=np.array([0.1], dtype=np.float32),
                        clock=np.array([0.1], dtype=np.float32),
                        actual=np.array([0.2], dtype=np.float32),
                    )
                },
            ),
        )
        ex_folder = Path(ex_kept["folder"])
        ex_manifest = json.loads(
            (ex_folder / study_traces.TRACE_MANIFEST).read_text(encoding="utf-8")
        )
        mutate(ex_manifest)
        (ex_folder / study_traces.TRACE_MANIFEST).write_text(
            json.dumps(ex_manifest), encoding="utf-8"
        )
        bad_horizon_runs.append(ex_folder.name)

    # Bracket runs warmed on valid options (`entry="next_open"`, `stops="gap"`,
    # `cost_model="base"`), then each of the three manifest options independently tampered
    # must be rejected by BOTH `list_studies` and `load_trace`.
    warm_charts = PanelCharts(root)
    for tamper_seed, field, bad_val in (
        (215, "entry", "close"),
        (216, "stops", "level"),
        (217, "cost_model", "spread"),
    ):
        tm_opts = dict(horizon=15, entry="next_open", stops="gap", cost_model="base")
        tm_id = studies._identity("bracket", [gc], tm_opts | dict(seed=tamper_seed))
        tm_kept = studies._keep(
            tm_id,
            dict(folds=[dict(test_year=2015)]),
            out,
            trace=dict(study="bracket", options=tm_opts, products={"GC": good_bracket_arrays}),
        )
        tm_folder = Path(tm_kept["folder"])
        assert (
            study_traces.load_trace(warm_charts, "GC", tm_folder.name, t0, t1, out)["options"][
                field
            ]
            == tm_opts[field]
        )
        tm_manifest = json.loads(
            (tm_folder / study_traces.TRACE_MANIFEST).read_text(encoding="utf-8")
        )
        tm_manifest["options"][field] = bad_val
        (tm_folder / study_traces.TRACE_MANIFEST).write_text(
            json.dumps(tm_manifest), encoding="utf-8"
        )
        bad_horizon_runs.append(tm_folder.name)

    charts = PanelCharts(root)
    listed = study_traces.list_studies(charts, "GC", out)
    assert [s["id"] for s in listed["studies"]] == [healthy_id]
    # Healthy sibling remains selectable and servable.
    served = study_traces.load_trace(charts, "GC", healthy_id, t0, t1, out)
    assert served["study"] == "volatility" and len(served["series"]["t"]) > 0
    # Each malformed run is rejected cleanly on direct trace load.
    with pytest.raises(FileNotFoundError):
        study_traces.load_trace(charts, "GC", list_folder.name, t0, t1, out)
    with pytest.raises(FileNotFoundError):
        study_traces.load_trace(charts, "GC", null_created_folder.name, t0, t1, out)
    with pytest.raises(FileNotFoundError):
        study_traces.load_trace(charts, "GC", bad_panels_run, t0, t1, out)
    for bh_run in bad_horizon_runs:
        with pytest.raises(FileNotFoundError):
            study_traces.load_trace(charts, "GC", bh_run, t0, t1, out)
    with pytest.raises(ValueError, match="missing required arrays"):
        study_traces.load_trace(charts, "GC", incomplete_run, t0, t1, out)
    with pytest.raises(ValueError, match="invalid shape"):
        study_traces.load_trace(charts, "GC", bad_shape_run, t0, t1, out)
    with pytest.raises(ValueError, match="must be numeric"):
        study_traces.load_trace(charts, "GC", bad_dtype_run, t0, t1, out)
    with pytest.raises(ValueError, match="Expected mapping"):
        study_traces.load_trace(charts, "GC", bad_mean_run, t0, t1, out)
    with pytest.raises(ValueError, match="Expected mapping"):
        study_traces.load_trace(charts, "GC", null_ledger_run, t0, t1, out)
    with pytest.raises(ValueError, match="Expected integer for 'rows'"):
        study_traces.load_trace(charts, "GC", inf_rows_run, t0, t1, out)
    with pytest.raises(ValueError, match="does not match array length"):
        study_traces.load_trace(charts, "GC", mismatch_rows_run, t0, t1, out)

    # 13. Warm cache first on the healthy sibling, then mutate `products.GC.rows`
    #     (leaving `.npz` and summary unchanged) -> cache hit must NOT bypass row-count
    #     validation on either `list_studies` or `load_trace`.
    healthy_folder = Path(healthy_kept["folder"])
    healthy_manifest_path = healthy_folder / study_traces.TRACE_MANIFEST
    healthy_manifest_orig = healthy_manifest_path.read_text(encoding="utf-8")
    healthy_gen = json.loads(healthy_manifest_orig)["generation"]
    healthy_gen_path = healthy_folder / healthy_gen / study_traces.GENERATION_META
    healthy_gen_orig = healthy_gen_path.read_text(encoding="utf-8")
    tampered_manifest = json.loads(healthy_manifest_orig)
    tampered_manifest["products"]["GC"]["rows"] = 999999
    healthy_manifest_path.write_text(json.dumps(tampered_manifest), encoding="utf-8")
    tampered_gen = json.loads(healthy_gen_orig)
    tampered_gen["products"]["GC"]["rows"] = 999999
    healthy_gen_path.write_text(json.dumps(tampered_gen), encoding="utf-8")
    assert study_traces.list_studies(charts, "GC", out)["studies"] == []
    with pytest.raises(ValueError, match="does not match array length"):
        study_traces.load_trace(charts, "GC", healthy_id, t0, t1, out)
    healthy_manifest_path.write_text(
        healthy_manifest_orig.replace(f'"rows": {served["total"]}', '"rows": 1e309'),
        encoding="utf-8",
    )
    healthy_gen_path.write_text(
        healthy_gen_orig.replace(f'"rows": {served["total"]}', '"rows": 1e309'),
        encoding="utf-8",
    )
    assert study_traces.list_studies(charts, "GC", out)["studies"] == []
    with pytest.raises(ValueError, match="Expected integer for 'rows'"):
        study_traces.load_trace(charts, "GC", healthy_id, t0, t1, out)


def test_same_id_digest_mismatch_rejected_and_catalog_cache_avoids_17_run_thrash(
    dev_panels, tmp_path, monkeypatch
):
    root, built = dev_panels
    gc = built[0]
    dates = np.asarray(gc.base("date"), dtype=np.int64)
    in_2015 = int(np.flatnonzero(dates // 10000 == 2015)[0])
    ends_ns = np.asarray(gc.base("end_ns"), dtype=np.int64)
    t0, t1 = int(ends_ns[0] // panel.NS), int(ends_ns[-1] // panel.NS)
    charts = PanelCharts(root)

    # 1. Same-ID rewrite A -> B -> mismatched pointer (A's archived digest + B's generation)
    #    must be rejected by BOTH `list_studies` and `load_trace`, and restoring B's manifest
    #    must make both succeed again.
    out_swap = tmp_path / "same_id_swap"
    opts = dict(horizon=15, entry="close", stops="level", cost_model="base")
    same_id = studies._identity("bracket", [gc], opts)
    arr_a = {
        name: np.array([in_2015], dtype=np.int32)
        if name in ("row", "entry_row", "exit_row")
        else np.array([1], dtype=np.int8)
        if name in (*study_traces.BRACKET_INT_ARRAYS, *study_traces.BRACKET_BOOL_INT_ARRAYS)
        else np.array([1.0], dtype=np.float32)
        for name in study_traces.BRACKET_REQUIRED_ARRAYS
    }
    arr_b = arr_a | dict(usd=np.array([250.0], dtype=np.float32))
    kept_a = studies._keep(
        same_id,
        dict(folds=[dict(test_year=2015)], ledger=dict(GC=dict(trades=1, net_usd=1.0))),
        out_swap,
        trace=dict(study="bracket", options=opts, products={"GC": arr_a}),
    )
    folder = Path(kept_a["folder"])
    manifest_a = json.loads((folder / study_traces.TRACE_MANIFEST).read_text(encoding="utf-8"))
    sha_a = manifest_a["summary_sha256"]

    studies._keep(
        same_id,
        dict(folds=[dict(test_year=2015)], ledger=dict(GC=dict(trades=1, net_usd=250.0))),
        out_swap,
        trace=dict(study="bracket", options=opts, products={"GC": arr_b}),
    )
    manifest_b_raw = (folder / study_traces.TRACE_MANIFEST).read_text(encoding="utf-8")
    manifest_b = json.loads(manifest_b_raw)
    assert manifest_b["summary_sha256"] != sha_a
    # Pair A's archived digest with B's generation & product checksums.
    mismatched = manifest_b | dict(summary_sha256=sha_a)
    (folder / study_traces.TRACE_MANIFEST).write_text(json.dumps(mismatched), encoding="utf-8")
    assert study_traces.list_studies(charts, "GC", out_swap)["studies"] == []
    with pytest.raises(FileNotFoundError):
        study_traces.load_trace(charts, "GC", folder.name, t0, t1, out_swap)
    # Even if the generation directory were also renamed to match A's 12-char prefix,
    # `generation.json` inside the directory STILL rejects the mismatch for BOTH the
    # chart endpoints AND the current-summary reader (`committed_summary_bytes` /
    # `studies.stored`), while `_summary_sha256` inside `.npz` backs it up.
    forged_gen = f"trace-v1-{sha_a[:12]}-forged000001"
    shutil.copytree(folder / manifest_b["generation"], folder / forged_gen)
    (folder / study_traces.TRACE_MANIFEST).write_text(
        json.dumps(mismatched | dict(generation=forged_gen)), encoding="utf-8"
    )
    assert study_traces.list_studies(charts, "GC", out_swap)["studies"] == []
    with pytest.raises(FileNotFoundError):
        study_traces.load_trace(charts, "GC", folder.name, t0, t1, out_swap)
    with pytest.raises(ValueError, match="invalid or unverified trace manifest"):
        study_traces.committed_summary_bytes(folder)
    with pytest.raises(ValueError, match="invalid or unverified trace manifest"):
        studies.stored("bracket", [gc], out_swap, **opts)
    # Tampering with `options.offset` (or `seed`) in `trace.json` must also be rejected
    # because `generation.json` binds the complete trace options object.
    tampered_offset = json.loads(manifest_b_raw)
    tampered_offset["options"] = tampered_offset["options"] | dict(offset=14)
    (folder / study_traces.TRACE_MANIFEST).write_text(json.dumps(tampered_offset), encoding="utf-8")
    assert study_traces.list_studies(charts, "GC", out_swap)["studies"] == []
    with pytest.raises(FileNotFoundError):
        study_traces.load_trace(charts, "GC", folder.name, t0, t1, out_swap)
    # Restore B's valid manifest: chart endpoints AND current-summary reader succeed again.
    (folder / study_traces.TRACE_MANIFEST).write_text(manifest_b_raw, encoding="utf-8")
    assert [s["id"] for s in study_traces.list_studies(charts, "GC", out_swap)["studies"]] == [
        folder.name
    ]
    restored = study_traces.load_trace(charts, "GC", folder.name, t0, t1, out_swap)
    assert restored["summary_sha256"] == manifest_b["summary_sha256"]
    assert restored["equity"]["net_usd"] == 250.0
    assert (
        hashlib.sha256(study_traces.committed_summary_bytes(folder)).hexdigest()
        == manifest_b["summary_sha256"]
    )
    assert studies.stored("bracket", [gc], out_swap, **opts)["ledger"]["GC"]["net_usd"] == 250.0

    # 1b. Pooled two-product run: swapping `products["GC"]` with `products["CL"]` in
    #     `trace.json` must be rejected by both `list_studies` and `load_trace`, and
    #     restoring the original mapping makes both succeed again.
    cl = built[1]
    cl_dates = np.asarray(cl.base("date"), dtype=np.int64)
    cl_in_2015 = int(np.flatnonzero(cl_dates // 10000 == 2015)[0])
    out_pooled = tmp_path / "pooled_swap"
    pooled_id = studies._identity("volatility", [gc, cl], dict(horizon=15))
    pooled_kept = studies._keep(
        pooled_id,
        dict(folds=[dict(test_year=2015)]),
        out_pooled,
        trace=dict(
            study="volatility",
            options=dict(horizon=15),
            products={
                "GC": dict(
                    row=np.array([in_2015], dtype=np.int32),
                    forecast=np.array([0.1], dtype=np.float32),
                    clock=np.array([0.1], dtype=np.float32),
                    actual=np.array([0.2], dtype=np.float32),
                ),
                "CL": dict(
                    row=np.array([cl_in_2015], dtype=np.int32),
                    forecast=np.array([0.9], dtype=np.float32),
                    clock=np.array([0.5], dtype=np.float32),
                    actual=np.array([0.8], dtype=np.float32),
                ),
            },
        ),
    )
    pooled_folder = Path(pooled_kept["folder"])
    pooled_manifest_orig = (pooled_folder / study_traces.TRACE_MANIFEST).read_text(encoding="utf-8")
    swapped_prod = json.loads(pooled_manifest_orig)
    swapped_prod["products"]["GC"] = swapped_prod["products"]["CL"]
    (pooled_folder / study_traces.TRACE_MANIFEST).write_text(
        json.dumps(swapped_prod), encoding="utf-8"
    )
    assert study_traces.list_studies(charts, "GC", out_pooled)["studies"] == []
    with pytest.raises(FileNotFoundError):
        study_traces.load_trace(charts, "GC", pooled_folder.name, t0, t1, out_pooled)
    # Also exercise the embedded `_product` check directly: overwrite `GC.npz` with `CL.npz`
    # and match its checksum in BOTH `trace.json` and `generation.json` so only `_product`
    # inside the `.npz` catches the cross-product swap.
    pooled_manifest_dict = json.loads(pooled_manifest_orig)
    pooled_gen_dir = pooled_folder / pooled_manifest_dict["generation"]
    gc_npz = pooled_gen_dir / "GC.npz"
    cl_npz = pooled_gen_dir / "CL.npz"
    gc_npz_orig = gc_npz.read_bytes()
    pooled_gen_meta_path = pooled_gen_dir / study_traces.GENERATION_META
    pooled_gen_meta_orig = pooled_gen_meta_path.read_text(encoding="utf-8")
    gc_npz.write_bytes(cl_npz.read_bytes())
    cl_sha = pooled_manifest_dict["products"]["CL"]["sha256"]
    forged_prod_manifest = json.loads(pooled_manifest_orig)
    forged_prod_manifest["products"]["GC"]["sha256"] = cl_sha
    (pooled_folder / study_traces.TRACE_MANIFEST).write_text(
        json.dumps(forged_prod_manifest), encoding="utf-8"
    )
    forged_prod_gen = json.loads(pooled_gen_meta_orig)
    forged_prod_gen["products"]["GC"]["sha256"] = cl_sha
    pooled_gen_meta_path.write_text(json.dumps(forged_prod_gen), encoding="utf-8")
    assert study_traces.list_studies(charts, "GC", out_pooled)["studies"] == []
    with pytest.raises(ValueError, match="product file belongs to 'CL', not 'GC'"):
        study_traces.load_trace(charts, "GC", pooled_folder.name, t0, t1, out_pooled)
    # Restore original GC.npz, trace.json, and generation.json: GC returns its 0.1 forecast.
    gc_npz.write_bytes(gc_npz_orig)
    pooled_gen_meta_path.write_text(pooled_gen_meta_orig, encoding="utf-8")
    (pooled_folder / study_traces.TRACE_MANIFEST).write_text(pooled_manifest_orig, encoding="utf-8")
    assert [s["id"] for s in study_traces.list_studies(charts, "GC", out_pooled)["studies"]] == [
        pooled_folder.name
    ]
    gc_restored = study_traces.load_trace(charts, "GC", pooled_folder.name, t0, t1, out_pooled)
    assert gc_restored["series"]["forecast"][0] == pytest.approx(0.1, abs=1e-4)

    # 1c. Single-read TOCTOU guard: replacing the `.npz` file on disk AFTER the checksum
    #     `read_bytes()` call and BEFORE `np.load` must still decode the verified bytes
    #     (returning the verified `0.1` forecast, not the unverified replacement).
    out_toctou = tmp_path / "toctou_npz"
    toctou_id = studies._identity("volatility", [gc], dict(horizon=15, seed=303))
    toctou_kept = studies._keep(
        toctou_id,
        dict(folds=[dict(test_year=2015)]),
        out_toctou,
        trace=dict(
            study="volatility",
            options=dict(horizon=15),
            products={
                "GC": dict(
                    row=np.array([in_2015], dtype=np.int32),
                    forecast=np.array([0.1], dtype=np.float32),
                    clock=np.array([0.1], dtype=np.float32),
                    actual=np.array([0.2], dtype=np.float32),
                )
            },
        ),
    )
    toctou_folder = Path(toctou_kept["folder"])
    toctou_manifest = json.loads(
        (toctou_folder / study_traces.TRACE_MANIFEST).read_text(encoding="utf-8")
    )
    toctou_npz = toctou_folder / toctou_manifest["generation"] / "GC.npz"
    real_np_load_toctou = study_traces.np.load

    def swap_file_before_decode(source, *args, **kwargs):
        # Replace the file on disk with a different forecast (9.9) right as `np.load` runs.
        np.savez_compressed(
            toctou_npz,
            row=np.array([in_2015], dtype=np.int32),
            forecast=np.array([9.9], dtype=np.float32),
            clock=np.array([0.1], dtype=np.float32),
            actual=np.array([0.2], dtype=np.float32),
            _summary_sha256=np.array(toctou_manifest["summary_sha256"], dtype="U64"),
            _product=np.array("GC", dtype="U32"),
        )
        return real_np_load_toctou(source, *args, **kwargs)

    with monkeypatch.context() as toctou_ctx:
        toctou_ctx.setattr(study_traces.np, "load", swap_file_before_decode)
        toctou_resp = study_traces.load_trace(charts, "GC", toctou_folder.name, t0, t1, out_toctou)
    assert toctou_resp["series"]["forecast"][0] == pytest.approx(0.1, abs=1e-4)

    # 2. Listing 17 valid runs (> _TRACE_CACHE_MAX = 16) uses the lightweight catalog cache
    #    so a second `list_studies` call performs zero `.npz` decompressions AND never
    #    evicts a previously warmed full trace from `_TRACE_CACHE`.
    out_many = tmp_path / "many_runs"
    many_ids = []
    for seed in range(17):
        v_id = studies._identity("volatility", [gc], dict(horizon=15, seed=seed))
        kept_many = studies._keep(
            v_id,
            dict(folds=[dict(test_year=2015)]),
            out_many,
            trace=dict(
                study="volatility",
                options=dict(horizon=15),
                products={
                    "GC": dict(
                        row=np.array([in_2015], dtype=np.int32),
                        forecast=np.array([0.1], dtype=np.float32),
                        clock=np.array([0.1], dtype=np.float32),
                        actual=np.array([0.2], dtype=np.float32),
                    )
                },
            ),
        )
        many_ids.append(Path(kept_many["folder"]).name)
    # Warm one full trace in `_TRACE_CACHE` BEFORE listing all 17 runs.
    study_traces.load_trace(charts, "GC", many_ids[0], t0, t1, out_many)
    first_list = study_traces.list_studies(charts, "GC", out_many)
    assert len(first_list["studies"]) == 17
    np_loads = 0
    real_np_load = study_traces.np.load

    def counting_load(*args, **kwargs):
        nonlocal np_loads
        np_loads += 1
        return real_np_load(*args, **kwargs)

    with monkeypatch.context() as ctx:
        ctx.setattr(study_traces.np, "load", counting_load)
        second_list = study_traces.list_studies(charts, "GC", out_many)
        reloaded_warm = study_traces.load_trace(charts, "GC", many_ids[0], t0, t1, out_many)
    assert len(second_list["studies"]) == 17
    assert reloaded_warm["study"] == "volatility"
    assert np_loads == 0

    # 3. Striding never exceeds `cap` while preserving both endpoints (e.g. 4000 -> 2000).
    strided, stride = study_traces._stride_indices(np.arange(4000), 2000)
    assert len(strided) == 2000 and stride == 2
    assert int(strided[0]) == 0 and int(strided[-1]) == 3999
