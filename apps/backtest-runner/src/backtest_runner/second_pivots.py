"""Cached window-level causal fast price and raw derivative pivot service."""

from __future__ import annotations

import threading
from collections import OrderedDict, deque
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from strategy_core import fast_pivots
from strategy_core.market import SECOND

from . import second_data
from .decision_view import session_clock
from .second_data import Dataset

PIVOT_SERIES = ("price", "rsi", "rsi_60", "mom_60")
DERIVED_SERIES = ("rsi_60", "mom_60")
MAX_CACHE_BYTES = 384 * 1024 * 1024
MAX_CACHE_ENTRIES = 16

_DERIVED_CONFIG: dict[str, tuple[int, float]] = {
    "rsi_60": (900, 0.5),
    "mom_60": (900, 0.05),
}


@dataclass
class _InFlight:
    event: threading.Event
    entry: _RunEntry | None = None
    error: BaseException | None = None


_CACHE_LOCK = threading.Lock()
_CACHE: OrderedDict[tuple, tuple[_RunEntry, int]] = OrderedDict()
_IN_FLIGHT: dict[tuple, _InFlight] = {}
_CACHE_BYTES = 0


@dataclass(frozen=True)
class _RunEntry:
    run: fast_pivots.CachedPivotRun | None
    day_ends: np.ndarray
    days: tuple[str, ...]
    symbols: tuple[str | None, ...]
    identities: tuple[tuple[str, tuple[int, int, int, int], str], ...] = ()

    @property
    def nbytes(self) -> int:
        return (self.run.nbytes if self.run is not None else 0) + self.day_ends.nbytes

    def locate(self, ts_ns: int) -> tuple[str, str | None]:
        idx = int(np.searchsorted(self.day_ends, int(ts_ns), side="left"))
        if idx >= len(self.days):
            idx = len(self.days) - 1
        return self.days[idx], self.symbols[idx]


def _clean_num(val: float) -> float | None:
    f = float(val)
    return f if np.isfinite(f) else None


def _downsample_trend(t_ns: np.ndarray, vals: np.ndarray) -> dict[str, list]:
    """Causally encode exact per-second trend change points (including resets to `None`).

    Emits index `0`, every second where the trend state (`None`, `-1`, `0`, `+1`) changes,
    and the final second `m - 1`. Because no lossy suffix-dependent downsampling is applied,
    as-of lookups at every timestamp in `(start, end]` are bit-exact and invariant to window
    zoom/pan or dense later transitions.
    """
    m = len(t_ns)
    if m == 0:
        return {"t": [], "v": []}
    # Encode undefined NaN as -2 and {-1, 0, +1} as int8 so every transition is exact.
    codes = np.where(np.isfinite(vals), vals, -2.0).astype(np.int8)
    change = np.empty(m, dtype=np.bool_)
    change[0] = True
    if m > 1:
        change[1:] = codes[1:] != codes[:-1]
    change[m - 1] = True
    idx = np.flatnonzero(change)
    t_sel = t_ns[idx] // SECOND
    c_sel = codes[idx]
    return {
        "t": t_sel.tolist(),
        "v": [None if int(x) == -2 else int(x) for x in c_sel],
    }


