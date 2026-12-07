"""Versioned, atomic per-decision study traces and panel-explorer endpoints.

Each `bracket` or `volatility` study run publishes a versioned trace beside its
`summary.json`, tied to the run's `study_id` and exact `summary_sha256`. Writers
serialize per study folder through `.publish.lock`, archive the exact summary bytes
under `<out>/evidence/<sha256>.json`, stage an immutable `trace-v1-*` generation, and
commit atomically by replacing `trace.json` before writing the compatibility
`summary.json`. Published generations are retained so concurrent readers stay valid.

For traced folders, `trace.json` is the single authoritative commit pointer: chart
readers, `studies.stored`, and `robustness.check` all resolve committed summary bytes
through it (falling back to `<out>/evidence/<sha256>.json` if a writer stopped before
updating `summary.json`). Every published summary is archived by SHA-256 digest under
`<out>/evidence/`, and `archive_existing_summaries` provides an idempotent copy-only
pass for already-published legacy summaries so prior verdicts (such as the 64 runs
behind the NQ robustness check) remain verifiable without refitting.
"""

import fcntl
import hashlib
import io
import json
import math
import os
import shutil
import threading
import uuid
from collections import OrderedDict
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from . import panel as research
from . import periods

TRACE_VERSION = 1
TRACE_MANIFEST = "trace.json"
GENERATION_META = "generation.json"
EVIDENCE_DIR = "evidence"
DEFAULT_DECISION_LIMIT = 1500
DECISION_LIMIT = 2000
SERIES_CAP = 2000
BRACKET_INT_ARRAYS = ("row", "entry_row", "exit_row", "side", "hit")
BRACKET_BOOL_INT_ARRAYS = ("take", "ledger", "exit_at_open")
BRACKET_FLOAT_ARRAYS = (
    "forecast",
    "chance",
    "cost",
    "gross",
    "net",
    "usd",
    "entry_price",
    "stop_price",
    "target_price",
    "exit_price",
)
BRACKET_REQUIRED_ARRAYS = (
    "row",
    "entry_row",
    "exit_row",
    "side",
    "take",
    "ledger",
    "hit",
    "forecast",
    "chance",
    "cost",
    "gross",
    "net",
    "usd",
    "entry_price",
    "stop_price",
    "target_price",
    "exit_price",
)
VOLATILITY_INT_ARRAYS = ("row",)
VOLATILITY_FLOAT_ARRAYS = ("forecast", "clock", "actual")
VOLATILITY_REQUIRED_ARRAYS = ("row", "forecast", "clock", "actual")
_TRACE_CACHE_MAX = 16
_CATALOG_CACHE_MAX = 256
_TRACE_CACHE: OrderedDict[tuple, dict] = OrderedDict()
_CATALOG_CACHE: OrderedDict[tuple, int] = OrderedDict()
_TRACE_CACHE_LOCK = threading.Lock()


