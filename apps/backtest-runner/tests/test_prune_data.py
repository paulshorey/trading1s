"""Unit tests for the safe, dry-run-by-default research data pruner."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from backtest_runner import bar_cli, prune_data


def _make_panel(
    panel_root: Path,
    product: str,
    period: str,
    suffix: str,
    *,
    mtime_ns: int,
    payload: bytes = b"x" * 128,
) -> Path:
    folder = panel_root / f"{product}-{period}-{suffix}"
    (folder / "features").mkdir(parents=True)
    (folder / "features" / "rsi_15.npy").write_bytes(payload)
    manifest = folder / "manifest.json"
    manifest.write_text(json.dumps(dict(product=product, period=period, panel_id=suffix)))
    os.utime(manifest, ns=(mtime_ns, mtime_ns))
    return folder


def _make_seconds_product(store: Path, product: str, payload: bytes = b"y" * 64) -> Path:
    prod_dir = store / product
    prod_dir.mkdir(parents=True, exist_ok=True)
    (prod_dir / "current").write_text("a" * 64)
    (prod_dir / "rows.bin").write_bytes(payload)
    return prod_dir


def test_prune_data_dry_run_and_apply_preserves_latest_and_protected_files(tmp_path):
    root = tmp_path / "research"
    panel_root = root / "panel"

    # Two GC development panels + one GC confirmation panel + single ES development panel.
    gc_old = _make_panel(panel_root, "GC", "development", "1111aaaa1111", mtime_ns=1_000_000_000)
    gc_mid = _make_panel(panel_root, "GC", "development", "2222bbbb2222", mtime_ns=2_000_000_000)
    gc_new = _make_panel(panel_root, "GC", "development", "3333cccc3333", mtime_ns=3_000_000_000)
    gc_conf = _make_panel(panel_root, "GC", "confirmation", "4444dddd4444", mtime_ns=1_500_000_000)
    es_only = _make_panel(panel_root, "ES", "development", "5555eeee5555", mtime_ns=1_000_000_000)

    # Active canonical seconds store + superseded hash & timestamp duplicates.
    active_seconds = root / "seconds"
    _make_seconds_product(active_seconds, "GC")
    _make_seconds_product(active_seconds, "ES")
    dup_hash = root / "seconds-951a835"
    _make_seconds_product(dup_hash, "GC", payload=b"z" * 200)
    dup_date = root / "seconds-2026-12-08"
    _make_seconds_product(dup_date, "GC", payload=b"w" * 100)
    _make_seconds_product(dup_date, "ES", payload=b"w" * 100)

    # A seconds-* duplicate containing an unpublished product (NQ) must NOT be pruned.
    dup_unique = root / "seconds-deadbeef"
    _make_seconds_product(dup_unique, "GC")
    _make_seconds_product(dup_unique, "NQ")

    # Protected siblings & files that must NEVER be touched.
    sources = root / "second-sources" / "GC"
    sources.mkdir(parents=True)
    (sources / "manifest.json").write_text("{}")
    annotations = root / "annotations.jsonl"
    annotations.write_text('{"id":"abcdef012345"}\n')
    looks = root / "looks.jsonl"
    looks.write_text('{"read":"r1"}\n')
    evidence = root / "studies" / "evidence" / "run-1"
    evidence.mkdir(parents=True)
    (evidence / "summary.json").write_text("{}")

    # Dry run reports candidates and reclaimable bytes without deleting anything.
    dry = prune_data.prune_research_data(root)
    assert dry["dry_run"] is True
    assert dry["deleted_count"] == 0
    assert dry["reclaimed_bytes"] == 0
    rels = {c["relative_path"] for c in dry["candidates"]}
    assert rels == {
        "panel/GC-development-1111aaaa1111",
        "panel/GC-development-2222bbbb2222",
        "seconds-951a835",
        "seconds-2026-12-08",
    }
    assert dry["kept"]["panels"] == {
        "ES-development": "panel/ES-development-5555eeee5555",
        "GC-confirmation": "panel/GC-confirmation-4444dddd4444",
        "GC-development": "panel/GC-development-3333cccc3333",
    }
    assert dry["kept"]["seconds"] == "seconds"
    assert dry["reclaimable_bytes"] == sum(c["bytes"] for c in dry["candidates"])
    assert dry["reclaimable_bytes"] > 0
    assert gc_old.exists() and gc_mid.exists() and dup_hash.exists() and dup_date.exists()

    # Apply deletes ONLY the verified superseded candidates.
    applied = prune_data.prune_research_data(root, apply=True)
    assert applied["dry_run"] is False
    assert applied["deleted_count"] == 4
    assert applied["reclaimed_bytes"] == dry["reclaimable_bytes"]
    assert set(applied["deleted"]) == rels

    assert not gc_old.exists()
    assert not gc_mid.exists()
    assert not dup_hash.exists()
    assert not dup_date.exists()

    # Everything kept and protected remains intact.
    assert gc_new.exists()
    assert gc_conf.exists()
    assert es_only.exists()
    assert active_seconds.exists()
    assert dup_unique.exists()
    assert sources.exists()
    assert annotations.is_file()
    assert looks.is_file()
    assert (evidence / "summary.json").is_file()

    # Re-running is idempotent with zero remaining candidates.
    second_pass = prune_data.prune_research_data(root)
    assert second_pass["candidate_count"] == 0
    assert second_pass["reclaimable_bytes"] == 0


def test_prune_data_skips_seconds_duplicates_when_active_seconds_missing(tmp_path):
    root = tmp_path / "research"
    dup = root / "seconds-951a835"
    _make_seconds_product(dup, "GC")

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
    outside = tmp_path / "outside-panel"
    outside.mkdir()
    (outside / "manifest.json").write_text(
        json.dumps(dict(product="GC", period="development", panel_id="aaaa1111aaaa"))
    )
    _make_panel(panel_root, "GC", "development", "bbbb2222bbbb", mtime_ns=9_000_000_000)
    link_panel = panel_root / "GC-development-aaaa1111aaaa"
    link_panel.symlink_to(outside)

    active_seconds = root / "seconds"
    _make_seconds_product(active_seconds, "GC")
    outside_sec = tmp_path / "outside-seconds"
    _make_seconds_product(outside_sec, "GC")
    link_sec = root / "seconds-951a835"
    link_sec.symlink_to(outside_sec)

    report = prune_data.prune_research_data(root, apply=True)
    assert report["candidate_count"] == 0
    assert report["deleted_count"] == 0
    assert outside.exists() and outside_sec.exists()


def test_prune_data_cli_dry_run_and_apply(tmp_path, monkeypatch, capsys):
    root = tmp_path / "research"
    panel_root = root / "panel"
    old_p = _make_panel(panel_root, "GC", "development", "1111aaaa1111", mtime_ns=1_000_000_000)
    new_p = _make_panel(panel_root, "GC", "development", "2222bbbb2222", mtime_ns=2_000_000_000)

    monkeypatch.setattr(sys, "argv", ["research", "prune-data", "--root", str(root)])
    bar_cli.main()
    dry = json.loads(capsys.readouterr().out)
    assert dry["dry_run"] is True
    assert dry["candidate_count"] == 1
    assert old_p.exists() and new_p.exists()

    monkeypatch.setattr(sys, "argv", ["research", "prune-data", "--root", str(root), "--apply"])
    bar_cli.main()
    applied = json.loads(capsys.readouterr().out)
    assert applied["dry_run"] is False
    assert applied["deleted_count"] == 1
    assert not old_p.exists() and new_p.exists()