def _verify_delivery_partitions(
    root: Path, product: str, selected: list[tuple[str, dict]]
) -> tuple[tuple[str, tuple[int, int, int, int], str], ...]:
    """Verify every partition's on-disk identity and SHA (matching `second_data.columns`)."""
    identities: list[tuple[str, tuple[int, int, int, int], str]] = []
    for _, meta in selected:
        rows_format = meta.get("rows_format", "npz")
        if rows_format == "parquet":
            path = root / product / meta["id"] / "rows.parquet"
        elif rows_format == "npz":
            path = root / product / meta["id"] / "rows.npz"
        else:
            raise ValueError(f"Unsupported decision rows format: {rows_format!r}")
        stat = path.stat()
        ident = (stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
        expected = meta["rows_sha"]
        second_data._verified(path, ident, expected)
        identities.append((str(path), ident, expected))
    return tuple(identities)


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
    global _CACHE_BYTES
    root = Path(root_str)
    dataset = Dataset(root, product, {product: pin})
    all_days = sorted(dataset.spec["days"].items())
    selected: list[tuple[str, dict]] = [
        (day, meta) for day, meta in all_days if start_day <= day <= end_day
    ]
    # Verify every source partition's identity and SHA before accepting a cache hit so
    # modified or removed files (including earlier warmup days) always fail closed.
    identities = _verify_delivery_partitions(root, product, selected)

    # Canonicalize cache key: raw derivative series fix their own scale window independently
    # of the selected price pivot frame. Coalesce concurrent cold misses for the same key and
    # partition identities so overlapping HTTP threads share one calculation.
    cache_frame = 0 if series in _DERIVED_CONFIG else int(frame)
    key = (root_str, product, pin, start_day, end_day, cache_frame, series, sensitivity)
    flight_key = (*key, identities)
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit is not None and hit[0].identities == identities:
            _CACHE.move_to_end(key)
            return hit[0]
        inflight = _IN_FLIGHT.get(flight_key)
        if inflight is None:
            inflight = _InFlight(event=threading.Event())
            _IN_FLIGHT[flight_key] = inflight
            owner = True
        else:
            owner = False

    if not owner:
        inflight.event.wait()
        if inflight.error is not None:
            raise inflight.error
        assert inflight.entry is not None
        return inflight.entry

    try:
        if not selected:
            entry = _RunEntry(None, np.empty(0, np.int64), (), (), identities)
        else:
            ends_parts: list[np.ndarray] = []
            raw_parts: list[np.ndarray] = []
            val_parts: list[np.ndarray] = []
            day_ends: list[int] = []
            days: list[str] = []
            symbols: list[str | None] = []
            feature_name = (
                None if series == "price" else (f"rsi_{frame}" if series == "rsi" else series)
            )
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
                entry = _RunEntry(None, np.empty(0, np.int64), (), (), identities)
            else:
                all_ends = np.concatenate(ends_parts)
                if feature_name is None:
                    all_raw = np.concatenate(raw_parts)
                    cached = fast_pivots.detect_price_pivots_cached(
                        all_ends,
                        all_raw,
                        tick,
                        frame,
                        sensitivity=sensitivity,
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
                entry = _RunEntry(
                    run=cached,
                    day_ends=np.asarray(day_ends, dtype=np.int64),
                    days=tuple(days),
                    symbols=tuple(symbols),
                    identities=identities,
                )

        size = entry.nbytes
        with _CACHE_LOCK:
            prev = _CACHE.pop(key, None)
            if prev is not None:
                _CACHE_BYTES -= prev[1]
            _CACHE[key] = (entry, size)
            _CACHE_BYTES += size
            while len(_CACHE) > 1 and (
                _CACHE_BYTES > MAX_CACHE_BYTES or len(_CACHE) > MAX_CACHE_ENTRIES
            ):
                _, (_, evicted_size) = _CACHE.popitem(last=False)
                _CACHE_BYTES -= evicted_size
            inflight.entry = entry
            _IN_FLIGHT.pop(flight_key, None)
        inflight.event.set()
        return entry
    except BaseException as err:
        with _CACHE_LOCK:
            inflight.error = err
            _IN_FLIGHT.pop(flight_key, None)
        inflight.event.set()
        raise


def clear_cache() -> None:
    """Clear the bounded delivery-run pivot cache (intended for tests)."""
    global _CACHE_BYTES
    with _CACHE_LOCK:
        _CACHE.clear()
        _CACHE_BYTES = 0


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
    keep: str = "head",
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
    if keep not in ("head", "tail"):
        raise ValueError("Choose keep 'head' or 'tail'")

    # Preserve the fast precomputed sidecar path for standard 1.0x price/RSI pivots.
    if series in ("price", "rsi") and sens == 1.0:
        out = dataset.pivots(start, end, frame, series=series, limit=limit, keep=keep)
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

    # Map overlapping active days to their canonical maximal contiguous same-delivery,
    # same-tick segment (stopping cleanly at roll exclusions and abstentions). Starting from
    # the canonical delivery segment start makes every decision second produce identical
    # confirmed pivots, classifications, provisional state, and trend regardless of viewport
    # zoom or pan, and every pan/zoom within the same delivery hits one cached run.
    runs_spec: list[tuple[int, int]] = []  # (seg_first_idx, seg_last_idx)
    day_to_run: dict[int, int] = {}
    seen_segments: dict[tuple[int, int], int] = {}
    for idx in overlap_indices:
        _, meta = all_days[idx]
        if not _is_active_delivery_day(meta):
            continue
        delivery = meta["delivery"]
        tick = int(meta["tick"])
        seg_first = idx
        while seg_first > 0:
            _, prev_meta = all_days[seg_first - 1]
            if (
                _is_active_delivery_day(prev_meta)
                and prev_meta["delivery"] == delivery
                and int(prev_meta["tick"]) == tick
            ):
                seg_first -= 1
            else:
                break
        seg_last = idx
        while seg_last + 1 < len(all_days):
            _, next_meta = all_days[seg_last + 1]
            if (
                _is_active_delivery_day(next_meta)
                and next_meta["delivery"] == delivery
                and int(next_meta["tick"]) == tick
            ):
                seg_last += 1
            else:
                break
        seg_key = (seg_first, seg_last)
        run_id = seen_segments.get(seg_key)
        if run_id is None:
            run_id = len(runs_spec)
            seen_segments[seg_key] = run_id
            runs_spec.append(seg_key)
        day_to_run[idx] = run_id

    pin = dataset.pins[dataset.product]
    root_str = str(dataset.root)
    last_overlap_idx = overlap_indices[-1]
    last_active_rid = day_to_run.get(last_overlap_idx)

    def _serialize_pivot(entry: _RunEntry, p: fast_pivots.Pivot) -> dict:
        day, symbol = entry.locate(p.confirmed_ns)
        return dict(
            side=p.side,
            day=day,
            symbol=symbol,
            extreme_t=int(p.extreme_ns // SECOND),
            confirmed_t=int(p.confirmed_ns // SECOND),
            level=_clean_num(p.level),
            threshold=_clean_num(p.threshold),
            classification=p.classification,
        )

    # Stream one canonical delivery segment at a time so wide multi-delivery windows never
    # retain all overlapping runs simultaneously (respecting the LRU cache memory budget).
    total = 0
    items_head: list[dict] = []
    items_tail: deque[dict] = deque(maxlen=limit)
    trend_t_out: list[int] = []
    trend_v_out: list[int | None] = []
    last_trend_t: int | None = None
    last_trend_v: int | None = None
    provisional_out: dict | None = None
    emitted_runs: set[int] = set()

    def _append_trend_chunk(chunk_t: list[int], chunk_v: list[int | None]) -> None:
        nonlocal last_trend_t, last_trend_v
        for tv, vv in zip(chunk_t, chunk_v, strict=True):
            if not trend_t_out or vv != trend_v_out[-1]:
                trend_t_out.append(tv)
                trend_v_out.append(vv)
            last_trend_t = tv
            last_trend_v = vv

    for idx in overlap_indices:
        if idx in day_to_run:
            rid = day_to_run[idx]
            if rid in emitted_runs:
                continue
            emitted_runs.add(rid)
            seg_first, seg_last = runs_spec[rid]
            entry = _compute_delivery_run(
                root_str,
                dataset.product,
                pin,
                all_days[seg_first][0],
                all_days[seg_last][0],
                int(frame),
                series,
                sens,
            )
            if entry.run is not None:
                # 1) Confirmed pivots in (start_ns, end_ns], preserving detector emission order.
                conf_ns = entry.run.piv_confirmed_ns
                lo = int(np.searchsorted(conf_ns, start_ns, side="right"))
                hi = int(np.searchsorted(conf_ns, end_ns, side="right"))
                if hi > lo:
                    seg_count = hi - lo
                    total += seg_count
                    pivs = entry.run.result.pivots
                    if keep == "tail":
                        take_lo = max(lo, hi - limit)
                        for k in range(take_lo, hi):
                            items_tail.append(_serialize_pivot(entry, pivs[k]))
                    else:
                        rem = limit - len(items_head)
                        if rem > 0:
                            take_hi = min(hi, lo + rem)
                            for k in range(lo, take_hi):
                                items_head.append(_serialize_pivot(entry, pivs[k]))

                # 2) Exact change-point trend over (start_ns, end_ns] for this segment.
                t_arr = entry.run.result.trend_t
                v_arr = entry.run.result.trend_val
                t_lo = int(np.searchsorted(t_arr, start_ns, side="right"))
                t_hi = int(np.searchsorted(t_arr, end_ns, side="right"))
                if t_hi > t_lo:
                    chunk = _downsample_trend(t_arr[t_lo:t_hi], v_arr[t_lo:t_hi])
                    _append_trend_chunk(chunk["t"], chunk["v"])

                # 3) Strictly causal provisional pivot evaluated at `end_ns` for the final segment.
                if rid == last_active_rid:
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
            del entry
        else:
            _, meta = all_days[idx]
            segs = meta["segments"]
            ends = session_clock(
                dict(intervals=segs, scheduled_seconds=sum((b - a) // SECOND for a, b in segs))
            )
            e_lo = int(np.searchsorted(ends, start_ns, side="right"))
            e_hi = int(np.searchsorted(ends, end_ns, side="right"))
            if e_hi > e_lo:
                first_t = int(ends[e_lo] // SECOND)
                last_t = int(ends[e_hi - 1] // SECOND)
                if last_t == first_t:
                    _append_trend_chunk([first_t], [None])
                else:
                    _append_trend_chunk([first_t, last_t], [None, None])

    if last_trend_t is not None and (not trend_t_out or trend_t_out[-1] != last_trend_t):
        trend_t_out.append(last_trend_t)
        trend_v_out.append(last_trend_v)
    trend = {"t": trend_t_out, "v": trend_v_out}
    items = list(items_tail) if keep == "tail" else items_head
    truncated = total > limit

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
