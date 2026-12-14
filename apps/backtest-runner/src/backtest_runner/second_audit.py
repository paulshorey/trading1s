"""Development-period input health, redundancy clustering, and screen-metric audit builder."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Mapping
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
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a valid YYYY-MM-DD date string, got {value!r}")
    raw = value.strip()
    try:
        parsed = date.fromisoformat(raw)
    except ValueError:
        raise ValueError(f"{label} must be a valid YYYY-MM-DD date, got {value!r}") from None
    if parsed.isoformat() != raw:
        raise ValueError(f"{label} must be formatted as YYYY-MM-DD, got {value!r}")
    return parsed


def _validate_development_bounds(start_val, end_val, label: str) -> tuple[date, date]:
    if start_val is None or end_val is None:
        raise ValueError(f"{label} must specify both start and end YYYY-MM-DD dates")
    start_d = _parse_iso_bound(start_val, f"{label} start")
    end_d = _parse_iso_bound(end_val, f"{label} end")
    return periods.research_dates("development", start_d, end_d)


def _validate_positive_int(value, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)) or int(value) <= 0:
        raise ValueError(f"{label} must be a positive integer")
    return int(value)


def _validate_product_and_pin(product: str, pin: str) -> None:
    if not isinstance(product, str) or not _PRODUCT_RE.fullmatch(product):
        raise ValueError(f"Invalid product: {product!r}")
    if not isinstance(pin, str) or not _PIN_RE.fullmatch(pin):
        raise ValueError(f"Invalid dataset revision pin: {pin!r}")


def _valid_pin_map(value) -> dict[str, str] | None:
    if not isinstance(value, dict) or not value:
        return None
    out: dict[str, str] = {}
    for prod, pin in value.items():
        try:
            _validate_product_and_pin(prod, pin)
        except ValueError:
            return None
        out[prod] = pin
    return dict(sorted(out.items()))


def _pins_match(required_pins: Mapping[str, str], requested_pins: Mapping[str, object]) -> bool:
    return all(
        isinstance(requested_pins.get(prod), str) and requested_pins.get(prod) == pin
        for prod, pin in required_pins.items()
    )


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
    """Select all delivery-local, calendar clock, and pin-available peer features.

    Genuinely unpinned peers are skipped cleanly. When a peer pin is supplied in
    ``resolved_pins``, its manifest and fingerprint must verify; only an intact manifest
    that does not define the requested feature column is skipped.
    """
    audited: list[str] = []
    skipped_peers: list[str] = []
    used_pins = {dataset.product: resolved_pins[dataset.product]}
    peer_features_cache: dict[str, set[str]] = {}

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
            _validate_product_and_pin(peer, resolved_pins[peer])
            peer_spec = second_data.manifest(root, peer, resolved_pins[peer])
            peer_features_cache[peer] = set(peer_spec["features"].keys())
            used_pins[peer] = resolved_pins[peer]
        if key not in peer_features_cache[peer]:
            skipped_peers.append(name)
            continue
        audited.append(name)

    return audited, skipped_peers, dict(sorted(used_pins.items()))


def _screen_report_digest(data: dict) -> str:
    payload = json.dumps(data, sort_keys=True, allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _load_screen_report(
    screen_path: Path,
) -> tuple[dict, str, dict[tuple[str, int], dict], dict[str, list[dict]]]:
    path = Path(screen_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Invalid second-screen JSON report: {path}")
    kind = data.get("kind")
    if kind != "second_screen":
        raise ValueError(f"Screen report kind must be 'second_screen', got {kind!r}")
    period = data.get("period")
    if period != "development":
        raise ValueError(f"Screen report period must be 'development', got {period!r}")
    if not isinstance(data.get("rows"), list):
        raise ValueError(f"Invalid second-screen JSON report (missing rows list): {path}")

    _validate_development_bounds(data.get("start"), data.get("end"), "screen report")

    raw_products = data.get("products")
    if (
        not isinstance(raw_products, list)
        or not raw_products
        or not all(isinstance(p, str) and _PRODUCT_RE.fullmatch(p) for p in raw_products)
    ):
        raise ValueError(f"Screen report must declare a non-empty valid products list: {path}")
    screen_pins = _valid_pin_map(data.get("pins"))
    if screen_pins is None:
        raise ValueError(f"Screen report must declare a valid non-empty pins map: {path}")
    missing_pins = [p for p in raw_products if p not in screen_pins]
    if missing_pins:
        raise ValueError(f"Screen report pins missing declared products: {missing_pins}")

    report_digest = _screen_report_digest(data)

    by_feat_h: dict[tuple[str, int], dict] = {}
    by_feat: dict[str, list[dict]] = {}
    for row in data["rows"]:
        if not isinstance(row, dict):
            continue
        feat = row.get("feature")
        horizon = row.get("horizon_seconds")
        if (
            not isinstance(feat, str)
            or isinstance(horizon, bool)
            or not isinstance(horizon, int)
            or horizon <= 0
        ):
            continue
        by_feat_h[(feat, horizon)] = row
        by_feat.setdefault(feat, []).append(row)
    return data, report_digest, by_feat_h, by_feat


def _horizon_screen_entry(row: dict, product: str) -> dict:
    ic = _finite_round(row.get("ic"), 6)
    t_stat = _finite_round(row.get("t_stat"), 4)
    passed = bool(row.get("passed"))
    agree = None
    product_ic = None
    products_map = row.get("products")
    if isinstance(products_map, dict):
        product_ic = _finite_round(products_map.get(product), 6)
        raw_ic = row.get("ic")
        if raw_ic is not None and np.isfinite(raw_ic) and float(raw_ic) != 0.0:
            pooled_prods = row.get("pooled_products") or list(products_map.keys())
            pool_ics = [
                float(products_map[p])
                for p in pooled_prods
                if p in products_map
                and products_map[p] is not None
                and np.isfinite(products_map[p])
            ]
            denom = int(row.get("requested_products") or len(products_map))
            if denom > 0 and pool_ics:
                sign = 1 if float(raw_ic) > 0 else -1
                same_sign = sum(1 for v in pool_ics if v != 0.0 and (1 if v > 0 else -1) == sign)
                agree = f"{same_sign}/{denom}"
    return {
        "horizon_seconds": int(row["horizon_seconds"]),
        "ic": ic,
        "t_stat": t_stat,
        "passed": passed,
        "agree": agree,
        "product_ic": product_ic,
    }


def _merge_screen_metrics(
    feature_name: str,
    product: str,
    by_feat_h: dict[tuple[str, int], dict] | None,
    by_feat: dict[str, list[dict]] | None,
) -> dict:
    empty = {
        "ic_300": None,
        "t_300": None,
        "passed_300": None,
        "ic_900": None,
        "t_900": None,
        "passed_900": None,
        "ic_3600": None,
        "t_3600": None,
        "passed_3600": None,
        "agree_3600": None,
        "passed": None,
        "passed_horizons": [],
        "product_ic_3600": None,
        "screen_horizons": {},
    }
    if not by_feat_h or not by_feat:
        return empty
    feat_rows = by_feat.get(feature_name)
    if not feat_rows:
        return empty

    out = dict(empty)
    sorted_horizons = sorted({int(r["horizon_seconds"]) for r in feat_rows})
    horizons_map: dict[str, dict] = {}
    for horizon in sorted_horizons:
        row = by_feat_h.get((feature_name, horizon))
        if row is None:
            continue
        horizons_map[str(horizon)] = _horizon_screen_entry(row, product)

    out["screen_horizons"] = horizons_map
    passed_horizons = [
        h for h in sorted_horizons if str(h) in horizons_map and horizons_map[str(h)]["passed"]
    ]
    out["passed_horizons"] = passed_horizons
    out["passed"] = bool(passed_horizons)

    for horizon in (300, 900, 3600):
        entry = horizons_map.get(str(horizon))
        if entry is None:
            continue
        out[f"ic_{horizon}"] = entry["ic"]
        out[f"t_{horizon}"] = entry["t_stat"]
        out[f"passed_{horizon}"] = entry["passed"]

    entry_3600 = horizons_map.get("3600")
    if entry_3600 is not None:
        out["agree_3600"] = entry_3600["agree"]
        out["product_ic_3600"] = entry_3600["product_ic"]
    return out


def _validate_screen_for_products(
    product_list: list[str],
    resolved_pins: Mapping[str, str],
    screen_data: dict,
) -> dict[str, str]:
    screen_products = set(screen_data["products"])
    screen_pins = _valid_pin_map(screen_data["pins"])
    assert screen_pins is not None
    for product in product_list:
        if product not in screen_products:
            raise ValueError(
                f"Screen report products {screen_data['products']} do not include {product!r}"
            )
        if screen_pins.get(product) != resolved_pins.get(product):
            raise ValueError(
                f"Screen report pin for {product} ({screen_pins.get(product)!r}) "
                f"does not match audit pin ({resolved_pins.get(product)!r})"
            )
    for dep_prod, dep_pin in screen_pins.items():
        if resolved_pins.get(dep_prod) != dep_pin:
            raise ValueError(
                f"Screen report dependency pin for {dep_prod} ({dep_pin!r}) "
                f"does not match resolved pin ({resolved_pins.get(dep_prod)!r})"
            )
    return screen_pins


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

    # Validate explicit date bounds up-front before touching datasets or writing files.
    periods.research_dates(
        "development",
        _parse_iso_bound(start_day, "start_day"),
        _parse_iso_bound(end_day, "end_day"),
    )

    resolved_pins = dict(pins) if pins is not None else second_data.revisions(store_root)
    for product in product_list:
        if product not in resolved_pins:
            raise ValueError(f"No dataset pin available for product {product}")
        _validate_product_and_pin(product, resolved_pins[product])

    screen_data = screen_digest = by_feat_h = by_feat = None
    screen_pins: dict[str, str] = {}
    if screen_path is not None:
        screen_data, screen_digest, by_feat_h, by_feat = _load_screen_report(Path(screen_path))
        screen_pins = _validate_screen_for_products(product_list, resolved_pins, screen_data)

    reports: dict[str, dict] = {}
    files: dict[str, str] = {}

    for product in product_list:
        pin = resolved_pins[product]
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

        if sampled_rows == 0:
            raise ValueError(
                f"No eligible development rows survived sampling for {product} "
                f"({len(days)} active days, sample_seconds={sample_seconds}); "
                "widen the date range or use a smaller --sample-seconds"
            )

        # Pop each feature's chunk list during concatenation to avoid retaining both copies.
        values_by_name: dict[str, np.ndarray] = {}
        for name in audited_features:
            parts = buffers.pop(name)
            values_by_name[name] = np.concatenate(parts)

        health = feature_audit.summarize_feature_health(values_by_name)
        redundancy = feature_audit.find_redundancy_clusters(values_by_name, threshold=threshold)
        del values_by_name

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
            screen_meta = {
                "path": str(Path(screen_path)),
                "period": "development",
                "products": list(screen_data["products"]),
                "pins": dict(screen_pins),
                "horizons": screen_data.get("horizons"),
                "start": screen_data["start"],
                "end": screen_data["end"],
                "sample_seconds": screen_data.get("sample_seconds"),
                "common_rows": screen_data.get("common_rows"),
                "min_rows": screen_data.get("min_rows"),
                "resamples": screen_data.get("resamples"),
                "seed": screen_data.get("seed"),
                "units": screen_data.get("units"),
                "request": screen_data.get("request"),
                "provenance": screen_data.get("provenance"),
                "report_sha256": screen_digest,
                "pin_match": True,
            }

        required_pins = dict(sorted({**used_pins, **screen_pins}.items()))
        generated_at = datetime.now(UTC).isoformat(timespec="seconds")
        report = {
            "kind": "second_audit",
            "available": True,
            "product": product,
            "pin": pin,
            "pins": required_pins,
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

        reports[product] = report

    for product, report in reports.items():
        target = out_dir / f"{product}-{report['pin'][:PIN_PREFIX_LEN]}.json"
        _atomic_write_json(target, report)
        files[product] = str(target)

    return {
        "kind": "second_audit_batch",
        "period": "development",
        "output_dir": str(out_dir),
        "products": reports,
        "files": files,
    }


def _read_matching_audit(
    path: Path, product: str, pin: str, expected_pins: Mapping[str, object]
) -> dict | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    if (
        data.get("kind") != "second_audit"
        or data.get("period") != "development"
        or data.get("product") != product
        or data.get("pin") != pin
        or not isinstance(data.get("features"), dict)
    ):
        return None

    sampled_rows = data.get("sampled_rows")
    if isinstance(sampled_rows, bool) or not isinstance(sampled_rows, int) or sampled_rows <= 0:
        return None

    try:
        _validate_development_bounds(data.get("start_day"), data.get("end_day"), "audit")
    except ValueError:
        return None

    report_pins = _valid_pin_map(data.get("pins"))
    if (
        report_pins is None
        or report_pins.get(product) != pin
        or not _pins_match(report_pins, expected_pins)
    ):
        return None

    raw_skipped = data.get("skipped_peers")
    if raw_skipped is not None:
        if not isinstance(raw_skipped, list) or not all(isinstance(s, str) for s in raw_skipped):
            return None
        for skipped_name in raw_skipped:
            if not skipped_name.startswith("peer_"):
                continue
            parts = skipped_name.split("_", 2)
            if len(parts) != 3:
                continue
            _, peer, _ = parts
            if peer not in report_pins and peer in expected_pins:
                return None

    if data.get("has_screen") or data.get("screen") is not None:
        screen = data.get("screen")
        if not isinstance(screen, dict) or screen.get("period") != "development":
            return None
        try:
            _validate_development_bounds(screen.get("start"), screen.get("end"), "audit screen")
        except ValueError:
            return None
        screen_products = screen.get("products")
        if (
            not isinstance(screen_products, list)
            or not screen_products
            or product not in screen_products
            or not all(isinstance(p, str) and _PRODUCT_RE.fullmatch(p) for p in screen_products)
        ):
            return None
        screen_pins = _valid_pin_map(screen.get("pins"))
        if (
            screen_pins is None
            or any(p not in screen_pins for p in screen_products)
            or screen_pins.get(product) != pin
            or not _pins_match(screen_pins, expected_pins)
        ):
            return None

    return {**data, "available": True}


def load_audit(
    product: str,
    pin: str,
    *,
    pins: Mapping[str, object] | None = None,
    output_dir=AUDIT_DIR,
) -> dict:
    """Load the pin-matched development audit JSON, or return an unavailable fallback."""
    _validate_product_and_pin(product, pin)
    if pins is not None:
        if not isinstance(pins, Mapping):
            raise ValueError("pins must be a mapping")
        if product in pins and pins[product] != pin:
            raise ValueError(f"Requested pin for {product} does not match pins[{product!r}]")
        expected_pins: dict[str, object] = {**dict(pins), product: pin}
    else:
        expected_pins = {product: pin}

    out_dir = Path(output_dir)
    if out_dir.is_dir():
        primary = out_dir / f"{product}-{pin[:PIN_PREFIX_LEN]}.json"
        matched = _read_matching_audit(primary, product, pin, expected_pins)
        if matched is not None:
            return matched
        legacy_latest = f"{product}-latest.json"
        for candidate in sorted(out_dir.glob(f"{product}-*.json")):
            if candidate.name == legacy_latest or candidate == primary:
                continue
            matched = _read_matching_audit(candidate, product, pin, expected_pins)
            if matched is not None:
                return matched
    return {
        "available": False,
        "product": product,
        "pin": pin,
        "features": {},
    }


def audit_route(query: dict, *, root=None, output_dir=None) -> dict:
    """Resolve the pinned snapshot for ``product`` and return ``load_audit(...)``."""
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
    return load_audit(product, pin, pins=pins, output_dir=audit_dir)
