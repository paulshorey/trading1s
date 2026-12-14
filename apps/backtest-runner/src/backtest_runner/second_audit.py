"""Development-period input health, redundancy clustering, and screen-metric audit builder."""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
from strategy_core import feature_audit

from . import periods, second_data
from .databento_common import ROOT

AUDIT_DIR = ROOT / "data/research/second-audits"
DEFAULT_SAMPLE_SECONDS = 300
PIN_PREFIX_LEN = 12
_PRODUCT_RE = re.compile(r"[A-Z0-9]{1,8}")
_PIN_RE = re.compile(r"[a-f0-9]{64}")


def _finite_round(value, digits: int = 6) -> float | None:
    if value is None:
        return None
    f = float(value)
    return round(f, digits) if np.isfinite(f) else None


def _normalize_products(products) -> list[str]:
    items = [products] if isinstance(products, str) else list(dict.fromkeys(products))
    if not items:
        raise ValueError("Choose at least one product")
    return items


def _parse_iso_bound(value, label: str) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    raw = str(value).strip()
    try:
        parsed = date.fromisoformat(raw)
    except ValueError:
        raise ValueError(f"{label} must be a valid YYYY-MM-DD date, got {value!r}") from None
    if parsed.isoformat() != raw:
        raise ValueError(f"{label} must be formatted as YYYY-MM-DD, got {value!r}")
    return parsed


def _validate_positive_int(value, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)) or int(value) <= 0:
        raise ValueError(f"{label} must be a positive integer")
    return int(value)


def _validate_product_and_pin(product: str, pin: str) -> None:
    if not isinstance(product, str) or not _PRODUCT_RE.fullmatch(product):
        raise ValueError(f"Invalid product: {product!r}")
    if not isinstance(pin, str) or not _PIN_RE.fullmatch(pin):
        raise ValueError(f"Invalid dataset revision pin: {pin!r}")


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _development_active_days(
    dataset: second_data.Dataset, start_day=None, end_day=None
) -> list[str]:
    start_bound = _parse_iso_bound(start_day, "start_day")
    end_bound = _parse_iso_bound(end_day, "end_day")
    dev_start, dev_end = periods.research_dates("development", start_bound, end_bound)
    lo_iso, hi_iso = dev_start.isoformat(), dev_end.isoformat()
    days = [
        day
        for day, meta in sorted(dataset.spec["days"].items())
        if lo_iso <= day <= hi_iso and meta.get("status") == "active"
    ]
    if not days:
        raise ValueError(f"No active development clearing dates in range for {dataset.product}")
    periods.research_dates("development", date.fromisoformat(days[0]), date.fromisoformat(days[-1]))
    return days


def _select_audited_features(
    root: Path, dataset: second_data.Dataset, resolved_pins: dict[str, str]
) -> tuple[list[str], list[str], dict[str, str]]:
    """Select all delivery-local, calendar clock, and pin-available peer features."""
    audited: list[str] = []
    skipped_peers: list[str] = []
    used_pins = {dataset.product: resolved_pins[dataset.product]}
    peer_features_cache: dict[str, set[str] | None] = {}

    for name in sorted(dataset.spec["features"]):
        if not name.startswith("peer_"):
            audited.append(name)
            continue
        parts = name.split("_", 2)
        if len(parts) != 3:
            audited.append(name)
            continue
        _, peer, key = parts
        if peer not in resolved_pins:
            skipped_peers.append(name)
            continue
        if peer not in peer_features_cache:
            try:
                peer_spec = second_data.manifest(root, peer, resolved_pins[peer])
                peer_features_cache[peer] = set(peer_spec["features"].keys())
            except (FileNotFoundError, ValueError):
                peer_features_cache[peer] = None
        peer_cols = peer_features_cache[peer]
        if peer_cols is None or key not in peer_cols:
            skipped_peers.append(name)
            continue
        audited.append(name)
        used_pins[peer] = resolved_pins[peer]

    return audited, skipped_peers, dict(sorted(used_pins.items()))


def _load_screen_report(
    screen_path: Path,
) -> tuple[dict, dict[tuple[str, int], dict], dict[str, list[dict]]]:
    path = Path(screen_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("rows"), list):
        raise ValueError(f"Invalid second-screen JSON report: {path}")
    period = data.get("period")
    if period is not None and period != "development":
        raise ValueError(f"Screen report period must be 'development', got {period!r}")
    by_feat_h: dict[tuple[str, int], dict] = {}
    by_feat: dict[str, list[dict]] = {}
    for row in data["rows"]:
        if not isinstance(row, dict):
            continue
        feat = row.get("feature")
        horizon = row.get("horizon_seconds")
        if not isinstance(feat, str) or isinstance(horizon, bool) or not isinstance(horizon, int):
            continue
        by_feat_h[(feat, horizon)] = row
        by_feat.setdefault(feat, []).append(row)
    return data, by_feat_h, by_feat