def _finite(value):
    """Sanitize a scalar or nested container for strict JSON (NaN/inf -> None)."""
    if isinstance(value, dict):
        return {k: _finite(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite(v) for v in value]
    if isinstance(value, (np.floating, float)):
        v = float(value)
        return v if math.isfinite(v) else None
    if isinstance(value, (np.integer, int)) and not isinstance(value, bool):
        return int(value)
    if isinstance(value, (np.bool_, bool)):
        return bool(value)
    return value


def _finite_list(values, decimals=None):
    """Convert a 1-D numpy float array into a strict JSON list with None for non-finite."""
    arr = np.asarray(values, dtype=np.float64)
    if decimals is not None:
        return [round(float(v), decimals) if math.isfinite(v) else None for v in arr]
    return [float(v) if math.isfinite(v) else None for v in arr]


def _fsync_dir(path: Path) -> None:
    """Flush directory entry updates (such as atomic renames) to durable storage."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_ancestors(path: Path) -> None:
    """Flush `path` and every ancestor directory on the same filesystem mount so any
    newly created directory chain is durable on both first publication and retry."""
    start = Path(path).resolve()
    start_dev = start.stat().st_dev
    cur = start
    while True:
        _fsync_dir(cur)
        if cur.parent == cur or cur.parent.stat().st_dev != start_dev:
            break
        cur = cur.parent


def _ensure_dir_durable(path: Path) -> None:
    """Create `path` if absent and flush it along with its same-mount ancestor directories."""
    path = Path(path)
    if not path.exists():
        path.mkdir(parents=True, exist_ok=True)
    _fsync_ancestors(path)


def _write_atomic(path: Path, payload: bytes) -> None:
    """Write `payload` to `path` via a sibling temporary file, fsync, and atomic replace."""
    _ensure_dir_durable(path.parent)
    staging = path.parent / f".partial-{uuid.uuid4().hex[:12]}.tmp"
    try:
        with open(staging, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staging, path)
        _fsync_dir(path.parent)
    except BaseException:
        staging.unlink(missing_ok=True)
        raise


@contextmanager
def publish_lock(folder: Path):
    """Serialize summary and trace publications targeting the same study folder."""
    folder = Path(folder)
    _ensure_dir_durable(folder)
    with open(folder / ".publish.lock", "a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def archive_bytes(out: Path, payload: bytes) -> str:
    """Store exact summary bytes under `<out>/evidence/<sha256>.json` if absent.

    Returns the lowercase hex SHA-256 digest of `payload`. `evidence/` and its same-mount
    ancestors are synced on both creation and idempotent retry paths so a prior sync
    failure at any newly created ancestor of `--out` cannot leave the archive undurable.
    """
    out = Path(out)
    digest = hashlib.sha256(payload).hexdigest()
    target = out / EVIDENCE_DIR / f"{digest}.json"
    if not (target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == digest):
        _write_atomic(target, payload)
    else:
        _fsync_ancestors(target.parent)
    return digest


def stage_trace(folder: Path, study_id: str, summary_sha256: str, trace: dict):
    """Stage an immutable trace generation and its manifest file without touching any
    live `trace.json` or `summary.json`. Returns `(final_dir, staged_manifest, manifest)`."""
    folder = Path(folder)
    gen = uuid.uuid4().hex[:12]
    final_name = f"trace-v{TRACE_VERSION}-{summary_sha256[:12]}-{gen}"
    staging_dir = folder / f".{final_name}"
    final_dir = folder / final_name
    staged_manifest = folder / f".partial-trace-{gen}.json"
    staging_dir.mkdir(parents=True, exist_ok=False)
    renamed = False
    try:
        product_meta = {}
        bound_digest = np.array(summary_sha256, dtype="U64")
        for product, arrays in sorted(trace["products"].items()):
            out_file = staging_dir / f"{product}.npz"
            bound_product = np.array(product, dtype="U32")
            np.savez_compressed(
                out_file, **arrays, _summary_sha256=bound_digest, _product=bound_product
            )
            with open(out_file, "r+b") as npz_handle:
                os.fsync(npz_handle.fileno())
                digest = hashlib.sha256(npz_handle.read()).hexdigest()
            rows = len(arrays["row"]) if "row" in arrays else 0
            product_meta[product] = dict(file=out_file.name, rows=rows, sha256=digest)
        options = _finite(trace.get("options", {}))
        gen_meta = dict(
            trace_version=TRACE_VERSION,
            study=trace["study"],
            study_id=study_id,
            summary_sha256=summary_sha256,
            options=options,
            products=product_meta,
        )
        gen_meta_bytes = json.dumps(gen_meta, indent=1, allow_nan=False).encode("utf-8")
        with open(staging_dir / GENERATION_META, "wb") as handle:
            handle.write(gen_meta_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        _fsync_dir(staging_dir)
        os.replace(staging_dir, final_dir)
        renamed = True
        _fsync_dir(folder)
        manifest = dict(
            trace_version=TRACE_VERSION,
            study=trace["study"],
            study_id=study_id,
            summary_sha256=summary_sha256,
            generation=final_name,
            created_at=datetime.now(UTC).isoformat(timespec="seconds"),
            options=options,
            products=product_meta,
        )
        payload = json.dumps(manifest, indent=1, allow_nan=False).encode("utf-8")
        with open(staged_manifest, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        staged_manifest.unlink(missing_ok=True)
        shutil.rmtree(final_dir if renamed else staging_dir, ignore_errors=True)
        raise
    return final_dir, staged_manifest, manifest


def _commit_trace_unlocked(folder: Path, study_id: str, summary_sha256: str, trace: dict) -> dict:
    """Stage an immutable generation and atomically advance `trace.json` under the caller's
    publish lock. Cleans up `final_dir` ONLY if replacing `trace.json` fails; once the
    pointer rename succeeds, `final_dir` is retained even if the following `_fsync_dir`
    raises so the published pointer never dangles."""
    final_dir, staged_manifest, manifest = stage_trace(folder, study_id, summary_sha256, trace)
    try:
        os.replace(staged_manifest, folder / TRACE_MANIFEST)
    except BaseException:
        staged_manifest.unlink(missing_ok=True)
        shutil.rmtree(final_dir, ignore_errors=True)
        raise
    _fsync_dir(folder)
    return manifest


def write_trace(folder: Path, study_id: str, summary_sha256: str, trace: dict) -> dict:
    """Publish a versioned trace atomically beside `folder / 'summary.json'` under the
    folder's publish lock. Published generations are retained so concurrent readers stay
    valid; only hidden abandoned staging directories are cleared."""
    folder = Path(folder)
    with publish_lock(folder):
        manifest = _commit_trace_unlocked(folder, study_id, summary_sha256, trace)
        for stale in folder.glob(".trace-v*"):
            if stale.is_dir():
                with suppress(OSError):
                    shutil.rmtree(stale)
        return manifest


def _safe_folder(studies_root: Path, run_id: str) -> Path:
    """Resolve `run_id` as a direct child folder under `studies_root`, refusing traversal."""
    if (
        not run_id
        or "/" in run_id
        or "\\" in run_id
        or run_id in (".", "..", EVIDENCE_DIR)
        or run_id.startswith(".")
    ):
        raise ValueError(f"Invalid study run id: {run_id!r}")
    root = Path(studies_root).resolve()
    folder = (root / run_id).resolve()
    if folder.parent != root or not folder.is_dir():
        raise FileNotFoundError(f"Study run {run_id!r} not found")
    return folder


def _strict_int(value, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"Expected integer for {label!r}, got {value!r}")
    return value


def _folds_in_development(summary: dict) -> bool:
    """Refuse any summary whose folds fall outside the development period."""
    folds = summary.get("folds", [])
    if not isinstance(folds, list):
        return False
    min_year = periods.DEVELOPMENT[0].year
    max_year = periods.DEVELOPMENT[1].year
    for fold in folds:
        if not isinstance(fold, dict):
            return False
        year = fold.get("test_year", 0)
        if not isinstance(year, int) or isinstance(year, bool):
            return False
        if not (min_year <= year <= max_year):
            return False
    return True


def _test_years(summary: dict) -> tuple[int, ...]:
    folds = summary.get("folds", [])
    if not isinstance(folds, list):
        return ()
    years = []
    for fold in folds:
        if isinstance(fold, dict) and "test_year" in fold:
            years.append(_strict_int(fold["test_year"], "test_year"))
    return tuple(sorted(set(years)))


def _summary_for_digest(folder: Path, digest: str):
    """Resolve the exact summary bytes matching `digest`, checking the compatibility
    `summary.json` first and then the immutable `<out>/evidence/<digest>.json` archive."""
    if not digest or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        return None
    live = folder / "summary.json"
    if live.is_file():
        with suppress(OSError):
            raw = live.read_bytes()
            if hashlib.sha256(raw).hexdigest() == digest:
                return raw
    archived = folder.parent / EVIDENCE_DIR / f"{digest}.json"
    if archived.is_file():
        with suppress(OSError):
            raw = archived.read_bytes()
            if hashlib.sha256(raw).hexdigest() == digest:
                return raw
    return None


IDENTITY_KEYS = ("study", "panels", "peers", "options", "terms", "estimator", "code")


def _summary_study_id(summary: dict):
    if not all(k in summary for k in IDENTITY_KEYS):
        return None
    identity = {k: summary[k] for k in IDENTITY_KEYS}
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def _load_manifest_raw(folder: Path):
    """Load and verify a folder's `trace.json` single atomic pointer and return
    `(raw_summary, summary, manifest, summary_sha256)`, or None."""
    trace_path = folder / TRACE_MANIFEST
    if not trace_path.is_file():
        return None
    try:
        manifest = json.loads(trace_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(manifest, dict):
        return None
    if manifest.get("trace_version") != TRACE_VERSION:
        return None
    if not isinstance(manifest.get("products"), dict):
        return None
    for prod_name, prod_meta in manifest["products"].items():
        if (
            not isinstance(prod_name, str)
            or not isinstance(prod_meta, dict)
            or prod_meta.get("file") != f"{prod_name}.npz"
        ):
            return None
    options = manifest.get("options")
    if not isinstance(options, dict):
        return None
    horizon = options.get("horizon")
    if not isinstance(horizon, int) or isinstance(horizon, bool) or horizon <= 0:
        return None
    if not isinstance(manifest.get("created_at", ""), str):
        return None
    summary_sha256 = manifest.get("summary_sha256", "")
    if not isinstance(summary_sha256, str):
        return None
    raw_summary = _summary_for_digest(folder, summary_sha256)
    if raw_summary is None:
        return None
    try:
        summary = json.loads(raw_summary)
    except json.JSONDecodeError:
        return None
    if not isinstance(summary, dict):
        return None
    summary_opts = summary.get("options", {})
    if not isinstance(summary_opts, dict):
        return None
    expected_horizon = summary.get("horizon", summary_opts.get("horizon", 60))
    if (
        not isinstance(expected_horizon, int)
        or isinstance(expected_horizon, bool)
        or horizon != expected_horizon
    ):
        return None
    panels_field = summary.get("panels")
    if not isinstance(panels_field, list) or not all(
        isinstance(item, list)
        and len(item) == 2
        and isinstance(item[0], str)
        and isinstance(item[1], str)
        for item in panels_field
    ):
        return None
    if not isinstance(summary.get("peers", {}), dict):
        return None
    if manifest.get("study") not in ("bracket", "volatility"):
        return None
    if manifest.get("study") != summary.get("study"):
        return None
    if manifest["study"] == "bracket":
        expected_entry = summary.get("entry", summary_opts.get("entry", "close"))
        if expected_entry not in ("close", "next_open") or options.get("entry") != expected_entry:
            return None
        expected_stops = summary.get("stops", summary_opts.get("stops", "level"))
        if expected_stops not in ("level", "gap") or options.get("stops") != expected_stops:
            return None
        expected_cost = summary.get("cost_model", summary_opts.get("cost_model", "base"))
        if expected_cost not in ("base", "spread") or options.get("cost_model") != expected_cost:
            return None
    actual_study_id = _summary_study_id(summary)
    if (
        actual_study_id is None
        or manifest.get("study_id") != actual_study_id
        or folder.name != f"{summary['study']}-{actual_study_id[:12]}"
    ):
        return None
    if not _folds_in_development(summary):
        return None
    gen = manifest.get("generation", "")
    expected_prefix = f"trace-v{TRACE_VERSION}-{summary_sha256[:12]}-"
    if (
        not isinstance(gen, str)
        or not gen.startswith(expected_prefix)
        or "/" in gen
        or "\\" in gen
        or gen.startswith(".")
    ):
        return None
    if not (folder / gen).is_dir():
        return None
    gen_meta_path = folder / gen / GENERATION_META
    if not gen_meta_path.is_file():
        return None
    try:
        gen_meta = json.loads(gen_meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if (
        not isinstance(gen_meta, dict)
        or gen_meta.get("trace_version") != TRACE_VERSION
        or gen_meta.get("study") != manifest["study"]
        or gen_meta.get("study_id") != actual_study_id
        or gen_meta.get("summary_sha256") != summary_sha256
        or gen_meta.get("options") != manifest["options"]
        or gen_meta.get("products") != manifest["products"]
    ):
        return None
    return raw_summary, summary, manifest, summary_sha256


def load_manifest(folder: Path):
    """Load and verify a folder's `trace.json` single atomic pointer and its exact
    digest-matched summary (from `summary.json` or immutable `evidence/`), or None."""
    loaded = _load_manifest_raw(folder)
    if loaded is None:
        return None
    _raw_summary, summary, manifest, summary_sha256 = loaded
    return summary, manifest, summary_sha256


def committed_summary_bytes(folder: Path) -> bytes | None:
    """Read the authoritative committed summary bytes for a study folder.

    When `trace.json` is present, it is the single commit pointer for the folder and its
    exact digest-matched bytes are resolved (from `summary.json` or `evidence/`).
    Untraced folders read `summary.json` directly.
    """
    folder = Path(folder)
    if (folder / TRACE_MANIFEST).is_file():
        loaded = _load_manifest_raw(folder)
        if loaded is None:
            raise ValueError(f"{folder} has an invalid or unverified trace manifest")
        return loaded[0]
    summary_path = folder / "summary.json"
    if not summary_path.is_file():
        return None
    return summary_path.read_bytes()


def archive_existing_summaries(studies_root: Path) -> dict:
    """Idempotently copy all published summary bytes under `studies_root` into
    `<studies_root>/evidence/<sha256>.json` without altering any live folder or verdict."""
    root = Path(studies_root)
    ev_dir = root / EVIDENCE_DIR
    archived = 0
    existing = 0
    seen: set[str] = set()
    if not root.is_dir():
        return dict(archived=0, existing=0, total=0)
    for entry in sorted(root.iterdir()):
        if not entry.is_dir() or entry.name.startswith(".") or entry.name == EVIDENCE_DIR:
            continue
        candidates: list[bytes] = []
        summary_path = entry / "summary.json"
        if summary_path.is_file():
            candidates.append(summary_path.read_bytes())
        if (entry / TRACE_MANIFEST).is_file():
            loaded = _load_manifest_raw(entry)
            if loaded is not None:
                candidates.append(loaded[0])
        for raw in candidates:
            digest = hashlib.sha256(raw).hexdigest()
            if digest in seen:
                continue
            seen.add(digest)
            target = ev_dir / f"{digest}.json"
            if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == digest:
                existing += 1
            else:
                archive_bytes(root, raw)
                archived += 1
    if ev_dir.is_dir():
        _fsync_ancestors(ev_dir)
    return dict(archived=archived, existing=existing, total=archived + existing)


def _panel_matches(summary: dict, panel) -> bool:
    """A trace belongs to `panel` only when both the base `panel_id` and its recorded
    peer panel IDs match the current manifest."""
    product = panel.product
    panel_id = panel.manifest["panel_id"]
    if not any(
        isinstance(item, list) and len(item) == 2 and item[0] == product and item[1] == panel_id
        for item in summary.get("panels", [])
    ):
        return False
    recorded_peers = summary.get("peers", {}).get(product, {})
    current_peers = panel.manifest.get("peers", {})
    return recorded_peers == current_peers


def _mapping(obj, key: str) -> dict:
    if not isinstance(obj, dict):
        raise ValueError(f"Expected mapping while reading {key!r}")
    if key not in obj:
        return {}
    val = obj[key]
    if not isinstance(val, dict):
        raise ValueError(f"Expected mapping for {key!r}")
    return val


def _headline(study: str, summary: dict, product: str) -> dict:
    if study == "bracket":
        prod = _mapping(_mapping(summary, "by_product"), product)
        led = _mapping(_mapping(summary, "ledger"), product)
        daily = _mapping(_mapping(summary, "daily"), product)
        if "date" in daily and not isinstance(daily["date"], list):
            raise ValueError("Expected list for daily dates")
        dates = daily.get("date", [])
        return _finite(
            dict(
                policy_trades=prod.get("policy_trades", 0),
                policy_net=prod.get("policy_net"),
                policy_se=prod.get("policy_se"),
                rule_net=prod.get("rule_net"),
                ledger_trades=led.get("trades", 0),
                ledger_net_usd=led.get("net_usd", 0.0),
                ledger_usd_per_trade=led.get("usd_per_trade"),
                ledger_drawdown_usd=led.get("drawdown_usd"),
                ledger_winners=led.get("winners"),
                dates=len(dates),
                passed=bool(summary.get("passed", False)),
            )
        )
    mean = _mapping(summary, "mean")
    if "folds" in summary and not isinstance(summary["folds"], list):
        raise ValueError("Expected list of fold mappings")
    folds = summary.get("folds", [])
    if not all(isinstance(f, dict) for f in folds):
        raise ValueError("Expected list of fold mappings")
    return _finite(
        dict(
            rows=sum(_strict_int(f.get("rows", 0), "rows") for f in folds),
            r2_model=mean.get("r2_model"),
            r2_clock=mean.get("r2_clock"),
            r2_model_over_clock=mean.get("r2_model_over_clock"),
        )
    )


def list_studies(charts, product: str, studies_root: Path, revision: str | None = None) -> dict:
    """List verified traced development studies matching `product`'s current panel."""
    held = charts._load(product)
    panel = held.panel
    rev = held.revision
    panel_id = panel.manifest["panel_id"]
    if revision is not None and revision != rev:
        return dict(product=product, panel=panel_id, revision=rev, studies=[])
    root = Path(studies_root)
    items = []
    if root.is_dir():
        for entry in sorted(root.iterdir()):
            if not entry.is_dir() or entry.name.startswith(".") or entry.name == EVIDENCE_DIR:
                continue
            try:
                loaded = load_manifest(entry)
                if loaded is None:
                    continue
                summary, manifest, summary_sha256 = loaded
                if not _panel_matches(summary, panel):
                    continue
                meta = manifest.get("products", {}).get(product)
                if not isinstance(meta, dict):
                    continue
                verified_rows = _verify_trace_for_catalog(
                    entry, manifest, summary, summary_sha256, product, panel, rev, entry.name
                )
                study = manifest["study"]
                test_years = list(_test_years(summary))
                created_at = manifest.get("created_at", "")
                if not isinstance(created_at, str):
                    continue
                items.append(
                    dict(
                        id=entry.name,
                        study=study,
                        study_id=manifest["study_id"],
                        summary_sha256=summary_sha256,
                        trace_version=manifest["trace_version"],
                        created_at=created_at,
                        products=[p[0] for p in summary.get("panels", [])],
                        options=_finite(manifest.get("options", {})),
                        test_years=test_years,
                        rows=verified_rows,
                        headline=_headline(study, summary, product),
                    )
                )
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
                IndexError,
                OverflowError,
                FileNotFoundError,
            ):
                continue
    items.sort(key=lambda item: (item["created_at"], item["id"]), reverse=True)
    return dict(product=product, panel=panel_id, revision=rev, studies=items)


