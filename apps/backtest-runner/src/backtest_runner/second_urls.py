"""UTC timestamp parsing/formatting, Explorer URL codecs, and dataset pin helpers."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import numpy as np
from strategy_core import fast_pivots

from .second_data import LEVELS, revisions

PIVOT_FRAMES = (1, 15, 60)
PIVOT_SENSITIVITIES = fast_pivots.SENSITIVITIES
DERIVED_PIVOT_SERIES = ("rsi_60", "mom_60")
MAX_SELECTED_COLUMNS = 24
_PRODUCT_RE = re.compile(r"^[A-Z0-9]{1,8}$")
_REVISION_RE = re.compile(r"^[a-f0-9]{64}$")
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def parse_pivot_frame(value: int | str | None) -> int | None:
    """Validate and normalize an optional pivot overlay timeframe (`1`, `15`, or `60`)."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("Pivot overlay frame must be 1, 15, or 60")
    try:
        frame = int(value)
    except (TypeError, ValueError) as err:
        raise ValueError("Pivot overlay frame must be 1, 15, or 60") from err
    if frame == 0:
        return None
    if frame not in PIVOT_FRAMES:
        raise ValueError("Pivot overlay frame must be 1, 15, or 60")
    return frame


def parse_pivot_sensitivity(value: float | int | str | None) -> float | None:
    """Validate and normalize an optional pivot sensitivity (0.25, 0.35, 0.5, 0.75, 1.0)."""
    if value is None or value == "":
        return None
    return fast_pivots.validate_sensitivity(value)


def parse_derived_pivots(value: str | None) -> str | None:
    """Validate and normalize an optional raw derived pivot series (`rsi_60` or `mom_60`)."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Derived pivot series must be 'rsi_60' or 'mom_60'")
    cleaned = value.strip()
    if not cleaned:
        return None
    if cleaned not in DERIVED_PIVOT_SERIES:
        raise ValueError("Derived pivot series must be 'rsi_60' or 'mom_60'")
    return cleaned


def normalize_selected_columns(
    columns: list[str] | tuple[str, ...],
    derived_pivots: str | None,
    *,
    available_features: set[str] | dict[str, object] | None = None,
    allow_unavailable_derived: bool = False,
) -> list[str]:
    """Deduplicate columns, include active `derived_pivots`, and enforce the 24-input cap."""
    cols = list(dict.fromkeys(str(c).strip() for c in columns if str(c).strip()))
    if derived_pivots is not None:
        if available_features is not None and derived_pivots not in available_features:
            if not allow_unavailable_derived:
                raise ValueError(f"Unknown inputs: [{derived_pivots!r}]")
        elif derived_pivots not in cols:
            cols.append(derived_pivots)
    if len(cols) > MAX_SELECTED_COLUMNS:
        raise ValueError(f"Select at most {MAX_SELECTED_COLUMNS} inputs at once")
    return cols


def parse_run_id(value: str | None) -> str | None:
    """Validate and normalize an optional replay run identifier."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Invalid replay run id")
    cleaned = value.strip()
    if not cleaned:
        return None
    if not RUN_ID_RE.fullmatch(cleaned):
        raise ValueError("Invalid replay run id")
    return cleaned