def _merge_screen_metrics(
    feature_name: str,
    product: str,
    by_feat_h: dict[tuple[str, int], dict] | None,
    by_feat: dict[str, list[dict]] | None,
) -> dict:
    empty = {
        "ic_300": None,
        "t_300": None,
        "ic_900": None,
        "t_900": None,
        "ic_3600": None,
        "t_3600": None,
        "agree_3600": None,
        "passed": None,
        "product_ic_3600": None,
    }
    if not by_feat_h or not by_feat:
        return empty
    feat_rows = by_feat.get(feature_name)
    if not feat_rows:
        return empty

    out = dict(empty)
    for horizon in (300, 900, 3600):
        row = by_feat_h.get((feature_name, horizon))
        if row is None:
            continue
        out[f"ic_{horizon}"] = _finite_round(row.get("ic"), 6)
        out[f"t_{horizon}"] = _finite_round(row.get("t_stat"), 4)

    out["passed"] = any(bool(r.get("passed")) for r in feat_rows)

    row_3600 = by_feat_h.get((feature_name, 3600))
    if row_3600 is not None:
        products_map = row_3600.get("products")
        if isinstance(products_map, dict):
            out["product_ic_3600"] = _finite_round(products_map.get(product), 6)
            ic_3600 = row_3600.get("ic")
            if ic_3600 is not None and np.isfinite(ic_3600) and float(ic_3600) != 0.0:
                pooled_prods = row_3600.get("pooled_products") or list(products_map.keys())
                pool_ics = [
                    float(products_map[p])
                    for p in pooled_prods
                    if p in products_map
                    and products_map[p] is not None
                    and np.isfinite(products_map[p])
                ]
                denom = int(row_3600.get("requested_products") or len(products_map))
                if denom > 0 and pool_ics:
                    sign = 1 if float(ic_3600) > 0 else -1
                    same_sign = sum(
                        1 for v in pool_ics if v != 0.0 and (1 if v > 0 else -1) == sign
                    )
                    out["agree_3600"] = f"{same_sign}/{denom}"
    return out