def _stride_indices(idx: np.ndarray, cap: int) -> tuple[np.ndarray, int]:
    """Uniformly stride `idx` down to at most `cap` points while keeping endpoints."""
    n = len(idx)
    if n <= cap:
        return idx, 1
    stride = math.ceil(n / cap)
    picked = idx[::stride].copy()
    if picked[-1] != idx[-1]:
        if len(picked) >= cap:
            picked[-1] = idx[-1]
        else:
            picked = np.append(picked, idx[-1])
    return picked, stride


def _load_verified_npz(folder: Path, manifest: dict, product: str) -> dict[str, np.ndarray]:
    meta = manifest.get("products", {}).get(product)
    if not meta:
        raise FileNotFoundError(f"Product {product} is not in trace {folder.name}")
    npz_path = folder / manifest["generation"] / meta["file"]
    if not npz_path.is_file():
        raise FileNotFoundError(f"Trace file missing for {product} in {folder.name}")
    raw = npz_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != meta.get("sha256"):
        raise ValueError(f"Trace file digest mismatch for {product} in {folder.name}")
    with np.load(io.BytesIO(raw), allow_pickle=False) as data:
        return {k: data[k] for k in data.files}


def _trace_cache_key(
    folder: Path,
    manifest: dict,
    summary: dict,
    summary_sha256: str,
    product: str,
    panel,
    rev: str,
    run_id: str,
) -> tuple[tuple, int, tuple[int, ...]]:
    meta = manifest.get("products", {}).get(product)
    if not isinstance(meta, dict):
        raise FileNotFoundError(f"Product {product} is not in trace {folder.name}")
    if meta.get("file") != f"{product}.npz":
        raise ValueError(
            f"Trace {run_id!r} product {product!r} points to unexpected file {meta.get('file')!r}"
        )
    meta_rows = _strict_int(meta.get("rows"), "rows")
    if meta_rows < 0:
        raise ValueError(f"Trace {run_id!r} has negative manifest row count {meta_rows}")
    npz_path = folder / manifest["generation"] / meta["file"]
    if not npz_path.is_file():
        raise FileNotFoundError(f"Trace file missing for {product} in {folder.name}")
    st = npz_path.stat()
    test_years = _test_years(summary)
    opts = manifest.get("options", {})
    key = (
        str(npz_path.resolve()),
        meta.get("sha256"),
        st.st_ino,
        st.st_size,
        st.st_mtime_ns,
        panel.manifest["panel_id"],
        rev,
        summary_sha256,
        test_years,
        opts.get("horizon"),
        opts.get("entry"),
        opts.get("stops"),
        opts.get("cost_model"),
    )
    return key, meta_rows, test_years