def fmt_utc(ts: int | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(int(ts), UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def parse_utc(value: int | float | str) -> int:
    """Parse Unix UTC seconds or an ISO-8601 / 'YYYY-MM-DD HH:MM:SS[ UTC]' timestamp."""
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, float):
        if not np.isfinite(value):
            raise ValueError("Timestamp must be finite")
        return int(value)
    raw = str(value).strip()
    if not raw:
        raise ValueError("Empty timestamp")
    if re.fullmatch(r"-?\d+", raw):
        return int(raw)
    cleaned = raw
    if cleaned.endswith(" UTC"):
        cleaned = cleaned[:-4].strip() + "+00:00"
    elif cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", cleaned):
        cleaned = cleaned + "T00:00:00+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError as err:
        raise ValueError(f"Unrecognized UTC timestamp: {value!r}") from err
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return int(dt.timestamp())


def parse_explorer_url(url: str) -> dict:
    """Extract product, UTC range, inputs, candle mode, step, cursor, where, and pins from a URL."""
    raw = url.strip()
    parsed = urlparse(raw)
    fragment = parsed.fragment
    if not fragment:
        if raw.startswith("#"):
            fragment = raw[1:]
        elif parsed.query and any(k in parsed.query for k in ("p=", "a=", "b=")):
            fragment = parsed.query
        elif "=" in raw and "://" not in raw:
            fragment = raw
    params = parse_qs(fragment, keep_blank_values=True)

    def one(key: str) -> str | None:
        values = params.get(key)
        if not values:
            return None
        val = values[0]
        return val if val != "" else None

    product = one("p")
    if not product:
        raise ValueError("Explorer URL is missing product parameter `p`")
    start_raw, end_raw = one("a"), one("b")
    start = parse_utc(start_raw) if start_raw is not None else None
    end = parse_utc(end_raw) if end_raw is not None else None
    at_raw = one("at")
    at = parse_utc(at_raw) if at_raw is not None else None
    step_raw = one("s")
    step = int(step_raw) if step_raw is not None and int(step_raw) > 0 else None
    candle = one("candle") or "1m"
    if "c" in params:
        cols_raw = params["c"][0]
        columns: list[str] | None = list(
            dict.fromkeys(c.strip() for c in cols_raw.split(",") if c.strip())
        )
    else:
        columns = None
    where = one("w")
    pv_raw = one("pv")
    pivots = int(pv_raw) if pv_raw in ("1", "15", "60") else None
    pvs_raw = one("pvs")
    try:
        pivot_sensitivity = parse_pivot_sensitivity(pvs_raw)
    except ValueError:
        pivot_sensitivity = None
    dpv_raw = one("dpv")
    derived_pivots = dpv_raw if dpv_raw in DERIVED_PIVOT_SERIES else None
    run_raw = one("run")
    run = run_raw if run_raw and RUN_ID_RE.fullmatch(run_raw) else None
    pins_raw = one("pins")
    pins = json.loads(pins_raw) if pins_raw else None
    return dict(
        product=product,
        start=start,
        end=end,
        at=at,
        step=step,
        candle=candle,
        columns=columns,
        where=where,
        pivots=pivots,
        pivot_sensitivity=pivot_sensitivity,
        derived_pivots=derived_pivots,
        run=run,
        pins=pins,
    )


def build_explorer_url(
    *,
    product: str,
    start: int,
    end: int,
    columns: list[str] | tuple[str, ...] | None = None,
    candle: str = "1m",
    step: int | None = None,
    at: int | None = None,
    where: str | None = None,
    pivots: int | None = None,
    pivot_sensitivity: float | int | str | None = None,
    derived_pivots: str | None = None,
    run: str | None = None,
    pins: dict[str, str] | None = None,
    origin: str = "",
) -> str:
    """Build a reproducible `/signals/#...` URL matching the frontend `useLocation` format."""
    pv_val = parse_pivot_frame(pivots)
    pvs_val = parse_pivot_sensitivity(pivot_sensitivity)
    dpv_val = parse_derived_pivots(derived_pivots)
    run_val = parse_run_id(run)
    query: dict[str, str] = {
        "p": product,
        "a": str(int(start)),
        "b": str(int(end)),
    }
    if pins:
        query["pins"] = json.dumps(pins, separators=(",", ":"), sort_keys=True)
    if columns is not None:
        norm_cols = normalize_selected_columns(columns, dpv_val)
        query["c"] = ",".join(norm_cols)
    if candle:
        query["candle"] = candle
    if step and step > 0:
        query["s"] = str(int(step))
    if at is not None:
        query["at"] = str(int(at))
    if where:
        query["w"] = where
    if pv_val is not None:
        query["pv"] = str(pv_val)
    if pvs_val is not None and pvs_val != 1.0:
        query["pvs"] = f"{pvs_val:g}"
    if dpv_val is not None:
        query["dpv"] = dpv_val
    if run_val is not None:
        query["run"] = run_val
    return f"{origin}/signals/#{urlencode(query)}"


def _choose_step(span: int, max_rows: int) -> int:
    target = max(1, span // max(1, max_rows))
    for level in LEVELS:
        if level >= target:
            return level
    return LEVELS[-1]


def _pick_pins(root: Path, product: str, pins: dict[str, str] | None) -> dict[str, str]:
    resolved = dict(pins) if pins is not None else revisions(root)
    if product not in resolved:
        raise ValueError(f"No published one-second dataset for product {product!r}")
    return resolved


def _subset_pins(pins: dict[str, str], product: str, columns: list[str]) -> dict[str, str]:
    needed = {product}
    for col in columns:
        if col.startswith("peer_"):
            parts = col.split("_", 2)
            if len(parts) == 3 and parts[1] in pins:
                needed.add(parts[1])
    return {k: pins[k] for k in sorted(needed) if k in pins}


def _select_pins(
    pins: dict[str, str],
    product: str,
    columns: list[str],
    *,
    preserve_all: bool = False,
) -> dict[str, str]:
    """Select canonical dataset pins deterministically from the request.

    Ordinary links subset to `product` plus peer products referenced by `columns`.
    When a replay `run` is active (`preserve_all=True`), preserve all submitted
    timeline pins deterministically so links and lost-response retries never
    depend on external replay ledger availability.
    """
    if not preserve_all:
        return _subset_pins(pins, product, columns)
    out: dict[str, str] = {}
    for key in sorted(pins):
        rev = pins[key]
        if (
            not isinstance(key, str)
            or not _PRODUCT_RE.fullmatch(key)
            or not isinstance(rev, str)
            or not _REVISION_RE.fullmatch(rev)
        ):
            raise ValueError("Invalid dataset pins")
        out[key] = rev
    return out


def _clean_float(value) -> float | None:
    if value is None:
        return None
    val = float(value)
    return round(val, 6) if np.isfinite(val) else None


def _price_digits(tick_size: float | None) -> int:
    """Choose decimal places sufficient to represent the product's tick grid (e.g. 6J 0.0000005)."""
    if tick_size is None or tick_size <= 0 or not np.isfinite(tick_size):
        return 6
    text = f"{tick_size:.9f}".rstrip("0")
    frac = text.split(".", 1)[1] if "." in text else ""
    return max(6, len(frac))


def _fmt_num(val: float | int | None, digits: int = 4) -> str:
    if val is None:
        return "—"
    if isinstance(val, int):
        return str(val)
    if abs(val - round(val)) < 1e-12 and abs(val) < 1e12:
        return str(round(val))
    return f"{val:.{digits}f}".rstrip("0").rstrip(".")
