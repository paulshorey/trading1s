"""Versioned, atomic per-decision study traces and panel-explorer endpoints.

Each `bracket` or `volatility` study run publishes a versioned trace beside its
`summary.json`, tied to the run's `study_id` and exact `summary_sha256`. Writers
serialize per study folder through `.publish.lock`, stage immutable `trace-v1-*`
generations before replacing `summary.json` and `trace.json`, and retain published
generations so concurrent readers are never broken. If replacing `trace.json` fails
after `summary.json` is updated, the previous `summary.json` is restored atomically
so an existing working trace stays online.

Every published summary is also archived by its SHA-256 digest under `<out>/evidence/`
so prior verdicts (such as the 64 runs behind the NQ robustness check) remain verifiable
even if a summary folder is later overwritten under the same study ID.
"""

import fcntl
import hashlib
import json
import math
import os
import shutil
import uuid
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from . import panel as research
from . import periods

TRACE_VERSION = 1
TRACE_MANIFEST = "trace.json"
EVIDENCE_DIR = "evidence"
DEFAULT_DECISION_LIMIT = 1500
SERIES_CAP = 2000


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


def _write_atomic(path: Path, payload: bytes) -> None:
    """Write `payload` to `path` via a sibling temporary file, fsync, and atomic replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.parent / f".partial-{uuid.uuid4().hex[:12]}.tmp"
    try:
        with open(staging, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staging, path)
    except BaseException:
        staging.unlink(missing_ok=True)
        raise


@contextmanager
def publish_lock(folder: Path):
    """Serialize summary and trace publications targeting the same study folder."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / ".publish.lock", "a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def archive_bytes(out: Path, payload: bytes) -> str:
    """Store exact summary bytes under `<out>/evidence/<sha256>.json` if absent.

    Returns the lowercase hex SHA-256 digest of `payload`.
    """
    digest = hashlib.sha256(payload).hexdigest()
    target = Path(out) / EVIDENCE_DIR / f"{digest}.json"
    if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() == digest:
        return digest
    _write_atomic(target, payload)
    return digest