def _validate_trace_arrays(
    folder: Path,
    manifest: dict,
    summary_sha256: str,
    product: str,
    panel,
    run_id: str,
    meta_rows: int,
    test_years: tuple[int, ...],
) -> tuple[dict[str, np.ndarray], np.ndarray, np.ndarray]:
    """Load and validate an immutable `.npz` generation's digest binding, required arrays,
    dtypes, shapes, bounds, out-of-sample test years, and causal row order."""
    arrays = _load_verified_npz(folder, manifest, product)
    if "_summary_sha256" not in arrays:
        raise ValueError(f"Trace {run_id!r} is missing bound summary digest")
    bound = arrays["_summary_sha256"]
    if bound.ndim != 0 or str(bound.item()) != summary_sha256:
        raise ValueError(f"Trace {run_id!r} generation digest does not match summary_sha256")
    if "_product" not in arrays:
        raise ValueError(f"Trace {run_id!r} is missing bound product identity")
    bound_prod = arrays["_product"]
    if bound_prod.ndim != 0 or str(bound_prod.item()) != product:
        raise ValueError(
            f"Trace {run_id!r} product file belongs to {bound_prod.item()!r}, not {product!r}"
        )
    end_ns = panel.base("end_ns")
    dates = np.asarray(panel.base("date"), dtype=np.int64)
    n_rows = len(end_ns)
    study = manifest["study"]
    required = BRACKET_REQUIRED_ARRAYS if study == "bracket" else VOLATILITY_REQUIRED_ARRAYS
    missing = [name for name in required if name not in arrays]
    if missing:
        raise ValueError(f"Trace {run_id!r} is missing required arrays: {', '.join(missing)}")
    checked = list(required)
    if study == "bracket" and "exit_at_open" in arrays:
        checked.append("exit_at_open")
    n_decisions = len(arrays["row"]) if np.asarray(arrays["row"]).ndim == 1 else -1
    if n_decisions < 0:
        raise ValueError(f"Trace {run_id!r} has non-1D row array")
    if meta_rows != n_decisions:
        raise ValueError(
            f"Trace {run_id!r} manifest row count {meta_rows} does not match array length "
            f"{n_decisions}"
        )
    int_names = BRACKET_INT_ARRAYS if study == "bracket" else VOLATILITY_INT_ARRAYS
    bool_int_names = BRACKET_BOOL_INT_ARRAYS if study == "bracket" else ()
    float_names = BRACKET_FLOAT_ARRAYS if study == "bracket" else VOLATILITY_FLOAT_ARRAYS
    for name in checked:
        arr = np.asarray(arrays[name])
        if arr.ndim != 1 or len(arr) != n_decisions:
            raise ValueError(
                f"Trace {run_id!r} array {name!r} has invalid shape {arr.shape} "
                f"(expected ({n_decisions},))"
            )
        if name in int_names and arr.dtype.kind not in ("i", "u"):
            raise ValueError(f"Trace {run_id!r} array {name!r} must be integer, got {arr.dtype}")
        if name in bool_int_names and arr.dtype.kind not in ("i", "u", "b"):
            raise ValueError(
                f"Trace {run_id!r} array {name!r} must be integer or bool, got {arr.dtype}"
            )
        if name in float_names and arr.dtype.kind not in ("f", "i", "u"):
            raise ValueError(f"Trace {run_id!r} array {name!r} must be numeric, got {arr.dtype}")

    rows = arrays["row"].astype(np.int64)
    if len(rows) and (int(rows.min()) < 0 or int(rows.max()) >= n_rows):
        raise ValueError(f"Trace row index out of panel bounds for {run_id!r}")
    if len(rows):
        min_year = periods.DEVELOPMENT[0].year
        max_year = periods.DEVELOPMENT[1].year
        if not test_years or any(y < min_year or y > max_year for y in test_years):
            raise ValueError(f"Trace has no valid development test years for {run_id!r}")
        row_years = dates[rows] // 10000
        if not np.isin(row_years, test_years).all():
            raise ValueError(
                f"Trace rows fall outside declared out-of-sample test years for {run_id!r}"
            )
    if study == "bracket":
        entry_rows = arrays["entry_row"].astype(np.int64)
        exit_rows = arrays["exit_row"].astype(np.int64)
        for col in (entry_rows, exit_rows):
            if len(col) and (int(col.min()) < 0 or int(col.max()) >= n_rows):
                raise ValueError(f"Trace row index out of panel bounds for {run_id!r}")
        if len(rows) and ((entry_rows < rows).any() or (exit_rows < entry_rows).any()):
            raise ValueError(f"Trace entry/exit rows are non-causal for {run_id!r}")
    return arrays, rows, end_ns


