"""Safe, dry-run-by-default pruner for superseded research artifacts."""

from __future__ import annotations

import json
import os
import re
import shutil
from collections import defaultdict
from pathlib import Path

from .databento_common import ROOT
from .feature_archive import fingerprint
from .second_archive import FORMAT
from .session_pilot import digest

RESEARCH_ROOT = ROOT / "data/research"

PANEL_DIR_RE = re.compile(r"^([A-Za-z0-9]+)-(development|confirmation)-([0-9a-f]{8,})$")
SECONDS_DUP_RE = re.compile(
    r"^seconds-(?:[0-9a-f]{7,}|[0-9]{4}-?[0-9]{2}-?[0-9]{2}(?:[T_-][0-9A-Za-z_-]+)?)$"
)
PRODUCT_DIR_RE = re.compile(r"^[A-Z0-9]{1,8}$")
REV_RE = re.compile(r"^[a-f0-9]{64}$")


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


def _extract_panel_ids(payload: object, found: set[str]) -> None:
    if not isinstance(payload, dict):
        return
    ident = payload.get("identity")
    if isinstance(ident, dict):
        _extract_panel_ids(ident, found)
    panel_id = payload.get("panel_id")
    if isinstance(panel_id, str) and panel_id:
        found.add(panel_id)
    panel_val = payload.get("panel")
    if isinstance(panel_val, str) and panel_val:
        found.add(panel_val)
    panels = payload.get("panels")
    if isinstance(panels, list):
        for item in panels:
            if isinstance(item, list) and len(item) == 2 and isinstance(item[1], str) and item[1]:
                found.add(item[1])
    elif isinstance(panels, dict):
        for val in panels.values():
            if isinstance(val, str) and val:
                found.add(val)
    revisions = payload.get("revisions")
    if isinstance(revisions, dict):
        for val in revisions.values():
            if isinstance(val, str) and val:
                found.add(val.split(".", 1)[0])
    peers = payload.get("peers")
    if isinstance(peers, dict):
        for val in peers.values():
            if isinstance(val, str) and val:
                found.add(val)
            elif isinstance(val, dict):
                for pid in val.values():
                    if isinstance(pid, str) and pid:
                        found.add(pid)


def _referenced_panel_ids(root_resolved: Path) -> tuple[set[str], list[str]]:
    """Collect every `panel_id` referenced by stored studies or logged looks.

    Fail closed: if any study JSON or `looks.jsonl` entry cannot be read or parsed,
    return a warning so callers preserve all panels rather than risking deletion of
    a referenced panel.
    """
    referenced: set[str] = set()
    warnings: list[str] = []

    studies_root = root_resolved / "studies"
    if studies_root.is_symlink():
        warnings.append("studies/ is a symlink; skipping panel pruning")
    elif studies_root.is_dir():
        for dirpath, dirnames, filenames in os.walk(studies_root, followlinks=False):
            base = Path(dirpath)
            # Never descend into symlinked subdirectories, and flag them so we fail closed.
            for dname in list(dirnames):
                if (base / dname).is_symlink():
                    warnings.append(f"Symlinked directory under studies/: {base / dname}")
                    dirnames.remove(dname)
            for fname in sorted(filenames):
                if not fname.endswith(".json"):
                    continue
                fpath = base / fname
                if fpath.is_symlink():
                    warnings.append(f"Symlinked study metadata: {fpath}")
                    continue
                try:
                    data = json.loads(fpath.read_text())
                except (OSError, ValueError) as exc:
                    warnings.append(f"Unreadable study metadata {fpath}: {exc}")
                    continue
                _extract_panel_ids(data, referenced)

    looks_path = root_resolved / "looks.jsonl"
    if looks_path.is_symlink():
        warnings.append("looks.jsonl is a symlink; skipping panel pruning")
    elif looks_path.exists():
        if not looks_path.is_file():
            warnings.append("looks.jsonl is not a regular file; skipping panel pruning")
        else:
            try:
                lines = looks_path.read_text().splitlines()
            except OSError as exc:
                warnings.append(f"Unreadable looks.jsonl: {exc}")
                lines = []
            for lineno, line in enumerate(lines, start=1):
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except ValueError as exc:
                    warnings.append(f"Malformed looks.jsonl line {lineno}: {exc}")
                    continue
                _extract_panel_ids(record, referenced)

    return referenced, warnings


def _panel_group_key(manifest: dict, product: str, period: str, suffix: str) -> tuple | None:
    if not isinstance(manifest, dict):
        return None
    if manifest.get("product") != product or manifest.get("period") != period:
        return None
    start = manifest.get("start")
    end = manifest.get("end")
    panel_id = manifest.get("panel_id")
    if (
        not isinstance(start, str)
        or not start
        or not isinstance(end, str)
        or not end
        or not isinstance(panel_id, str)
        or not panel_id.startswith(suffix)
    ):
        return None
    horizons = manifest.get("horizons")
    horizons_key = tuple(horizons) if isinstance(horizons, list) else None
    stop = manifest.get("stop")
    target = manifest.get("target")
    return (product, period, start, end, horizons_key, stop, target)


