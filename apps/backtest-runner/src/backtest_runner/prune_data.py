"""Safe, dry-run-by-default pruner for superseded research artifacts."""

from __future__ import annotations

import json
import os
import re
import shutil
from collections import defaultdict
from pathlib import Path

from .databento_common import ROOT

RESEARCH_ROOT = ROOT / "data/research"

PANEL_DIR_RE = re.compile(r"^([A-Za-z0-9]+)-(development|confirmation)-([0-9a-f]{8,})$")
SECONDS_DUP_RE = re.compile(
    r"^seconds-(?:[0-9a-f]{7,}|[0-9]{4}-?[0-9]{2}-?[0-9]{2}(?:[T_-][0-9A-Za-z_-]+)?)$"
)
PRODUCT_DIR_RE = re.compile(r"^[A-Z0-9]{1,8}$")


def _dir_bytes(path: Path) -> int:
    total = 0
    for dirpath, _, filenames in os.walk(path, followlinks=False):
        base = Path(dirpath)
        for name in filenames:
            entry = base / name
            try:
                st = entry.lstat()
            except OSError:
                continue
            if not entry.is_symlink():
                total += st.st_size
    return total


def _is_safe_child(candidate: Path, root_resolved: Path) -> bool:
    if candidate.is_symlink() or not candidate.is_dir():
        return False
    resolved = candidate.resolve()
    return resolved != root_resolved and resolved.is_relative_to(root_resolved)


def _published_seconds_products(seconds_dir: Path) -> set[str]:
    if seconds_dir.is_symlink() or not seconds_dir.is_dir():
        return set()
    products: set[str] = set()
    for entry in seconds_dir.iterdir():
        if (
            not entry.is_symlink()
            and entry.is_dir()
            and PRODUCT_DIR_RE.fullmatch(entry.name)
            and (entry / "current").is_file()
            and not (entry / "current").is_symlink()
        ):
            products.add(entry.name)
    return products


def _scan_superseded_panels(
    root_resolved: Path,
) -> tuple[list[dict], dict[str, str]]:
    panel_root = root_resolved / "panel"
    if panel_root.is_symlink() or not panel_root.is_dir():
        return [], {}

    groups: dict[tuple[str, str], list[tuple[int, str, Path]]] = defaultdict(list)
    for entry in sorted(panel_root.iterdir(), key=lambda p: p.name):
        if not _is_safe_child(entry, root_resolved):
            continue
        match = PANEL_DIR_RE.fullmatch(entry.name)
        if not match:
            continue
        product, period, _ = match.groups()
        manifest_path = entry / "manifest.json"
        if manifest_path.is_symlink() or not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text())
        except (OSError, ValueError):
            continue
        if (
            not isinstance(manifest, dict)
            or manifest.get("product") != product
            or manifest.get("period") != period
        ):
            continue
        mtime_ns = manifest_path.stat().st_mtime_ns
        groups[(product, period)].append((mtime_ns, entry.name, entry))

    candidates: list[dict] = []
    kept: dict[str, str] = {}
    for (product, period), items in sorted(groups.items()):
        items.sort(key=lambda row: (row[0], row[1]))
        latest_dir = items[-1][2]
        latest_rel = str(latest_dir.relative_to(root_resolved))
        kept[f"{product}-{period}"] = latest_rel
        for _, _, old_dir in items[:-1]:
            rel = str(old_dir.relative_to(root_resolved))
            candidates.append(
                dict(
                    path=str(old_dir),
                    relative_path=rel,
                    category="superseded_panel",
                    reason=f"Superseded by newer {product} {period} panel {latest_rel}",
                    bytes=_dir_bytes(old_dir),
                    kept=latest_rel,
                )
            )
    return candidates, kept


def _scan_superseded_seconds(root_resolved: Path) -> tuple[list[dict], str | None]:
    active_seconds = root_resolved / "seconds"
    published = _published_seconds_products(active_seconds)
    if not published:
        return [], None

    candidates: list[dict] = []
    for entry in sorted(root_resolved.iterdir(), key=lambda p: p.name):
        if not _is_safe_child(entry, root_resolved):
            continue
        if not SECONDS_DUP_RE.fullmatch(entry.name):
            continue
        dup_products: set[str] = set()
        unexpected = False
        for child in entry.iterdir():
            if child.name.startswith("."):
                continue
            if child.is_symlink() or not child.is_dir() or not PRODUCT_DIR_RE.fullmatch(child.name):
                unexpected = True
                break
            dup_products.add(child.name)
        if unexpected or not dup_products or not dup_products.issubset(published):
            continue
        rel = str(entry.relative_to(root_resolved))
        candidates.append(
            dict(
                path=str(entry),
                relative_path=rel,
                category="superseded_seconds",
                reason=(
                    f"Duplicate seconds archive superseded by active seconds/ "
                    f"({len(dup_products)} product(s) present)"
                ),
                bytes=_dir_bytes(entry),
                kept="seconds",
            )
        )
    return candidates, "seconds"


def prune_research_data(root: Path | None = None, *, apply: bool = False) -> dict:
    """Scan a research data directory for safe-to-prune superseded artifacts.

    Defaults to dry-run (`apply=False`). Never touches raw `data/databento`, active
    `seconds/`, latest panels per product and period, `annotations.jsonl`, `looks.jsonl`,
    `confirmation-reads.jsonl`, or `studies/evidence/`.
    """
    target = RESEARCH_ROOT if root is None else Path(root)
    if not target.exists():
        raise ValueError(f"Research root does not exist: {target}")
    if target.is_symlink() or not target.is_dir():
        raise ValueError(f"Research root must be a real directory: {target}")
    root_resolved = target.resolve()
    databento_resolved = (ROOT / "data/databento").resolve()
    if (
        root_resolved == databento_resolved
        or root_resolved.is_relative_to(databento_resolved)
        or "databento" in root_resolved.parts
    ):
        raise ValueError("Refusing to run prune-data on a databento directory")

    panel_candidates, kept_panels = _scan_superseded_panels(root_resolved)
    seconds_candidates, kept_seconds = _scan_superseded_seconds(root_resolved)
    candidates = [*panel_candidates, *seconds_candidates]
    reclaimable_bytes = sum(item["bytes"] for item in candidates)

    deleted: list[str] = []
    reclaimed_bytes = 0
    if apply:
        for item in candidates:
            path = Path(item["path"])
            if not _is_safe_child(path, root_resolved):
                raise RuntimeError(f"Refusing to delete unsafe path: {path}")
            shutil.rmtree(path)
            deleted.append(item["relative_path"])
            reclaimed_bytes += item["bytes"]

    return dict(
        root=str(root_resolved),
        dry_run=not apply,
        candidates=candidates,
        kept=dict(panels=kept_panels, seconds=kept_seconds),
        candidate_count=len(candidates),
        reclaimable_bytes=reclaimable_bytes,
        deleted_count=len(deleted),
        reclaimed_bytes=reclaimed_bytes,
        deleted=deleted,
    )