def _verify_trace_for_catalog(
    folder: Path,
    manifest: dict,
    summary: dict,
    summary_sha256: str,
    product: str,
    panel,
    rev: str,
    run_id: str,
) -> int:
    """Verify a trace generation for `/api/panel/studies` using the lightweight catalog
    cache (256 entries) so listing many runs never evicts the full-array trace cache."""
    cache_key, meta_rows, test_years = _trace_cache_key(
        folder, manifest, summary, summary_sha256, product, panel, rev, run_id
    )
    with _TRACE_CACHE_LOCK:
        cached_total = _CATALOG_CACHE.get(cache_key)
        if cached_total is not None:
            if cached_total != meta_rows:
                raise ValueError(
                    f"Trace {run_id!r} manifest row count {meta_rows} does not match "
                    f"array length {cached_total}"
                )
            _CATALOG_CACHE.move_to_end(cache_key)
            return cached_total

    _arrays, rows, _end_ns = _validate_trace_arrays(
        folder, manifest, summary_sha256, product, panel, run_id, meta_rows, test_years
    )
    total = len(rows)
    with _TRACE_CACHE_LOCK:
        _CATALOG_CACHE[cache_key] = total
        _CATALOG_CACHE.move_to_end(cache_key)
        while len(_CATALOG_CACHE) > _CATALOG_CACHE_MAX:
            _CATALOG_CACHE.popitem(last=False)
    return total


