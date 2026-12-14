"""Cached window-level causal fast price and raw derivative pivot service."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
from strategy_core import fast_pivots
from strategy_core.market import SECOND

from .decision_view import session_clock
from .second_data import Dataset

PIVOT_SERIES = ("price", "rsi", "rsi_60", "mom_60")
DERIVED_SERIES = ("rsi_60", "mom_60")
WARMUP_DAYS = 2
MAX_TREND_BUCKETS = 1200

_DERIVED_CONFIG: dict[str, tuple[int, float]] = {
    "rsi_60": (900, 0.5),
    "mom_60": (900, 0.05),
}


@dataclass(frozen=True)
class _RunEntry:
    run: fast_pivots.CachedPivotRun | None
    day_ends: np.ndarray
    days: tuple[str, ...]
    symbols: tuple[str | None, ...]

    def locate(self, ts_ns: int) -> tuple[str, str | None]:
        idx = int(np.searchsorted(self.day_ends, int(ts_ns), side="left"))
        if idx >= len(self.days):
            idx = len(self.days) - 1
        return self.days[idx], self.symbols[idx]


def _clean_num(val: float) -> float | None:
    f = float(val)
    return round(f, 6) if np.isfinite(f) else None


def _downsample_trend(
    t_ns: np.ndarray, vals: np.ndarray, max_buckets: int = MAX_TREND_BUCKETS
) -> dict[str, list]:
    """Causally sample per-second trend values to at most `max_buckets` points."""
    m = len(t_ns)
    if m == 0:
        return {"t": [], "v": []}
    if m <= max_buckets:
        t_sel = t_ns // SECOND
        v_sel = vals
    else:
        # Take the final second of each stride bucket (and always preserve the exact last second).
        stride = (m + max_buckets - 2) // (max_buckets - 1)
        idx = np.arange(stride - 1, m, stride, dtype=np.int64)
        if len(idx) == 0 or idx[-1] != m - 1:
            idx = np.append(idx, m - 1)
        t_sel = t_ns[idx] // SECOND
        v_sel = vals[idx]
    return {
        "t": t_sel.tolist(),
        "v": [int(x) if np.isfinite(x) else None for x in v_sel],
    }


@lru_cache(maxsize=32)
def _compute_delivery_run(
    root_str: str,
    product: str,
    pin: str,
    start_day: str,
    end_day: str,
    frame: int,
    series: str,
    sensitivity: float,
) -> _RunEntry:
    dataset = Dataset(Path(root_str), product, {product: pin})
    all_days = sorted(dataset.spec["days"].items())
    selected: list[tuple[str, dict]] = [
        (day, meta) for day, meta in all_days if start_day <= day <= end_day
    ]
    if not selected:
        return _RunEntry(None, np.empty(0, np.int64), (), ())

    ends_parts: list[np.ndarray] = []
    raw_parts: list[np.ndarray] = []
    val_parts: list[np.ndarray] = []
    day_ends: list[int] = []
    days: list[str] = []
    symbols: list[str | None] = []
    feature_name = None if series == "price" else (f"rsi_{frame}" if series == "rsi" else series)
    required = [feature_name] if feature_name is not None else []
    tick = int(selected[0][1]["tick"])

    for day, meta in selected:
        rec = dataset.day(day, required)
        if len(rec.ends) == 0:
            continue
        ends_parts.append(rec.ends)
        if feature_name is None:
            raw_parts.append(rec.raw)
        else:
            vals = rec.values[feature_name].astype(np.float64, copy=True)
            vals[~rec.eligible] = np.nan
            val_parts.append(vals)
        day_ends.append(int(rec.ends[-1]))
        days.append(day)
        symbols.append(meta.get("symbol"))

    if not ends_parts:
        return _RunEntry(None, np.empty(0, np.int64), (), ())

    all_ends = np.concatenate(ends_parts)
    if feature_name is None:
        all_raw = np.concatenate(raw_parts)
        cached = fast_pivots.detect_price_pivots_cached(
            all_ends,
            all_raw,
            tick,
            frame,
            sensitivity=sensitivity,
            use_wicks=True,
        )
    else:
        all_vals = np.concatenate(val_parts)
        if series in _DERIVED_CONFIG:
            scale_window, min_floor = _DERIVED_CONFIG[series]
        else:
            scale_window, min_floor = int(frame) * 60, 0.5
        cached = fast_pivots.detect_series_pivots_cached(
            all_ends,
            all_vals,
            sensitivity=sensitivity,
            scale_window=scale_window,
            min_floor=min_floor,
        )
    return _RunEntry(
        run=cached,
        day_ends=np.asarray(day_ends, dtype=np.int64),
        days=tuple(days),
        symbols=tuple(symbols),
    )


def clear_cache() -> None:
    """Clear the bounded delivery-run pivot cache (intended for tests)."""
    _compute_delivery_run.cache_clear()


def _is_active_delivery_day(meta: dict) -> bool:
    return (
        meta.get("status") == "active"
        and bool(meta.get("symbol"))
        and bool(meta.get("delivery"))
        and int(meta.get("tick") or 0) > 0
    )


def window_pivots(
    dataset: Dataset,
    start: int,
    end: int,
    *,
    frame: int = 15,
    series: str = "price",
    sensitivity: float = 1.0,
    limit: int = 600,
) -> dict:
    """Return causal confirmed pivots, provisional state, and trend over `(start, end]`."""
    if end <= start:
        raise ValueError("Invalid pivot range")
    if frame not in (1, 15, 60):
        raise ValueError("Choose frame 1, 15, or 60")
    if series not in PIVOT_SERIES:
        raise ValueError("Choose price, rsi, rsi_60, or mom_60 series")
    sens = fast_pivots.validate_sensitivity(sensitivity)
    if limit < 1:
        raise ValueError("Invalid pivot limit")

    # Preserve the fast precomputed sidecar path for standard 1.0x price/RSI pivots.
    if series in ("price", "rsi") and sens == 1.0:
        out = dataset.pivots(start, end, frame, series=series, limit=limit)
        out["sensitivity"] = 1.0
        out["source"] = "sidecar"
        out["provisional"] = None
        out["trend"] = None
        return out

    feature_name = None if series == "price" else (f"rsi_{frame}" if series == "rsi" else series)
    if feature_name is not None and feature_name not in dataset.spec["features"]:
        return dict(
            product=dataset.product,
            frame=int(frame),
            series=series,
            start=int(start),
            end=int(end),
            available=False,
            total=0,
            truncated=False,
            pivots=[],
            provisional=None,
            trend=None,
            sensitivity=sens,
            source="computed",
            pins=dataset.pins,
        )

    start_ns = int(start) * SECOND
    end_ns = int(end) * SECOND
    all_days = sorted(dataset.spec["days"].items())

    overlap_indices: list[int] = [
        idx
        for idx, (_, meta) in enumerate(all_days)
        if not (meta["segments"][0][0] >= end_ns or meta["segments"][-1][1] <= start_ns)
    ]
    if not overlap_indices:
        return dict(
            product=dataset.product,
            frame=int(frame),
            series=series,
            start=int(start),
            end=int(end),
            available=True,
            total=0,
            truncated=False,
            pivots=[],
            provisional=None,
            trend={"t": [], "v": []},
            sensitivity=sens,
            source="computed",
            pins=dataset.pins,
        )

    # Group overlapping active days into maximal contiguous same-delivery runs.
    # Each run loads up to `WARMUP_DAYS` immediately preceding active days of the exact
    # same delivery and tick size, stopping cleanly at any roll exclusion or abstention.
    runs_spec: list[
        tuple[int, int, int]
    ] = []  # (warmup_start_idx, overlap_first_idx, overlap_last_idx)
    day_to_run: dict[int, int] = {}
    pos = 0
    while pos < len(overlap_indices):
        idx = overlap_indices[pos]
        _, meta = all_days[idx]
        if not _is_active_delivery_day(meta):
            pos += 1
            continue
        delivery = meta["delivery"]
        tick = int(meta["tick"])
        first_idx = idx
        last_idx = idx
        pos += 1
        while pos < len(overlap_indices):
            nxt = overlap_indices[pos]
            _, nxt_meta = all_days[nxt]
            if (
                nxt == last_idx + 1
                and _is_active_delivery_day(nxt_meta)
                and nxt_meta["delivery"] == delivery
                and int(nxt_meta["tick"]) == tick
            ):
                last_idx = nxt
                pos += 1
            else:
                break
        warm_idx = first_idx
        steps = 0
        while steps < WARMUP_DAYS and warm_idx > 0:
            prev_idx = warm_idx - 1
            _, prev_meta = all_days[prev_idx]
            if (
                _is_active_delivery_day(prev_meta)
                and prev_meta["delivery"] == delivery
                and int(prev_meta["tick"]) == tick
            ):
                warm_idx = prev_idx
                steps += 1
            else:
                break
        run_id = len(runs_spec)
        runs_spec.append((warm_idx, first_idx, last_idx))
        for k in range(first_idx, last_idx + 1):
            day_to_run[k] = run_id

    pin = dataset.pins[dataset.product]
    root_str = str(dataset.root)
    entries: list[_RunEntry] = [
        _compute_delivery_run(
            root_str,
            dataset.product,
            pin,
            all_days[warm_idx][0],
            all_days[last_idx][0],
            int(frame),
            series,
            sens,
        )
        for warm_idx, _, last_idx in runs_spec
    ]

    items: list[dict] = []
    for entry in entries:
        if entry.run is None:
            continue
        for p in entry.run.result.pivots:
            if not (start_ns < p.confirmed_ns <= end_ns):
                continue
            day, symbol = entry.locate(p.confirmed_ns)
            items.append(
                dict(
                    side=p.side,
                    day=day,
                    symbol=symbol,
                    extreme_t=int(p.extreme_ns // SECOND),
                    confirmed_t=int(p.confirmed_ns // SECOND),
                    level=_clean_num(p.level),
                    threshold=_clean_num(p.threshold),
                    classification=p.classification,
                )
            )
    items.sort(key=lambda p: (p["confirmed_t"], p["extreme_t"], p["side"]))
    total = len(items)
    truncated = total > limit
    if truncated:
        items = items[:limit]

    # Build chronological trend arrays across `(start_ns, end_ns]`, preserving NaN gaps
    # across non-active roll exclusion and abstention sessions.
    trend_t_parts: list[np.ndarray] = []
    trend_v_parts: list[np.ndarray] = []
    emitted_runs: set[int] = set()
    for idx in overlap_indices:
        if idx in day_to_run:
            rid = day_to_run[idx]
            if rid in emitted_runs:
                continue
            emitted_runs.add(rid)
            entry = entries[rid]
            if entry.run is None:
                continue
            t_arr = entry.run.result.trend_t
            v_arr = entry.run.result.trend_val
            mask = (t_arr > start_ns) & (t_arr <= end_ns)
            if mask.any():
                trend_t_parts.append(t_arr[mask])
                trend_v_parts.append(v_arr[mask])
        else:
            _, meta = all_days[idx]
            segs = meta["segments"]
            ends = session_clock(
                dict(intervals=segs, scheduled_seconds=sum((b - a) // SECOND for a, b in segs))
            )
            mask = (ends > start_ns) & (ends <= end_ns)
            if mask.any():
                trend_t_parts.append(ends[mask])
                trend_v_parts.append(np.full(int(mask.sum()), np.nan, dtype=np.float64))

    if trend_t_parts:
        trend_t_all = np.concatenate(trend_t_parts)
        trend_v_all = np.concatenate(trend_v_parts)
        trend = _downsample_trend(trend_t_all, trend_v_all)
    else:
        trend = {"t": [], "v": []}

    # Strictly causal provisional pivot evaluated at `end_ns` (never beyond the window cutoff).
    provisional_out: dict | None = None
    last_overlap_idx = overlap_indices[-1]
    if last_overlap_idx in day_to_run:
        entry = entries[day_to_run[last_overlap_idx]]
        if entry.run is not None:
            prov, asof_ns = entry.run.provisional_at(end_ns)
            if prov is not None and asof_ns is not None and prov.extreme_ns <= end_ns:
                day, symbol = entry.locate(asof_ns)
                provisional_out = dict(
                    side=prov.side,
                    day=day,
                    symbol=symbol,
                    extreme_t=int(prov.extreme_ns // SECOND),
                    asof_t=int(asof_ns // SECOND),
                    level=_clean_num(prov.level),
                    threshold=_clean_num(prov.threshold),
                    progress=round(float(prov.progress), 4),
                    current_value=_clean_num(prov.current_value),
                    reversal_remaining=_clean_num(prov.reversal_remaining),
                )

    return dict(
        product=dataset.product,
        frame=int(frame),
        series=series,
        start=int(start),
        end=int(end),
        available=True,
        total=total,
        truncated=truncated,
        pivots=items,
        provisional=provisional_out,
        trend=trend,
        sensitivity=sens,
        source="computed",
        pins=dataset.pins,
    )
