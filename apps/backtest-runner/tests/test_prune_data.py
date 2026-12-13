"""Unit tests for the safe, dry-run-by-default research data pruner."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import numpy as np
import pytest
from backtest_runner import bar_cli, prune_data
from backtest_runner.feature_archive import fingerprint
from backtest_runner.second_archive import FORMAT
from backtest_runner.session_pilot import digest


def _make_panel(
    panel_root: Path,
    product: str,
    period: str,
    suffix: str,
    *,
    mtime_ns: int,
    start: str = "2010-06-07",
    end: str = "2022-12-31",
    horizons: list[int] | None = None,
    stop: float = 1.0,
    target: float = 2.0,
    peers: dict[str, str] | None = None,
    complete: bool = True,
    payload: bytes = b"x" * 128,
) -> tuple[Path, str]:
    panel_id = (suffix + "0" * 64)[:64]
    folder = panel_root / f"{product}-{period}-{suffix}"
    (folder / "features").mkdir(parents=True)
    (folder / "features" / "rsi_15.npy").write_bytes(payload)
    (folder / "labels").mkdir(parents=True)
    (folder / "labels" / "move_5.npy").write_bytes(payload)
    if complete:
        (folder / "base").mkdir(parents=True)
        for name in (
            "end_ns.npy",
            "date.npy",
            "state.npy",
            "volume.npy",
            "segment.npy",
            "tick.npy",
        ):
            (folder / "base" / name).write_bytes(payload)
    manifest = folder / "manifest.json"
    doc: dict = dict(
        product=product,
        period=period,
        start=start,
        end=end,
        horizons=[5, 15, 60, 240] if horizons is None else horizons,
        stop=stop,
        target=target,
        panel_id=panel_id,
        features=[dict(name="rsi_15")],
        labels=[dict(name="move_5")],
    )
    if peers is not None:
        doc["peers"] = peers
    manifest.write_text(json.dumps(doc))
    os.utime(manifest, ns=(mtime_ns, mtime_ns))
    return folder, panel_id


def _make_seconds_revision(
    store: Path,
    product: str,
    *,
    day: str = "2021-11-22",
    rows_value: int = 1,
    include_state: bool = True,
    include_pivots: bool = False,
    write_current: bool = True,
) -> tuple[Path, str]:
    prod_dir = store / product
    part_dir = prod_dir / day
    part_dir.mkdir(parents=True, exist_ok=True)
    rows_path = part_dir / "rows.npz"
    np.savez(rows_path, raw=np.full((4, 6), rows_value, dtype=np.int64))
    day_meta = dict(
        day=day,
        id=day,
        symbol=f"{product}Z1",
        rows_sha=digest(rows_path),
    )
    if include_state:
        state_path = part_dir / "state.npz"
        np.savez(state_path, daily_bars=np.full((2, 4), rows_value, dtype=np.int64))
        day_meta["state_sha"] = digest(state_path)
    if include_pivots:
        pivots_path = part_dir / "pivots.npz"
        np.savez(pivots_path, price_high_15=np.full(2, rows_value, dtype=np.int64))
        day_meta["pivots_sha"] = digest(pivots_path)
    (part_dir / "day.json").write_text(json.dumps(day_meta))
    spec = dict(
        format=FORMAT,
        product=product,
        days={day: day_meta},
        features={},
    )
    rev = fingerprint(spec)
    (prod_dir / f"{rev}.json").write_text(json.dumps(spec))
    if write_current:
        (prod_dir / "current").write_text(rev)
    return prod_dir, rev


def test_prune_data_deletes_only_verified_seconds_and_keeps_panels_report_only(tmp_path):
    root = tmp_path / "research"
    panel_root = root / "panel"

    # Three GC full-range development panels:
    # - gc_old is unreferenced and superseded -> reported in advisory_panels (NOT auto-deleted)
    # - gc_mid is referenced by a published study -> protected
    # - gc_new is latest complete -> kept
    # - gc_incomplete is newer by mtime but missing base/ -> must NOT displace gc_new!
    gc_old, _ = _make_panel(panel_root, "GC", "development", "1111aaaa1111", mtime_ns=1_000_000_000)
    gc_mid, gc_mid_id = _make_panel(
        panel_root, "GC", "development", "2222bbbb2222", mtime_ns=2_000_000_000
    )
    gc_new, _ = _make_panel(panel_root, "GC", "development", "3333cccc3333", mtime_ns=3_000_000_000)
    gc_incomplete, _ = _make_panel(
        panel_root,
        "GC",
        "development",
        "aaaa9999aaaa",
        mtime_ns=9_000_000_000,
        complete=False,
    )

    # A newer bounded-date GC development panel must NEVER displace the full-range panel.
    gc_bounded, _ = _make_panel(
        panel_root,
        "GC",
        "development",
        "6666ffff6666",
        mtime_ns=9_500_000_000,
        start="2021-11-01",
        end="2021-11-30",
    )

    # ZN older panel is referenced as a peer of gc_mid -> transitively protected!
    zn_peer_old, zn_peer_id = _make_panel(
        panel_root, "ZN", "development", "7777aaaa7777", mtime_ns=1_000_000_000
    )
    zn_unreferenced, _ = _make_panel(
        panel_root, "ZN", "development", "8888bbbb8888", mtime_ns=1_500_000_000
    )
    zn_new, _ = _make_panel(panel_root, "ZN", "development", "9999cccc9999", mtime_ns=2_500_000_000)
    gc_mid_manifest = json.loads((gc_mid / "manifest.json").read_text())
    gc_mid_manifest["peers"] = {"ZN": zn_peer_id}
    (gc_mid / "manifest.json").write_text(json.dumps(gc_mid_manifest))
    os.utime(gc_mid / "manifest.json", ns=(2_000_000_000, 2_000_000_000))

    # ES older panel is referenced by looks.jsonl -> protected!
    es_look, es_look_id = _make_panel(
        panel_root, "ES", "development", "5555eeee5555", mtime_ns=1_000_000_000
    )
    es_new, _ = _make_panel(panel_root, "ES", "development", "5555ffff5555", mtime_ns=2_000_000_000)

    gc_conf, _ = _make_panel(
        panel_root, "GC", "confirmation", "4444dddd4444", mtime_ns=1_500_000_000
    )

    study_dir = root / "studies" / "screen-abc123456789"
    study_dir.mkdir(parents=True)
    (study_dir / "summary.json").write_text(
        json.dumps(dict(identity=dict(panels=[["GC", gc_mid_id]])))
    )
    looks = root / "looks.jsonl"
    looks.write_text(json.dumps(dict(read="r1", revisions={"ES": f"{es_look_id}.1700000"})) + "\n")

    # Active canonical seconds store with verified copies of GC and ES.
    active_seconds = root / "seconds"
    _make_seconds_revision(active_seconds, "GC", day="2021-11-22", rows_value=10)
    _make_seconds_revision(active_seconds, "ES", day="2021-11-22", rows_value=20)

    # Fully verified hash & date duplicates -> safe to prune.
    dup_hash = root / "seconds-951a835"
    _make_seconds_revision(dup_hash, "GC", day="2021-11-22", rows_value=10)
    (dup_hash / "GC" / ".writer").write_text("")
    dup_date = root / "seconds-2026-12-08"
    _make_seconds_revision(dup_date, "GC", day="2021-11-22", rows_value=10)
    _make_seconds_revision(dup_date, "ES", day="2021-11-22", rows_value=20)

    # Seconds duplicate with a DIFFERENT revision -> must NOT be pruned!
    dup_distinct_rev = root / "seconds-deadbeef"
    _make_seconds_revision(dup_distinct_rev, "GC", day="2021-12-01", rows_value=99)

    # Protected siblings & files that must NEVER be touched.
    sources = root / "second-sources" / "GC"
    sources.mkdir(parents=True)
    (sources / "manifest.json").write_text("{}")
    annotations = root / "annotations.jsonl"
    annotations.write_text('{"id":"abcdef012345"}\n')
    evidence = root / "studies" / "evidence" / "run-1"
    evidence.mkdir(parents=True)
    (evidence / "summary.json").write_text("{}")

    dry = prune_data.prune_research_data(root)
    assert dry["dry_run"] is True
    assert dry["warnings"] == []
    assert dry["deleted_count"] == 0
    assert dry["reclaimed_bytes"] == 0
    # Only verified seconds duplicates are auto-deletable candidates.
    rels = {c["relative_path"] for c in dry["candidates"]}
    assert rels == {"seconds-951a835", "seconds-2026-12-08"}
    # Unreferenced panels are reported advisory-only, and incomplete gc_incomplete did NOT
    # displace complete gc_new.
    assert dry["kept"]["panels"]["GC-development:2010-06-07..2022-12-31"] == (
        "panel/GC-development-3333cccc3333"
    )
    advisory_rels = {c["relative_path"] for c in dry["advisory_panels"]}
    assert advisory_rels == {
        "panel/GC-development-1111aaaa1111",
        "panel/GC-development-aaaa9999aaaa",
        "panel/ZN-development-8888bbbb8888",
    }
    assert all(item["report_only"] is True for item in dry["advisory_panels"])
    assert set(dry["kept"]["protected_panels"]) == {
        "panel/ES-development-5555eeee5555",
        "panel/GC-development-2222bbbb2222",
        "panel/ZN-development-7777aaaa7777",
    }
    assert dry["kept"]["seconds"] == "seconds"
    assert dry["reclaimable_bytes"] == sum(c["bytes"] for c in dry["candidates"])
    assert dry["reclaimable_bytes"] > 0

    applied = prune_data.prune_research_data(root, apply=True)
    assert applied["dry_run"] is False
    assert applied["deleted_count"] == 2
    assert applied["reclaimed_bytes"] == dry["reclaimable_bytes"]
    assert set(applied["deleted"]) == rels

    assert not dup_hash.exists()
    assert not dup_date.exists()

    # ALL panels (including advisory panels) and protected artifacts remain intact on disk!
    assert gc_old.exists()
    assert gc_mid.exists()
    assert gc_new.exists()
    assert gc_incomplete.exists()
    assert gc_bounded.exists()
    assert gc_conf.exists()
    assert zn_peer_old.exists()
    assert zn_unreferenced.exists()
    assert zn_new.exists()
    assert es_look.exists()
    assert es_new.exists()
    assert active_seconds.exists()
    assert dup_distinct_rev.exists()
    assert sources.exists()
    assert annotations.is_file()
    assert looks.is_file()
    assert (evidence / "summary.json").is_file()

    # Re-running is idempotent with zero remaining auto-deletable candidates.
    second_pass = prune_data.prune_research_data(root)
    assert second_pass["candidate_count"] == 0
    assert second_pass["reclaimable_bytes"] == 0


def test_prune_data_seconds_preserves_active_symlinks_unknown_dotfiles_and_corrupt_copies(tmp_path):
    """Symlinked active partitions, unknown hidden files, or corrupt copies preserve seconds-*."""
    # 1. Active seconds/GC/<partition> is a directory symlink pointing INTO the backup!
    #    Deleting the backup would break the active store -> MUST preserve.
    sym_root = tmp_path / "research_active_symlink"
    dup_sym = sym_root / "seconds-951a835"
    _, rev = _make_seconds_revision(dup_sym, "GC", day="2021-11-22", rows_value=10)
    act_gc = sym_root / "seconds" / "GC"
    act_gc.mkdir(parents=True)
    (act_gc / f"{rev}.json").write_text((dup_sym / "GC" / f"{rev}.json").read_text())
    (act_gc / "current").write_text(rev)
    (act_gc / "2021-11-22").symlink_to(dup_sym / "GC" / "2021-11-22")
    assert prune_data.prune_research_data(sym_root, apply=True)["deleted_count"] == 0
    assert dup_sym.exists()

    # 1b. Active seconds/GC/current is a symlink pointing INTO the backup even though
    #     manifest and partitions are real copies -> MUST preserve!
    cur_sym_root = tmp_path / "research_active_current_symlink"
    dup_cur = cur_sym_root / "seconds-951a835"
    _make_seconds_revision(dup_cur, "GC", day="2021-11-22", rows_value=10)
    _make_seconds_revision(cur_sym_root / "seconds", "GC", day="2021-11-22", rows_value=10)
    (cur_sym_root / "seconds" / "GC" / "current").unlink()
    (cur_sym_root / "seconds" / "GC" / "current").symlink_to(dup_cur / "GC" / "current")
    assert prune_data.prune_research_data(cur_sym_root, apply=True)["deleted_count"] == 0
    assert dup_cur.exists()

    # 1c. Traversal symlink (seconds/ZN/current -> ../../seconds-951a835/../preserved):
    #     ANY symlink inside active seconds/ preserves candidates and keeps the link usable!
    two_hop_root = tmp_path / "research_two_hop"
    dup_two = two_hop_root / "seconds-951a835"
    _make_seconds_revision(dup_two, "GC", day="2021-11-22", rows_value=10)
    _make_seconds_revision(two_hop_root / "seconds", "GC", day="2021-11-22", rows_value=10)
    preserved = two_hop_root / "preserved" / "ZN"
    preserved.mkdir(parents=True)
    (preserved / "current").write_text("b" * 64)
    (two_hop_root / "seconds" / "ZN").mkdir(parents=True)
    zn_link = two_hop_root / "seconds" / "ZN" / "current"
    zn_link.symlink_to("../../seconds-951a835/../preserved/ZN/current")
    res_two = prune_data.prune_research_data(two_hop_root, apply=True)
    assert res_two["deleted_count"] == 0
    assert res_two["warnings"]
    assert dup_two.exists()
    assert zn_link.read_text() == "b" * 64

    # 2. Missing active partition file.
    bad_active_root = tmp_path / "research_missing_part"
    _make_seconds_revision(bad_active_root / "seconds", "GC", day="2021-11-22", rows_value=10)
    (bad_active_root / "seconds" / "GC" / "2021-11-22" / "rows.npz").unlink()
    dup_missing = bad_active_root / "seconds-951a835"
    _make_seconds_revision(dup_missing, "GC", day="2021-11-22", rows_value=10)
    assert prune_data.prune_research_data(bad_active_root, apply=True)["deleted_count"] == 0
    assert dup_missing.exists()

    # 3. Active partition bytes differ from manifest sha.
    bad_sha_root = tmp_path / "research_bad_sha"
    _make_seconds_revision(bad_sha_root / "seconds", "GC", day="2021-11-22", rows_value=10)
    (bad_sha_root / "seconds" / "GC" / "2021-11-22" / "rows.npz").write_bytes(b"corrupted")
    dup_bad_sha = bad_sha_root / "seconds-951a835"
    _make_seconds_revision(dup_bad_sha, "GC", day="2021-11-22", rows_value=10)
    assert prune_data.prune_research_data(bad_sha_root, apply=True)["deleted_count"] == 0
    assert dup_bad_sha.exists()

    root = tmp_path / "research"
    _make_seconds_revision(root / "seconds", "GC", day="2021-11-22", rows_value=10)

    # 4. Extra unreferenced file inside candidate product dir.
    dup_extra = root / "seconds-aaaa1111"
    _make_seconds_revision(dup_extra, "GC", day="2021-11-22", rows_value=10)
    (dup_extra / "GC" / "notes.txt").write_text("keep me")

    # 5. Unknown hidden file (not in ALLOWED_SECONDS_DOTFILES) inside candidate dir.
    dup_hidden = root / "seconds-dddd4444"
    _make_seconds_revision(dup_hidden, "GC", day="2021-11-22", rows_value=10)
    (dup_hidden / "GC" / ".custom-pin").write_text("keep me")

    # 6. Extra unreferenced partition dir inside candidate product dir.
    dup_unreferenced_part = root / "seconds-bbbb2222"
    _make_seconds_revision(dup_unreferenced_part, "GC", day="2021-11-22", rows_value=10)
    (dup_unreferenced_part / "GC" / "2021-12-01").mkdir()
    (dup_unreferenced_part / "GC" / "2021-12-01" / "rows.npz").write_bytes(b"extra")

    # 7. Candidate with only a `current` file and no verified manifest.
    dup_bare = root / "seconds-cccc3333"
    (dup_bare / "GC").mkdir(parents=True)
    (dup_bare / "GC" / "current").write_text("a" * 64)

    report = prune_data.prune_research_data(root, apply=True)
    assert report["candidate_count"] == 0
    assert report["deleted_count"] == 0
    assert dup_extra.exists()
    assert dup_hidden.exists()
    assert dup_unreferenced_part.exists()
    assert dup_bare.exists()


def test_prune_data_fails_closed_on_corrupt_study_or_looks_metadata(tmp_path):
    """Unreadable/malformed study JSON or looks.jsonl reports warnings and zero advisory panels."""
    root = tmp_path / "research"
    panel_root = root / "panel"
    p_old, _ = _make_panel(panel_root, "GC", "development", "1111aaaa1111", mtime_ns=1_000_000_000)
    p_new, _ = _make_panel(panel_root, "GC", "development", "2222bbbb2222", mtime_ns=2_000_000_000)

    bad_study = root / "studies" / "screen-broken"
    bad_study.mkdir(parents=True)
    (bad_study / "summary.json").write_text("{not valid json")

    res = prune_data.prune_research_data(root, apply=True)
    assert res["advisory_panel_count"] == 0
    assert res["deleted_count"] == 0
    assert res["warnings"]
    assert p_old.exists() and p_new.exists()

    (bad_study / "summary.json").write_text("{}")
    (root / "looks.jsonl").write_text("{broken\n")
    res2 = prune_data.prune_research_data(root, apply=True)
    assert res2["advisory_panel_count"] == 0
    assert res2["deleted_count"] == 0
    assert res2["warnings"]
    assert p_old.exists() and p_new.exists()


def test_prune_data_skips_seconds_duplicates_when_active_seconds_missing(tmp_path):
    root = tmp_path / "research"
    dup = root / "seconds-951a835"
    _make_seconds_revision(dup, "GC")

    report = prune_data.prune_research_data(root, apply=True)
    assert report["candidate_count"] == 0
    assert report["deleted_count"] == 0
    assert dup.exists()


def test_prune_data_refuses_databento_and_ignores_symlinks(tmp_path):
    databento_dir = tmp_path / "data" / "databento"
    databento_dir.mkdir(parents=True)
    with pytest.raises(ValueError, match="databento"):
        prune_data.prune_research_data(databento_dir)

    root = tmp_path / "research"
    panel_root = root / "panel"
    outside, _ = _make_panel(tmp_path, "GC", "development", "aaaa1111aaaa", mtime_ns=1_000_000_000)
    _make_panel(panel_root, "GC", "development", "bbbb2222bbbb", mtime_ns=9_000_000_000)
    link_panel = panel_root / "GC-development-aaaa1111aaaa"
    link_panel.symlink_to(outside)

    active_seconds = root / "seconds"
    _make_seconds_revision(active_seconds, "GC")
    outside_sec = tmp_path / "outside-seconds"
    _make_seconds_revision(outside_sec, "GC")
    link_sec = root / "seconds-951a835"
    link_sec.symlink_to(outside_sec)

    report = prune_data.prune_research_data(root, apply=True)
    assert report["candidate_count"] == 0
    assert report["deleted_count"] == 0
    assert outside.exists() and outside_sec.exists()


def test_prune_data_cli_dry_run_and_apply(tmp_path, monkeypatch, capsys):
    root = tmp_path / "research"
    _make_seconds_revision(root / "seconds", "GC", day="2021-11-22", rows_value=10)
    dup = root / "seconds-951a835"
    _make_seconds_revision(dup, "GC", day="2021-11-22", rows_value=10)

    monkeypatch.setattr(sys, "argv", ["research", "prune-data", "--root", str(root)])
    bar_cli.main()
    dry = json.loads(capsys.readouterr().out)
    assert dry["dry_run"] is True
    assert dry["candidate_count"] == 1
    assert dup.exists()

    monkeypatch.setattr(sys, "argv", ["research", "prune-data", "--root", str(root), "--apply"])
    bar_cli.main()
    applied = json.loads(capsys.readouterr().out)
    assert applied["dry_run"] is False
    assert applied["deleted_count"] == 1
    assert not dup.exists() and (root / "seconds").exists()


def test_prune_data_apply_aborts_when_candidate_changes_or_writer_active(tmp_path, monkeypatch):
    """A revision published after discovery or an active `.writer` lock preserves the candidate."""
    import fcntl

    # 1. New unverified revision arrives between discovery and deletion.
    root = tmp_path / "research_race"
    _make_seconds_revision(root / "seconds", "GC", day="2021-11-22", rows_value=10)
    dup = root / "seconds-951a835"
    _make_seconds_revision(dup, "GC", day="2021-11-22", rows_value=10)

    real_delete = prune_data._delete_verified_seconds_candidate

    def inject_revision_before_delete(path, root_resolved, active_seconds):
        _make_seconds_revision(path, "GC", day="2021-12-01", rows_value=99)
        return real_delete(path, root_resolved, active_seconds)

    monkeypatch.setattr(
        prune_data, "_delete_verified_seconds_candidate", inject_revision_before_delete
    )
    res = prune_data.prune_research_data(root, apply=True)
    assert res["deleted_count"] == 0
    assert any("changed before deletion" in w for w in res["warnings"])
    assert dup.exists()
    assert (dup / "GC" / "2021-12-01" / "rows.npz").is_file()

    # 2. Active `.writer` flock held by a concurrent publisher -> skipped WITHOUT renaming!
    monkeypatch.setattr(prune_data, "_delete_verified_seconds_candidate", real_delete)
    root2 = tmp_path / "research_locked"
    _make_seconds_revision(root2 / "seconds", "GC", day="2021-11-22", rows_value=10)
    dup2 = root2 / "seconds-951a835"
    _make_seconds_revision(dup2, "GC", day="2021-11-22", rows_value=10)
    writer_lock = dup2 / "GC" / ".writer"
    with writer_lock.open("a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        res2 = prune_data.prune_research_data(root2, apply=True)
    assert res2["deleted_count"] == 0
    assert any("active writer" in w for w in res2["warnings"])
    assert dup2.exists()
    assert not list(root2.glob(".prune-staging-*"))

    # 3. Partial deletion failure leaves the damaged tree quarantined (never restored to dup3).
    root3 = tmp_path / "research_partial_fail"
    _make_seconds_revision(root3 / "seconds", "GC", day="2021-11-22", rows_value=10)
    dup3 = root3 / "seconds-951a835"
    _make_seconds_revision(dup3, "GC", day="2021-11-22", rows_value=10)

    def failing_rmtree(staged_path):
        # Remove one file then fail mid-way.
        (Path(staged_path) / "GC" / "current").unlink()
        raise PermissionError("simulated unlink failure")

    monkeypatch.setattr(prune_data.shutil, "rmtree", failing_rmtree)
    res3 = prune_data.prune_research_data(root3, apply=True)
    assert res3["deleted_count"] == 0
    assert any("quarantined at" in w for w in res3["warnings"])
    assert not dup3.exists()
    assert len(list(root3.glob(".prune-staging-seconds-951a835-*"))) == 1


def test_prune_data_verifies_pivots_sidecar_and_preserves_corrupt_copy(tmp_path):
    root = tmp_path / "research_pivots"
    active_prod, _ = _make_seconds_revision(
        root / "seconds", "GC", day="2021-11-22", rows_value=7, include_pivots=True
    )
    dup = root / "seconds-951a835"
    dup_prod, _ = _make_seconds_revision(
        dup, "GC", day="2021-11-22", rows_value=7, include_pivots=True
    )

    # Corrupt pivots.npz in the duplicate must preserve the duplicate.
    dup_pivots = dup_prod / "2021-11-22" / "pivots.npz"
    valid_bytes = dup_pivots.read_bytes()
    dup_pivots.write_bytes(b"corrupt")
    assert prune_data.prune_research_data(root, apply=True)["deleted_count"] == 0
    assert dup.exists()

    # Corrupt pivots.npz in active must also preserve the duplicate.
    dup_pivots.write_bytes(valid_bytes)
    active_pivots = active_prod / "2021-11-22" / "pivots.npz"
    active_pivots.write_bytes(b"corrupt")
    assert prune_data.prune_research_data(root, apply=True)["deleted_count"] == 0
    assert dup.exists()

    # After restoring valid pivots.npz, the verified duplicate is deleted cleanly.
    active_pivots.write_bytes(valid_bytes)
    res = prune_data.prune_research_data(root, apply=True)
    assert res["deleted_count"] == 1
    assert not dup.exists()