def build_audit(
    root,
    products,
    *,
    start_day=None,
    end_day=None,
    sample_seconds: int = DEFAULT_SAMPLE_SECONDS,
    screen_path=None,
    output_dir=AUDIT_DIR,
    pins=None,
    threshold: float = feature_audit.DEFAULT_REDUNDANCY_THRESHOLD,
) -> dict:
    """Build and persist per-product development-period feature health & redundancy audits."""
    store_root = Path(root)
    out_dir = Path(output_dir)
    product_list = _normalize_products(products)
    sample_seconds = _validate_positive_int(sample_seconds, "sample_seconds")
    if not (0.0 < float(threshold) <= 1.0):
        raise ValueError("threshold must be in (0, 1]")
    threshold = float(threshold)

    resolved_pins = dict(pins) if pins is not None else second_data.revisions(store_root)

    screen_data = by_feat_h = by_feat = None
    if screen_path is not None:
        screen_data, by_feat_h, by_feat = _load_screen_report(Path(screen_path))

    reports: dict[str, dict] = {}
    files: dict[str, str] = {}

    for product in product_list:
        if product not in resolved_pins:
            raise ValueError(f"No dataset pin available for product {product}")
        pin = resolved_pins[product]
        _validate_product_and_pin(product, pin)
        dataset = second_data.Dataset(store_root, product, resolved_pins)
        days = _development_active_days(dataset, start_day=start_day, end_day=end_day)
        audited_features, skipped_peers, used_pins = _select_audited_features(
            store_root, dataset, resolved_pins
        )

        buffers: dict[str, list[np.ndarray]] = {name: [] for name in audited_features}
        sampled_rows = 0
        for day in days:
            meta = dataset.spec["days"][day]
            rows = dataset.day(day, audited_features)
            n = len(rows.ends)
            ordinal = meta["first"] + np.arange(n)
            idx = np.flatnonzero(rows.eligible & (ordinal % sample_seconds == 0))
            if not len(idx):
                continue
            sampled_rows += len(idx)
            for name in audited_features:
                buffers[name].append(np.asarray(rows.values[name][idx], dtype=np.float64))

        values_by_name = {
            name: (np.concatenate(parts) if parts else np.empty(0, dtype=np.float64))
            for name, parts in buffers.items()
        }

        health = feature_audit.summarize_feature_health(values_by_name)
        redundancy = feature_audit.find_redundancy_clusters(values_by_name, threshold=threshold)

        features_out: dict[str, dict] = {}
        for name in audited_features:
            screen_metrics = _merge_screen_metrics(name, product, by_feat_h, by_feat)
            features_out[name] = {
                **health[name],
                **redundancy[name],
                **screen_metrics,
            }

        cluster_ids = {
            entry["cluster_id"]
            for entry in features_out.values()
            if entry["cluster_id"] is not None
        }
        status_counts = {
            "active": sum(1 for e in features_out.values() if e["status"] == "active"),
            "dead_constant": sum(
                1 for e in features_out.values() if e["status"] == "dead_constant"
            ),
            "low_coverage": sum(1 for e in features_out.values() if e["status"] == "low_coverage"),
            "mostly_missing": sum(
                1 for e in features_out.values() if e["status"] == "mostly_missing"
            ),
        }

        screen_meta = None
        if screen_data is not None:
            screen_pins = screen_data.get("pins") or {}
            screen_meta = {
                "path": str(Path(screen_path)),
                "products": screen_data.get("products"),
                "horizons": screen_data.get("horizons"),
                "start": screen_data.get("start"),
                "end": screen_data.get("end"),
                "pin_match": screen_pins.get(product) == pin if product in screen_pins else None,
            }

        generated_at = datetime.now(UTC).isoformat(timespec="seconds")
        report = {
            "kind": "second_audit",
            "available": True,
            "product": product,
            "pin": pin,
            "pins": used_pins,
            "period": "development",
            "generated_at": generated_at,
            "start_day": days[0],
            "end_day": days[-1],
            "active_days": len(days),
            "sampled_rows": sampled_rows,
            "sample_seconds": sample_seconds,
            "redundancy_threshold": threshold,
            "has_screen": screen_meta is not None,
            "screen": screen_meta,
            "skipped_peers": skipped_peers,
            "summary": {
                "total_features": len(features_out),
                **status_counts,
                "redundant": sum(1 for e in features_out.values() if e["redundant"]),
                "cluster_count": len(cluster_ids),
                "screen_passed": sum(1 for e in features_out.values() if e["passed"] is True),
            },
            "features": features_out,
        }

        target = out_dir / f"{product}-{pin[:PIN_PREFIX_LEN]}.json"
        _atomic_write_json(target, report)
        pointer = {
            "product": product,
            "pin": pin,
            "file": target.name,
            "generated_at": generated_at,
        }
        _atomic_write_json(out_dir / f"{product}-latest.json", pointer)

        reports[product] = report
        files[product] = str(target)

    return {
        "kind": "second_audit_batch",
        "period": "development",
        "output_dir": str(out_dir),
        "products": reports,
        "files": files,
    }


def _read_matching_audit(path: Path, product: str, pin: str) -> dict | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if (
        isinstance(data, dict)
        and data.get("product") == product
        and data.get("pin") == pin
        and isinstance(data.get("features"), dict)
    ):
        return {**data, "available": True}
    return None


def load_audit(product: str, pin: str, *, output_dir=AUDIT_DIR) -> dict:
    """Load the pin-matched audit JSON, or return an unavailable fallback gracefully."""
    _validate_product_and_pin(product, pin)
    out_dir = Path(output_dir)
    if out_dir.is_dir():
        primary = out_dir / f"{product}-{pin[:PIN_PREFIX_LEN]}.json"
        matched = _read_matching_audit(primary, product, pin)
        if matched is not None:
            return matched
        latest_name = f"{product}-latest.json"
        for candidate in sorted(out_dir.glob(f"{product}-*.json")):
            if candidate.name == latest_name or candidate == primary:
                continue
            matched = _read_matching_audit(candidate, product, pin)
            if matched is not None:
                return matched
    return {
        "available": False,
        "product": product,
        "pin": pin,
        "features": {},
    }


def audit_route(query: dict, *, root=None, output_dir=None) -> dict:
    """Resolve the pinned revision for ``product`` and return ``load_audit(...)``."""
    store_root = second_data.STORE if root is None else Path(root)
    audit_dir = AUDIT_DIR if output_dir is None else Path(output_dir)
    product = query["product"][0]
    if "pins" in query:
        pins = json.loads(query["pins"][0])
        if not isinstance(pins, dict):
            raise ValueError("pins must be a JSON object")
    else:
        pins = second_data.revisions(store_root)
    if product not in pins:
        raise ValueError(f"Unknown product pin: {product}")
    pin = pins[product]
    second_data.manifest(store_root, product, pin)
    return load_audit(product, pin, output_dir=audit_dir)