def stage_trace(folder: Path, study_id: str, summary_sha256: str, trace: dict):
    """Stage an immutable trace generation and its manifest file without touching any
    live `trace.json` or `summary.json`. Returns `(final_dir, staged_manifest, manifest)`."""
    folder = Path(folder)
    gen = uuid.uuid4().hex[:12]
    final_name = f"trace-v{TRACE_VERSION}-{gen}"
    staging_dir = folder / f".{final_name}"
    final_dir = folder / final_name
    staged_manifest = folder / f".partial-trace-{gen}.json"
    staging_dir.mkdir(parents=True, exist_ok=False)
    renamed = False
    try:
        product_meta = {}
        for product, arrays in sorted(trace["products"].items()):
            out_file = staging_dir / f"{product}.npz"
            np.savez_compressed(out_file, **arrays)
            digest = hashlib.sha256(out_file.read_bytes()).hexdigest()
            rows = len(arrays["row"]) if "row" in arrays else 0
            product_meta[product] = dict(file=out_file.name, rows=rows, sha256=digest)
        os.replace(staging_dir, final_dir)
        renamed = True
        manifest = dict(
            trace_version=TRACE_VERSION,
            study=trace["study"],
            study_id=study_id,
            summary_sha256=summary_sha256,
            generation=final_name,
            created_at=datetime.now(UTC).isoformat(timespec="seconds"),
            options=_finite(trace.get("options", {})),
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


def write_trace(folder: Path, study_id: str, summary_sha256: str, trace: dict) -> dict:
    """Publish a versioned trace atomically beside `folder / 'summary.json'` under the
    folder's publish lock. Published generations are retained so concurrent readers stay
    valid; only hidden abandoned staging directories are cleared."""
    folder = Path(folder)
    with publish_lock(folder):
        final_dir, staged_manifest, manifest = stage_trace(folder, study_id, summary_sha256, trace)
        try:
            os.replace(staged_manifest, folder / TRACE_MANIFEST)
        except BaseException:
            staged_manifest.unlink(missing_ok=True)
            shutil.rmtree(final_dir, ignore_errors=True)
            raise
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


def _folds_in_development(summary: dict) -> bool:
    """Refuse any summary whose folds reach past the development period."""
    max_year = periods.DEVELOPMENT[1].year
    return all(int(f.get("test_year", 0)) <= max_year for f in summary.get("folds", []))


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


def load_manifest(folder: Path):
    """Load and verify a folder's `trace.json` single atomic pointer and its exact
    digest-matched summary (from `summary.json` or immutable `evidence/`), or None."""
    trace_path = folder / TRACE_MANIFEST
    if not trace_path.is_file():
        return None
    try:
        manifest = json.loads(trace_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if manifest.get("trace_version") != TRACE_VERSION:
        return None
    summary_sha256 = manifest.get("summary_sha256", "")
    raw_summary = _summary_for_digest(folder, summary_sha256)
    if raw_summary is None:
        return None
    try:
        summary = json.loads(raw_summary)
    except json.JSONDecodeError:
        return None
    if manifest.get("study") not in ("bracket", "volatility"):
        return None
    if manifest.get("study") != summary.get("study"):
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
    if not gen or "/" in gen or "\\" in gen or gen.startswith("."):
        return None
    if not (folder / gen).is_dir():
        return None
    return summary, manifest, summary_sha256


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


def _headline(study: str, summary: dict, product: str) -> dict:
    if study == "bracket":
        prod = summary.get("by_product", {}).get(product, {})
        led = summary.get("ledger", {}).get(product, {})
        daily = summary.get("daily", {}).get(product, {})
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
                dates=len(daily.get("date", [])),
                passed=bool(summary.get("passed", False)),
            )
        )
    mean = summary.get("mean", {})
    folds = summary.get("folds", [])
    return _finite(
        dict(
            rows=sum(int(f.get("rows", 0)) for f in folds),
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
            loaded = load_manifest(entry)
            if loaded is None:
                continue
            summary, manifest, summary_sha256 = loaded
            if not _panel_matches(summary, panel):
                continue
            meta = manifest.get("products", {}).get(product)
            if not meta:
                continue
            npz_path = entry / manifest["generation"] / meta["file"]
            if not npz_path.is_file():
                continue
            study = manifest["study"]
            folds = summary.get("folds", [])
            test_years = [int(f["test_year"]) for f in folds if "test_year" in f]
            items.append(
                dict(
                    id=entry.name,
                    study=study,
                    study_id=manifest["study_id"],
                    summary_sha256=summary_sha256,
                    trace_version=manifest["trace_version"],
                    created_at=manifest.get("created_at", ""),
                    products=[p[0] for p in summary.get("panels", [])],
                    options=_finite(manifest.get("options", {})),
                    test_years=test_years,
                    rows=int(meta.get("rows", 0)),
                    headline=_headline(study, summary, product),
                )
            )
    items.sort(key=lambda item: (item["created_at"], item["id"]), reverse=True)
    return dict(product=product, panel=panel_id, revision=rev, studies=items)


def _stride_indices(idx: np.ndarray, cap: int) -> tuple[np.ndarray, int]:
    """Uniformly stride `idx` down to at most `cap` points while keeping endpoints."""
    n = len(idx)
    if n <= cap:
        return idx, 1
    stride = math.ceil(n / cap)
    picked = idx[::stride]
    if picked[-1] != idx[-1]:
        picked = np.append(picked, idx[-1])
    return picked, stride


def _load_verified_npz(folder: Path, manifest: dict, product: str) -> dict[str, np.ndarray]:
    meta = manifest.get("products", {}).get(product)
    if not meta:
        raise FileNotFoundError(f"Product {product} is not in trace {folder.name}")
    npz_path = folder / manifest["generation"] / meta["file"]
    if not npz_path.is_file():
        raise FileNotFoundError(f"Trace file missing for {product} in {folder.name}")
    if hashlib.sha256(npz_path.read_bytes()).hexdigest() != meta.get("sha256"):
        raise ValueError(f"Trace file digest mismatch for {product} in {folder.name}")
    with np.load(npz_path) as data:
        return {k: data[k] for k in data.files}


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
    arrays = _load_verified_npz(folder, manifest, product)
    end_ns = panel.base("end_ns")
    n_rows = len(end_ns)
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

    def ts_of(rows: np.ndarray, at_open: bool = False) -> np.ndarray:
        if len(rows) and (int(rows.min()) < 0 or int(rows.max()) >= n_rows):
            raise ValueError(f"Trace row index out of panel bounds for {run_id!r}")
        raw = np.asarray(end_ns[rows], dtype=np.int64)
        if at_open:
            raw = raw - research.MINUTE
        return (raw // research.NS).astype(np.int64)

    if study == "bracket":
        rows = arrays["row"].astype(np.int64)
        entry_rows = arrays["entry_row"].astype(np.int64)
        exit_rows = arrays["exit_row"].astype(np.int64)
        is_next_open = manifest.get("options", {}).get("entry") == "next_open"
        decision_t = ts_of(rows)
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

        # Decisions overlapping the requested window `[start, end]`.
        win_idx = np.flatnonzero((exit_t >= start) & (decision_t <= end))
        count = len(win_idx)
        if count <= limit:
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
            total=len(rows),
            decisions=decisions,
            forecast_series=forecast_series,
            equity=equity,
        )

    # Volatility trace: out-of-sample forecast, clock baseline, and realized lvol_{horizon}.
    rows = arrays["row"].astype(np.int64)
    ts = ts_of(rows)
    idx = np.flatnonzero((ts >= start) & (ts <= end))
    pick, stride = _stride_indices(idx, SERIES_CAP)
    return base | dict(
        count=len(idx),
        total=len(rows),
        horizon=int(manifest.get("options", {}).get("horizon", 60)),
        series=dict(
            t=ts[pick].tolist(),
            forecast=_finite_list(arrays["forecast"][pick], 4),
            clock=_finite_list(arrays["clock"][pick], 4),
            actual=_finite_list(arrays["actual"][pick], 4),
            count=len(idx),
            stride=int(stride),
        ),
    )