def _scan_superseded_panels(
    root_resolved: Path,
) -> tuple[list[dict], dict[str, str], list[str], list[str]]:
    panel_root = root_resolved / "panel"
    if panel_root.is_symlink() or not panel_root.is_dir():
        return [], {}, [], []

    referenced, warnings = _referenced_panel_ids(root_resolved)
    if warnings:
        return [], {}, [], warnings

    groups: dict[tuple, list[tuple[int, str, Path, str, dict]]] = defaultdict(list)
    by_id: dict[str, dict] = {}
    for entry in sorted(panel_root.iterdir(), key=lambda p: p.name):
        if not _is_safe_child(entry, root_resolved):
            continue
        match = PANEL_DIR_RE.fullmatch(entry.name)
        if not match:
            continue
        product, period, suffix = match.groups()
        manifest_path = entry / "manifest.json"
        if manifest_path.is_symlink() or not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text())
        except (OSError, ValueError):
            continue
        key = _panel_group_key(manifest, product, period, suffix)
        if key is None:
            continue
        panel_id = manifest["panel_id"]
        mtime_ns = manifest_path.stat().st_mtime_ns
        groups[key].append((mtime_ns, entry.name, entry, panel_id, manifest))
        by_id[panel_id] = manifest

    # Identify the latest panel in each exact-scope group, plus any study/look-referenced panel,
    # then expand transitively through kept panels' `peers` references.
    protected_ids: set[str] = set(referenced)
    kept: dict[str, str] = {}
    for key, items in sorted(groups.items(), key=lambda pair: str(pair[0])):
        items.sort(key=lambda row: (row[0], row[1]))
        latest_dir = items[-1][2]
        latest_id = items[-1][3]
        protected_ids.add(latest_id)
        product, period, start, end, *_ = key
        kept_key = f"{product}-{period}:{start}..{end}"
        kept[kept_key] = str(latest_dir.relative_to(root_resolved))

    frontier = list(protected_ids)
    while frontier:
        pid = frontier.pop()
        manifest = by_id.get(pid)
        if not isinstance(manifest, dict):
            continue
        peers = manifest.get("peers")
        if isinstance(peers, dict):
            for peer_id in peers.values():
                if isinstance(peer_id, str) and peer_id and peer_id not in protected_ids:
                    protected_ids.add(peer_id)
                    frontier.append(peer_id)

    candidates: list[dict] = []
    protected_rels: list[str] = []
    for key, items in sorted(groups.items(), key=lambda pair: str(pair[0])):
        items.sort(key=lambda row: (row[0], row[1]))
        latest_dir = items[-1][2]
        latest_rel = str(latest_dir.relative_to(root_resolved))
        product, period, start, end, *_ = key
        for _, _, old_dir, old_id, _ in items[:-1]:
            rel = str(old_dir.relative_to(root_resolved))
            if old_id in protected_ids:
                protected_rels.append(rel)
                continue
            candidates.append(
                dict(
                    path=str(old_dir),
                    relative_path=rel,
                    category="superseded_panel",
                    reason=(
                        f"Unreferenced {product} {period} ({start}..{end}) panel "
                        f"superseded by {latest_rel}"
                    ),
                    bytes=_dir_bytes(old_dir),
                    kept=latest_rel,
                )
            )
    return candidates, kept, sorted(protected_rels), []


def _load_verified_seconds_manifest(path: Path, product: str, rev: str) -> dict | None:
    if path.is_symlink() or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if (
        not isinstance(data, dict)
        or data.get("format") != FORMAT
        or data.get("product") != product
        or fingerprint(data) != rev
    ):
        return None
    days = data.get("days")
    if not isinstance(days, dict):
        return None
    return data


