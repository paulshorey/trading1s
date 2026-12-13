"""UTC timestamp parsing/formatting, Explorer URL codecs, and dataset pin helpers."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import numpy as np

from .second_data import LEVELS, revisions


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
    pins: dict[str, str] | None = None,
    origin: str = "",
) -> str:
    """Build a reproducible `/signals/#...` URL matching the frontend `useLocation` format."""
    query: dict[str, str] = {
        "p": product,
        "a": str(int(start)),
        "b": str(int(end)),
    }
    if pins:
        query["pins"] = json.dumps(pins, separators=(",", ":"), sort_keys=True)
    if columns is not None:
        query["c"] = ",".join(columns)
    if candle:
        query["candle"] = candle
    if step and step > 0:
        query["s"] = str(int(step))
    if at is not None:
        query["at"] = str(int(at))
    if where:
        query["w"] = where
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