def _load_prepared_trace(
    folder: Path,
    manifest: dict,
    summary: dict,
    summary_sha256: str,
    product: str,
    panel,
    rev: str,
    run_id: str,
) -> dict:
    """Verify, validate, and cache one immutable trace generation's arrays, timestamps,
    and (for bracket runs) full test-span one-position ledger equity."""
    cache_key, meta_rows, test_years = _trace_cache_key(
        folder, manifest, summary, summary_sha256, product, panel, rev, run_id
    )
    with _TRACE_CACHE_LOCK:
        cached = _TRACE_CACHE.get(cache_key)
        if cached is not None:
            if cached["total"] != meta_rows:
                raise ValueError(
                    f"Trace {run_id!r} manifest row count {meta_rows} does not match "
                    f"array length {cached['total']}"
                )
            _TRACE_CACHE.move_to_end(cache_key)
            return cached

    arrays, rows, end_ns = _validate_trace_arrays(
        folder, manifest, summary_sha256, product, panel, run_id, meta_rows, test_years
    )
    study = manifest["study"]

    def ts_of(row_idx: np.ndarray, at_open: bool = False) -> np.ndarray:
        raw = np.asarray(end_ns[row_idx], dtype=np.int64)
        if at_open:
            raw = raw - research.MINUTE
        return (raw // research.NS).astype(np.int64)

    decision_t = ts_of(rows)

    if study == "bracket":
        entry_rows = arrays["entry_row"].astype(np.int64)
        exit_rows = arrays["exit_row"].astype(np.int64)
        is_next_open = manifest.get("options", {}).get("entry") == "next_open"
        # `next_open` enters at the opening boundary of `entry_row` (`end_ns - 60s`),
        # not its close, so first-bar exits keep their full 60-second duration and
        # post-closure entries sit at the reopen open. Both immediate beyond-bracket
        # `next_open` exits (`hit == 0` and `exit_row == entry_row`) and gap-stop fills
        # (`exit_at_open == 1`) happen at the exit bar's opening boundary.
        entry_t = ts_of(entry_rows, at_open=is_next_open)
        if "exit_at_open" in arrays:
            exit_open = arrays["exit_at_open"].astype(bool)
        elif manifest.get("options", {}).get("stops") == "gap":
            # Earlier v1 traces without `exit_at_open` still record `side`, `stop_price`,
            # `exit_price`, and `hit`: a gap stop fills strictly beyond `stop_price`.
            exit_open = (arrays["hit"] < 0) & (
                arrays["side"] * (arrays["stop_price"] - arrays["exit_price"]) > 1e-9
            )
        else:
            exit_open = np.zeros(len(rows), dtype=bool)
        if is_next_open:
            exit_open = exit_open | ((arrays["hit"] == 0) & (exit_rows == entry_rows))
        exit_t = np.where(exit_open, ts_of(exit_rows, at_open=True), ts_of(exit_rows))
        close_arr = np.asarray(panel.base("close"), dtype=np.float64)
        decision_price = close_arr[rows]

        # Full test-span one-position ledger equity curve (in exit-time order).
        led_mask = arrays["ledger"].astype(bool)
        led_idx = np.flatnonzero(led_mask)
        if len(led_idx):
            order = led_idx[np.argsort(exit_t[led_idx], kind="stable")]
            led_usd = arrays["usd"][order].astype(np.float64)
            cum_usd = np.cumsum(led_usd)
            peak = np.maximum.accumulate(np.r_[0.0, cum_usd])[1:]
            dd = float(np.max(peak - cum_usd))
            equity = dict(
                t=exit_t[order].tolist(),
                entry_t=entry_t[order].tolist(),
                trade_usd=_finite_list(led_usd, 2),
                cum_usd=_finite_list(cum_usd, 2),
                trades=len(order),
                net_usd=round(float(cum_usd[-1]), 2),
                drawdown_usd=round(dd, 2),
            )
        else:
            equity = dict(
                t=[],
                entry_t=[],
                trade_usd=[],
                cum_usd=[],
                trades=0,
                net_usd=0.0,
                drawdown_usd=0.0,
            )
        prepared = dict(
            arrays=arrays,
            total=len(rows),
            decision_t=decision_t,
            entry_t=entry_t,
            exit_t=exit_t,
            decision_price=decision_price,
            equity=equity,
        )
    else:
        prepared = dict(arrays=arrays, total=len(rows), ts=decision_t)

    with _TRACE_CACHE_LOCK:
        _CATALOG_CACHE[cache_key] = len(rows)
        _CATALOG_CACHE.move_to_end(cache_key)
        while len(_CATALOG_CACHE) > _CATALOG_CACHE_MAX:
            _CATALOG_CACHE.popitem(last=False)
        _TRACE_CACHE[cache_key] = prepared
        _TRACE_CACHE.move_to_end(cache_key)
        while len(_TRACE_CACHE) > _TRACE_CACHE_MAX:
            _TRACE_CACHE.popitem(last=False)
    return prepared


def load_trace(
    charts,
    product: str,
    run_id: str,
    start: int,
    end: int,
    studies_root: Path,
    revision: str | None = None,
    limit: int = DEFAULT_DECISION_LIMIT,
    expected_digest: str | None = None,
) -> dict:
    """Serve one verified study trace over `[start, end]` for `product`'s current panel."""
    if start > end:
        raise ValueError("start must be <= end")
    if limit < 1:
        raise ValueError("limit must be positive")
    effective_limit = min(limit, DECISION_LIMIT)
    held = charts._load(product)
    panel = held.panel
    rev = held.revision
    panel_id = panel.manifest["panel_id"]
    if revision is not None and revision != rev:
        return dict(product=product, run=run_id, revision=rev, stale=True)
    folder = _safe_folder(studies_root, run_id)
    loaded = load_manifest(folder)
    if loaded is None:
        raise FileNotFoundError(f"No verified trace for study run {run_id!r}")
    summary, manifest, summary_sha256 = loaded
    if not _panel_matches(summary, panel):
        raise ValueError(f"Study run {run_id!r} was not built on the current {product} panel")
    if expected_digest is not None and expected_digest != summary_sha256:
        return dict(
            product=product,
            run=run_id,
            revision=rev,
            stale=True,
            digest_changed=True,
            summary_sha256=summary_sha256,
        )
    prepared = _load_prepared_trace(
        folder, manifest, summary, summary_sha256, product, panel, rev, run_id
    )
    arrays = prepared["arrays"]
    study = manifest["study"]
    base = dict(
        product=product,
        panel=panel_id,
        revision=rev,
        run=run_id,
        study=study,
        study_id=manifest["study_id"],
        summary_sha256=summary_sha256,
        trace_version=manifest["trace_version"],
        options=_finite(manifest.get("options", {})),
        headline=_headline(study, summary, product),
    )

    if study == "bracket":
        decision_t = prepared["decision_t"]
        entry_t = prepared["entry_t"]
        exit_t = prepared["exit_t"]
        decision_price = prepared["decision_price"]

        # Decisions overlapping the requested window `[start, end]`.
        win_idx = np.flatnonzero((exit_t >= start) & (decision_t <= end))
        count = len(win_idx)
        if count <= effective_limit:
            decisions = dict(
                t=decision_t[win_idx].tolist(),
                entry_t=entry_t[win_idx].tolist(),
                exit_t=exit_t[win_idx].tolist(),
                side=arrays["side"][win_idx].astype(int).tolist(),
                take=arrays["take"][win_idx].astype(int).tolist(),
                ledger=arrays["ledger"][win_idx].astype(int).tolist(),
                hit=arrays["hit"][win_idx].astype(int).tolist(),
                forecast=_finite_list(arrays["forecast"][win_idx], 4),
                chance=_finite_list(arrays["chance"][win_idx], 4),
                cost=_finite_list(arrays["cost"][win_idx], 4),
                gross=_finite_list(arrays["gross"][win_idx], 4),
                net=_finite_list(arrays["net"][win_idx], 4),
                usd=_finite_list(arrays["usd"][win_idx], 2),
                decision_price=_finite_list(decision_price[win_idx]),
                entry_price=_finite_list(arrays["entry_price"][win_idx]),
                stop_price=_finite_list(arrays["stop_price"][win_idx]),
                target_price=_finite_list(arrays["target_price"][win_idx]),
                exit_price=_finite_list(arrays["exit_price"][win_idx]),
            )
        else:
            decisions = None

        f_idx = np.flatnonzero((decision_t >= start) & (decision_t <= end))
        f_pick, f_stride = _stride_indices(f_idx, SERIES_CAP)
        forecast_series = dict(
            t=decision_t[f_pick].tolist(),
            forecast=_finite_list(arrays["forecast"][f_pick], 4),
            cost=_finite_list(arrays["cost"][f_pick], 4),
            actual=_finite_list(arrays["gross"][f_pick], 4),
            take=arrays["take"][f_pick].astype(int).tolist(),
            count=len(f_idx),
            stride=int(f_stride),
        )
        return base | dict(
            count=count,
            total=prepared["total"],
            decisions=decisions,
            forecast_series=forecast_series,
            equity=dict(prepared["equity"]),
        )

    # Volatility trace: out-of-sample forecast, clock baseline, and realized lvol_{horizon}.
    ts = prepared["ts"]
    idx = np.flatnonzero((ts >= start) & (ts <= end))
    pick, stride = _stride_indices(idx, SERIES_CAP)
    return base | dict(
        count=len(idx),
        total=prepared["total"],
        horizon=_strict_int(manifest.get("options", {}).get("horizon", 60), "horizon"),
        series=dict(
            t=ts[pick].tolist(),
            forecast=_finite_list(arrays["forecast"][pick], 4),
            clock=_finite_list(arrays["clock"][pick], 4),
            actual=_finite_list(arrays["actual"][pick], 4),
            count=len(idx),
            stride=int(stride),
        ),
    )