def _seconds_product_verified_in_active(dup_prod: Path, active_prod: Path, product: str) -> bool:
    """Return True only if every revision manifest and referenced partition in `dup_prod`
    exists identically (SHA-256 verified) in `active_prod`, with no unverified files left behind."""
    if active_prod.is_symlink() or not active_prod.is_dir():
        return False

    rev_files: dict[str, Path] = {}
    part_dirs: dict[str, Path] = {}
    current_path: Path | None = None

    for child in dup_prod.iterdir():
        if child.name.startswith("."):
            continue
        if child.is_symlink():
            return False
        if child.is_file():
            if child.name == "current":
                current_path = child
            elif child.suffix == ".json" and REV_RE.fullmatch(child.stem):
                rev_files[child.stem] = child
            else:
                return False
        elif child.is_dir():
            part_dirs[child.name] = child
        else:
            return False

    if not rev_files:
        return False

    if current_path is not None:
        try:
            current_rev = current_path.read_text().strip()
        except OSError:
            return False
        if not REV_RE.fullmatch(current_rev) or current_rev not in rev_files:
            return False

    # Track every partition file that has been SHA-256 verified in active_prod.
    verified_part_files: dict[str, set[str]] = defaultdict(set)
    digest_cache: dict[Path, str] = {}

    def _file_digest(fpath: Path) -> str | None:
        cached = digest_cache.get(fpath)
        if cached is not None:
            return cached
        if fpath.is_symlink() or not fpath.is_file():
            return None
        try:
            val = digest(fpath)
        except OSError:
            return None
        digest_cache[fpath] = val
        return val

    for rev, dup_manifest_path in sorted(rev_files.items()):
        dup_spec = _load_verified_seconds_manifest(dup_manifest_path, product, rev)
        if dup_spec is None:
            return False
        active_spec = _load_verified_seconds_manifest(active_prod / f"{rev}.json", product, rev)
        if active_spec is None:
            return False

        for meta in dup_spec["days"].values():
            if not isinstance(meta, dict):
                return False
            part_id = meta.get("id")
            needs_rows = bool(meta.get("rows_sha")) or bool(meta.get("symbol"))
            needs_state = bool(meta.get("state_sha"))
            if needs_rows:
                rows_sha = meta.get("rows_sha")
                if not isinstance(part_id, str) or not part_id or not isinstance(rows_sha, str):
                    return False
                if _file_digest(active_prod / part_id / "rows.npz") != rows_sha:
                    return False
                verified_part_files[part_id].add("rows.npz")
            if needs_state:
                state_sha = meta.get("state_sha")
                if not isinstance(part_id, str) or not part_id or not isinstance(state_sha, str):
                    return False
                if _file_digest(active_prod / part_id / "state.npz") != state_sha:
                    return False
                verified_part_files[part_id].add("state.npz")

    # Confirm no unreferenced partition directory or extra file exists inside dup_prod,
    # and verify that every partition file (including day.json) matches active_prod.
    for part_id, dup_part in part_dirs.items():
        if part_id not in verified_part_files:
            return False
        verified_names = verified_part_files[part_id]
        for entry in dup_part.iterdir():
            if entry.name.startswith("."):
                continue
            if entry.is_symlink() or not entry.is_file():
                return False
            if entry.name in verified_names:
                dup_sha = _file_digest(entry)
                act_sha = _file_digest(active_prod / part_id / entry.name)
                if dup_sha is None or dup_sha != act_sha:
                    return False
            elif entry.name == "day.json":
                dup_sha = _file_digest(entry)
                act_sha = _file_digest(active_prod / part_id / "day.json")
                if dup_sha is None or dup_sha != act_sha:
                    return False
            else:
                return False

    return True


def _scan_superseded_seconds(root_resolved: Path) -> tuple[list[dict], str | None]:
    active_seconds = root_resolved / "seconds"
    if active_seconds.is_symlink() or not active_seconds.is_dir():
        return [], None

    candidates: list[dict] = []
    for entry in sorted(root_resolved.iterdir(), key=lambda p: p.name):
        if not _is_safe_child(entry, root_resolved):
            continue
        if not SECONDS_DUP_RE.fullmatch(entry.name):
            continue
        dup_products: list[str] = []
        unexpected = False
        for child in sorted(entry.iterdir(), key=lambda p: p.name):
            if child.name.startswith("."):
                continue
            if child.is_symlink() or not child.is_dir() or not PRODUCT_DIR_RE.fullmatch(child.name):
                unexpected = True
                break
            if not _seconds_product_verified_in_active(
                child, active_seconds / child.name, child.name
            ):
                unexpected = True
                break
            dup_products.append(child.name)
        if unexpected or not dup_products:
            continue
        rel = str(entry.relative_to(root_resolved))
        candidates.append(
            dict(
                path=str(entry),
                relative_path=rel,
                category="superseded_seconds",
                reason=(
                    f"Duplicate seconds archive with all revisions and partitions verified in "
                    f"active seconds/ ({len(dup_products)} product(s))"
                ),
                bytes=_dir_bytes(entry),
                kept="seconds",
            )
        )
    return candidates, "seconds"


def prune_research_data(root: Path | None = None, *, apply: bool = False) -> dict:
    """Scan a research data directory for safe-to-prune superseded artifacts.

    Defaults to dry-run (`apply=False`). Never touches raw `data/databento`, active
    `seconds/`, latest panels per exact `(product, period, start, end)` scope, panels
    referenced by `studies/`, `looks.jsonl`, or kept panels' `peers`, `annotations.jsonl`,
    `looks.jsonl`, `confirmation-reads.jsonl`, or `studies/evidence/`.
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

    panel_candidates, kept_panels, protected_panels, warnings = _scan_superseded_panels(
        root_resolved
    )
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
        kept=dict(panels=kept_panels, protected_panels=protected_panels, seconds=kept_seconds),
        warnings=warnings,
        candidate_count=len(candidates),
        reclaimable_bytes=reclaimable_bytes,
        deleted_count=len(deleted),
        reclaimed_bytes=reclaimed_bytes,
        deleted=deleted,
    )
