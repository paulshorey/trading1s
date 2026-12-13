"""Safe, dry-run-by-default pruner for verified duplicate research artifacts."""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import uuid
from collections import defaultdict
from contextlib import ExitStack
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
ALLOWED_SECONDS_DOTFILES = frozenset({".writer"})
REQUIRED_PANEL_BASE_FILES = (
    "end_ns.npy",
    "date.npy",
    "state.npy",
    "volume.npy",
    "segment.npy",
    "tick.npy",
)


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


def _is_safe_file_inside(path: Path, ancestor_resolved: Path) -> bool:
    """Return True if `path` and every directory under `ancestor_resolved` are non-symlinks."""
    if path.is_symlink() or not path.is_file():
        return False
    cur = path.parent
    while True:
        if cur.is_symlink():
            return False
        if cur == ancestor_resolved:
            break
        if cur.parent == cur:
            return False
        cur = cur.parent
    resolved = path.resolve()
    return resolved.is_relative_to(ancestor_resolved)


def _is_allowed_dotfile(path: Path) -> bool:
    return path.name in ALLOWED_SECONDS_DOTFILES and not path.is_symlink() and path.is_file()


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
    return a warning so callers preserve all panels rather than reporting them as
    unreferenced.
    """
    referenced: set[str] = set()
    warnings: list[str] = []

    studies_root = root_resolved / "studies"
    if studies_root.is_symlink():
        warnings.append("studies/ is a symlink; skipping panel scan")
    elif studies_root.is_dir():
        for dirpath, dirnames, filenames in os.walk(studies_root, followlinks=False):
            base = Path(dirpath)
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
        warnings.append("looks.jsonl is a symlink; skipping panel scan")
    elif looks_path.exists():
        if not looks_path.is_file():
            warnings.append("looks.jsonl is not a regular file; skipping panel scan")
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


def _is_complete_panel(folder: Path, manifest: dict) -> bool:
    """Verify a panel directory has its required base, feature, and label arrays on disk."""
    folder_resolved = folder.resolve()
    base_dir = folder / "base"
    if not _is_safe_child(base_dir, folder_resolved):
        return False
    for name in REQUIRED_PANEL_BASE_FILES:
        if not _is_safe_file_inside(base_dir / name, folder_resolved):
            return False

    features = manifest.get("features")
    labels = manifest.get("labels")
    if not isinstance(features, list) or not isinstance(labels, list):
        return False
    for item in features:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            return False
        rel = item.get("path", f"features/{item['name']}.npy")
        if not isinstance(rel, str) or not _is_safe_file_inside(folder / rel, folder_resolved):
            return False
    for item in labels:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            return False
        if not _is_safe_file_inside(folder / "labels" / f"{item['name']}.npy", folder_resolved):
            return False
    return True


def _scan_advisory_panels(
    root_resolved: Path,
) -> tuple[list[dict], dict[str, str], list[str], list[str]]:
    """Report unreferenced superseded panels as advisory-only (never auto-deleted by `--apply`).

    Panel retirement is kept report-only so concurrent study publication or manual pins
    outside `studies/`/`looks.jsonl` can never be broken by automated deletion.
    """
    panel_root = root_resolved / "panel"
    if panel_root.is_symlink() or not panel_root.is_dir():
        return [], {}, [], []

    referenced, warnings = _referenced_panel_ids(root_resolved)
    if warnings:
        return [], {}, [], warnings

    groups: dict[tuple, list[tuple[int, str, Path, str, dict, bool]]] = defaultdict(list)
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
        complete = _is_complete_panel(entry, manifest)
        groups[key].append((mtime_ns, entry.name, entry, panel_id, manifest, complete))
        by_id[panel_id] = manifest

    # Only a complete panel may stand as the usable replacement for its exact scope.
    protected_ids: set[str] = set(referenced)
    kept: dict[str, str] = {}
    replacement_by_group: dict[tuple, tuple[Path, str]] = {}
    for key, items in sorted(groups.items(), key=lambda pair: str(pair[0])):
        complete_items = [row for row in items if row[5]]
        if not complete_items:
            for row in items:
                protected_ids.add(row[3])
            continue
        complete_items.sort(key=lambda row: (row[0], row[1]))
        latest_dir = complete_items[-1][2]
        latest_id = complete_items[-1][3]
        protected_ids.add(latest_id)
        replacement_by_group[key] = (latest_dir, latest_id)
        product, period, start, end, *_ = key
        kept[f"{product}-{period}:{start}..{end}"] = str(latest_dir.relative_to(root_resolved))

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

    advisory: list[dict] = []
    protected_rels: list[str] = []
    for key, items in sorted(groups.items(), key=lambda pair: str(pair[0])):
        rep = replacement_by_group.get(key)
        if rep is None:
            continue
        latest_dir, latest_id = rep
        latest_rel = str(latest_dir.relative_to(root_resolved))
        product, period, start, end, *_ = key
        items.sort(key=lambda row: (row[0], row[1]))
        for _, _, old_dir, old_id, _, is_complete in items:
            if old_id == latest_id:
                continue
            rel = str(old_dir.relative_to(root_resolved))
            if old_id in protected_ids:
                protected_rels.append(rel)
                continue
            desc = (
                f"Same-scope older {product} {period} ({start}..{end}) panel beside "
                f"newer {latest_rel} (report-only; verify before removing manually)"
                if is_complete
                else f"Incomplete {product} {period} ({start}..{end}) panel directory beside "
                f"{latest_rel} (report-only; verify before removing manually)"
            )
            advisory.append(
                dict(
                    path=str(old_dir),
                    relative_path=rel,
                    category="advisory_superseded_panel",
                    report_only=True,
                    reason=desc,
                    bytes=_dir_bytes(old_dir),
                    kept=latest_rel,
                )
            )
    return advisory, kept, sorted(protected_rels), []


def _load_verified_seconds_manifest(
    path: Path, product: str, rev: str, ancestor_resolved: Path
) -> dict | None:
    if not _is_safe_file_inside(path, ancestor_resolved):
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


def _active_seconds_unsafe_reason(active_resolved: Path) -> str | None:
    """Return a reason string if `active_seconds` contains any symlink or unreadable dir.

    A symlink anywhere inside `active_seconds` can traverse through a backup directory
    (e.g. `../../seconds-951a835/../preserved/...`), so fail closed and skip seconds
    deletion whenever any symlink or unreadable directory exists in `active_seconds`.
    """
    error_reason: str | None = None

    def _on_error(exc: OSError) -> None:
        nonlocal error_reason
        if error_reason is None:
            error_reason = f"Unreadable path under active seconds/: {exc}"

    for dirpath, dirnames, filenames in os.walk(
        active_resolved, followlinks=False, onerror=_on_error
    ):
        if error_reason is not None:
            return error_reason
        base = Path(dirpath)
        for name in list(dirnames) + list(filenames):
            entry = base / name
            if entry.is_symlink():
                return f"Symlink inside active seconds/ ({entry}); skipping seconds pruning"
    return error_reason


def _seconds_product_verified_in_active(
    dup_prod: Path,
    dup_root_resolved: Path,
    active_prod: Path,
    active_root_resolved: Path,
    product: str,
) -> bool:
    """Return True only if every revision manifest and referenced partition in `dup_prod`
    exists identically (SHA-256 verified) as real non-symlink files inside `active_prod`,
    resolving strictly inside `active_root_resolved` (never into `dup_root_resolved`),
    with no unverified or unexpected files left behind."""
    if not _is_safe_child(active_prod, active_root_resolved):
        return False
    active_prod_resolved = active_prod.resolve()
    if active_prod_resolved.is_relative_to(dup_root_resolved):
        return False
    active_current = active_prod / "current"
    if active_current.is_symlink():
        return False

    rev_files: dict[str, Path] = {}
    part_dirs: dict[str, Path] = {}
    current_path: Path | None = None

    for child in dup_prod.iterdir():
        if child.name.startswith("."):
            if _is_allowed_dotfile(child):
                continue
            return False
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

    verified_part_files: dict[str, set[str]] = defaultdict(set)
    digest_cache: dict[Path, str] = {}

    def _safe_digest(
        fpath: Path, expected_ancestor: Path, forbid_ancestor: Path | None
    ) -> str | None:
        cached = digest_cache.get(fpath)
        if cached is not None:
            return cached
        if not _is_safe_file_inside(fpath, expected_ancestor):
            return None
        resolved = fpath.resolve()
        if forbid_ancestor is not None and resolved.is_relative_to(forbid_ancestor):
            return None
        try:
            val = digest(fpath)
        except OSError:
            return None
        digest_cache[fpath] = val
        return val

    for rev, dup_manifest_path in sorted(rev_files.items()):
        dup_spec = _load_verified_seconds_manifest(
            dup_manifest_path, product, rev, dup_root_resolved
        )
        if dup_spec is None:
            return False
        active_manifest = active_prod / f"{rev}.json"
        if active_manifest.resolve().is_relative_to(dup_root_resolved):
            return False
        active_spec = _load_verified_seconds_manifest(
            active_manifest, product, rev, active_prod_resolved
        )
        if active_spec is None:
            return False

        for meta in dup_spec["days"].values():
            if not isinstance(meta, dict):
                return False
            part_id = meta.get("id")
            rows_format = meta.get("rows_format", "npz")
            if rows_format == "npz":
                rows_name = "rows.npz"
            elif rows_format == "parquet":
                rows_name = "rows.parquet"
            else:
                return False
            needs_rows = bool(meta.get("rows_sha")) or bool(meta.get("symbol"))
            state_sha = meta.get("state_sha")
            if state_sha is not None and (not isinstance(state_sha, str) or not state_sha):
                return False
            needs_state = state_sha is not None
            has_null_state = "state_sha" in meta and state_sha is None
            needs_pivots = "pivots_sha" in meta
            if needs_rows or needs_state or needs_pivots or has_null_state:
                if not isinstance(part_id, str) or not part_id:
                    return False
                active_part = active_prod / part_id
                if not _is_safe_child(active_part, active_prod_resolved):
                    return False
                if active_part.resolve().is_relative_to(dup_root_resolved):
                    return False
            if needs_rows:
                rows_sha = meta.get("rows_sha")
                if not isinstance(rows_sha, str) or not rows_sha:
                    return False
                if (
                    _safe_digest(
                        active_prod / part_id / rows_name,
                        active_prod_resolved,
                        dup_root_resolved,
                    )
                    != rows_sha
                ):
                    return False
                verified_part_files[part_id].add(rows_name)
            if needs_state:
                if (
                    _safe_digest(
                        active_prod / part_id / "state.npz",
                        active_prod_resolved,
                        dup_root_resolved,
                    )
                    != state_sha
                ):
                    return False
                verified_part_files[part_id].add("state.npz")
            elif has_null_state:
                active_state = active_prod / part_id / "state.npz"
                if active_state.exists() or active_state.is_symlink():
                    return False
            if needs_pivots:
                pivots_sha = meta.get("pivots_sha")
                if not isinstance(pivots_sha, str) or not pivots_sha:
                    return False
                if (
                    _safe_digest(
                        active_prod / part_id / "pivots.npz",
                        active_prod_resolved,
                        dup_root_resolved,
                    )
                    != pivots_sha
                ):
                    return False
                verified_part_files[part_id].add("pivots.npz")

    # Confirm no unreferenced partition directory, hidden file, or extra file exists inside
    # dup_prod, and verify every partition file (including day.json) matches active_prod.
    for part_id, dup_part in part_dirs.items():
        if part_id not in verified_part_files:
            return False
        active_part = active_prod / part_id
        if not _is_safe_child(active_part, active_prod_resolved):
            return False
        verified_names = verified_part_files[part_id]
        for entry in dup_part.iterdir():
            if entry.name.startswith("."):
                if _is_allowed_dotfile(entry):
                    continue
                return False
            if entry.is_symlink() or not entry.is_file():
                return False
            if entry.name in verified_names or entry.name == "day.json":
                dup_sha = _safe_digest(entry, dup_root_resolved, None)
                act_sha = _safe_digest(
                    active_part / entry.name, active_prod_resolved, dup_root_resolved
                )
                if dup_sha is None or dup_sha != act_sha:
                    return False
            else:
                return False

    return True


def _verify_seconds_candidate_dir(
    entry: Path,
    active_seconds: Path,
    active_resolved: Path,
) -> list[str] | None:
    """Return sorted product names if `entry` is a verified duplicate of `active_seconds`."""
    entry_resolved = entry.resolve()
    dup_products: list[str] = []
    for child in sorted(entry.iterdir(), key=lambda p: p.name):
        if child.name.startswith("."):
            if _is_allowed_dotfile(child):
                continue
            return None
        if child.is_symlink() or not child.is_dir() or not PRODUCT_DIR_RE.fullmatch(child.name):
            return None
        if not _seconds_product_verified_in_active(
            child, entry_resolved, active_seconds / child.name, active_resolved, child.name
        ):
            return None
        dup_products.append(child.name)
    return dup_products or None


def _scan_superseded_seconds(root_resolved: Path) -> tuple[list[dict], str | None, list[str]]:
    active_seconds = root_resolved / "seconds"
    if not _is_safe_child(active_seconds, root_resolved):
        return [], None, []
    active_resolved = active_seconds.resolve()
    unsafe_reason = _active_seconds_unsafe_reason(active_resolved)
    if unsafe_reason is not None:
        return [], "seconds", [unsafe_reason]

    candidates: list[dict] = []
    for entry in sorted(root_resolved.iterdir(), key=lambda p: p.name):
        if not _is_safe_child(entry, root_resolved):
            continue
        if not SECONDS_DUP_RE.fullmatch(entry.name):
            continue
        dup_products = _verify_seconds_candidate_dir(entry, active_seconds, active_resolved)
        if not dup_products:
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
    return candidates, "seconds", []


def _delete_verified_seconds_candidate(
    path: Path, root_resolved: Path, active_seconds: Path
) -> tuple[bool, str | None]:
    """Acquire non-blocking `.writer` locks, quarantine, re-verify, and delete a candidate.

    Requires publisher quiescence (no concurrent `research seconds` jobs targeting `root`).
    Acquiring locks before renaming skips any active writer without moving its directory.
    Pre-deletion verification failures restore `path`; if removal itself fails mid-way,
    the partial tree stays quarantined at `staged` and its path is reported explicitly.
    """
    if not _is_safe_child(path, root_resolved):
        raise RuntimeError(f"Refusing to delete unsafe path: {path}")
    staged = root_resolved / f".prune-staging-{path.name}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    renamed = False
    removing = False

    def _restore() -> str | None:
        nonlocal renamed
        if not renamed or not staged.exists():
            return None
        if path.exists():
            return (
                f"Could not restore {path.name} because the path was recreated; "
                f"original archive remains intact at {staged}"
            )
        os.rename(staged, path)
        renamed = False
        return None

    with ExitStack() as stack:
        locked_inodes: set[tuple[int, int]] = set()

        def _lock_writer_files(base_dir: Path) -> str | None:
            lock_paths: list[Path] = []
            top_lock = base_dir / ".writer"
            if top_lock.is_file() and not top_lock.is_symlink():
                lock_paths.append(top_lock)
            for child in sorted(base_dir.iterdir(), key=lambda p: p.name):
                if child.is_dir() and not child.is_symlink():
                    prod_lock = child / ".writer"
                    if prod_lock.is_file() and not prod_lock.is_symlink():
                        lock_paths.append(prod_lock)
            for lock_path in lock_paths:
                try:
                    st = lock_path.stat()
                except OSError:
                    continue
                inode = (st.st_dev, st.st_ino)
                if inode in locked_inodes:
                    continue
                fh = stack.enter_context(lock_path.open("a+"))
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return f"Skipped {path.name}: active writer holds {lock_path.name}"
                locked_inodes.add(inode)
            return None

        # 1. Lock existing `.writer` files BEFORE moving the directory.
        busy_msg = _lock_writer_files(path)
        if busy_msg:
            return False, busy_msg

        # 2. Quarantine atomically while holding the pre-existing locks.
        try:
            os.rename(path, staged)
            renamed = True
        except OSError as exc:
            return False, f"Skipped {path.name}: could not stage for deletion ({exc})"

        try:
            # 3. Lock any product `.writer` created between step 1 and step 2.
            busy_after = _lock_writer_files(staged)
            if busy_after:
                restore_err = _restore()
                return False, f"{busy_after}; {restore_err}" if restore_err else busy_after

            if not _is_safe_child(active_seconds, root_resolved):
                restore_err = _restore()
                msg = f"Skipped {path.name}: active seconds/ store unavailable"
                return False, f"{msg}; {restore_err}" if restore_err else msg

            active_resolved = active_seconds.resolve()
            unsafe_reason = _active_seconds_unsafe_reason(active_resolved)
            if unsafe_reason is not None:
                restore_err = _restore()
                return False, f"{unsafe_reason}; {restore_err}" if restore_err else unsafe_reason

            verified = _verify_seconds_candidate_dir(staged, active_seconds, active_resolved)
            if not verified:
                restore_err = _restore()
                msg = f"Skipped {path.name}: contents changed before deletion"
                return False, f"{msg}; {restore_err}" if restore_err else msg

            removing = True
            shutil.rmtree(staged)
            renamed = False
            return True, None
        except OSError as exc:
            if removing:
                return (
                    False,
                    f"Partial deletion of {path.name} failed ({exc}); "
                    f"damaged tree left quarantined at {staged}",
                )
            _restore()
            raise
        except Exception:
            if not removing:
                _restore()
            raise


def prune_research_data(root: Path | None = None, *, apply: bool = False) -> dict:
    """Scan a research data directory for safe-to-prune verified duplicate artifacts.

    Defaults to dry-run (`apply=False`). `--apply` deletes ONLY content-verified duplicate
    `seconds-*` archives whose every revision manifest and checksummed partition exists as
    real non-symlink files inside active `seconds/`. Unreferenced superseded panels are
    reported under `advisory_panels` (report-only) and never deleted automatically.
    Never touches raw `data/databento`, active `seconds/`, `second-sources/`,
    `annotations.jsonl`, `looks.jsonl`, `confirmation-reads.jsonl`, or `studies/`.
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

    advisory_panels, kept_panels, protected_panels, warnings = _scan_advisory_panels(root_resolved)
    candidates, kept_seconds, sec_warnings = _scan_superseded_seconds(root_resolved)
    reclaimable_bytes = sum(item["bytes"] for item in candidates)

    deleted: list[str] = []
    reclaimed_bytes = 0
    apply_warnings: list[str] = [*warnings, *sec_warnings]
    if apply:
        active_seconds = root_resolved / "seconds"
        for item in candidates:
            path = Path(item["path"])
            ok, warn = _delete_verified_seconds_candidate(path, root_resolved, active_seconds)
            if ok:
                deleted.append(item["relative_path"])
                reclaimed_bytes += item["bytes"]
            elif warn:
                apply_warnings.append(warn)

    return dict(
        root=str(root_resolved),
        dry_run=not apply,
        candidates=candidates,
        advisory_panels=advisory_panels,
        kept=dict(panels=kept_panels, protected_panels=protected_panels, seconds=kept_seconds),
        warnings=apply_warnings,
        candidate_count=len(candidates),
        advisory_panel_count=len(advisory_panels),
        reclaimable_bytes=reclaimable_bytes,
        deleted_count=len(deleted),
        reclaimed_bytes=reclaimed_bytes,
        deleted=deleted,
    )
