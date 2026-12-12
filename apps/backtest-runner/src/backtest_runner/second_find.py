"""Cached condition search on eligible one-second decisions."""

from __future__ import annotations

import threading
from collections import OrderedDict
from pathlib import Path

import numpy as np
from strategy_core import conditions
from strategy_core.market import SECOND

from .second_data import Dataset
from .second_urls import _pick_pins, _subset_pins, build_explorer_url, fmt_utc

_FIND_CACHE: OrderedDict[tuple, dict] = OrderedDict()
_FIND_CACHE_LOCK = threading.Lock()
_FIND_CACHE_MAX = 32
_FIND_CACHE_MAX_BYTES = 16 * 1024 * 1024
_FIND_CACHE_MAX_ENTRY_BYTES = 4 * 1024 * 1024
_FIND_CACHE_BYTES = 0


def _make_stretch(
    *,
    product: str,
    day: str,
    symbol: str | None,
    t0: int,
    t1: int,
    length: int,
    req_cols: list[str],
    canonical: str,
    minimal_pins: dict[str, str],
    origin: str,
) -> dict:
    return dict(
        day=day,
        symbol=symbol,
        start=t0,
        end=t1,
        start_utc=fmt_utc(t0),
        end_utc=fmt_utc(t1),
        length_seconds=length,
        explorer_url=build_explorer_url(
            product=product,
            start=t0 - 300,
            end=max(t1 + 300, t0 + 600),
            columns=req_cols,
            at=t0,
            where=canonical,
            pins=minimal_pins,
            origin=origin,
        ),
    )


def _day_condition_runs(dataset: Dataset, day: str, clauses: list, req_cols: list[str]):
    """Evaluate `clauses` on one active clearing date; stretches end at clearing-date boundaries."""
    rows = dataset.day(day, req_cols)
    match, defined = conditions.evaluate(clauses, rows.values.__getitem__)
    elig_match = rows.eligible & match
    elig_defined = rows.eligible & defined
    defined_count = int(elig_defined.sum())
    matched_count = int(elig_match.sum())
    if not matched_count:
        empty = np.empty(0, np.int64)
        return matched_count, defined_count, empty, empty, empty
    starts_i, ends_i = conditions.runs(elig_match)
    starts_t = (rows.ends[starts_i] // SECOND).astype(np.int64)
    ends_t = (rows.ends[ends_i] // SECOND).astype(np.int64)
    lengths = (ends_i - starts_i + 1).astype(np.int64)
    return matched_count, defined_count, starts_t, ends_t, lengths


def find_condition(
    root: Path,
    product: str,
    where: str,
    *,
    pins: dict[str, str] | None = None,
    start_day: str | None = None,
    end_day: str | None = None,
    after: int | None = None,
    before: int | None = None,
    limit: int = 50,
    origin: str = "",
    step_only: bool = False,
) -> dict:
    """Find stretches where a condition holds on eligible one-second decisions.

    A stretch is a contiguous run of eligible matching scheduled seconds within a single
    active clearing date (the same boundary rule used by `inspect_window`).
    """
    if limit < 1 or limit > 500:
        raise ValueError("limit must be between 1 and 500")
    clauses = conditions.parse(where)
    canonical = conditions.text(clauses)
    req_cols = conditions.names(clauses)
    resolved_pins = _pick_pins(root, product, pins)
    dataset = Dataset(root, product, resolved_pins)
    unknown = set(req_cols) - dataset.spec["features"].keys()
    if unknown:
        raise ValueError(f"Unknown inputs: {sorted(unknown)}")
    minimal_pins = _subset_pins(resolved_pins, product, req_cols)

    cache_key = (
        str(Path(root).resolve()),
        product,
        tuple(sorted(minimal_pins.items())),
        canonical,
        start_day,
        end_day,
    )
    with _FIND_CACHE_LOCK:
        cached = _FIND_CACHE.get(cache_key)
        if cached is not None:
            _FIND_CACHE.move_to_end(cache_key)

    def _render_tuples(tuples: list[tuple[str, str | None, int, int, int]]) -> list[dict]:
        return [
            _make_stretch(
                product=product,
                day=d,
                symbol=sym,
                t0=t0,
                t1=t1,
                length=ln,
                req_cols=req_cols,
                canonical=canonical,
                minimal_pins=minimal_pins,
                origin=origin,
            )
            for d, sym, t0, t1, ln in tuples
        ]

    def directional_scan(
        *, anchor_after: int | None = None, anchor_before: int | None = None
    ) -> dict | None:
        days_iter = sorted(dataset.spec["days"].items())
        if anchor_before is not None:
            days_iter = list(reversed(days_iter))
        for day, meta in days_iter:
            if start_day and day < start_day:
                continue
            if end_day and day > end_day:
                continue
            if meta["status"] != "active":
                continue
            if anchor_after is not None and meta["segments"][-1][1] // SECOND <= anchor_after:
                continue
            if anchor_before is not None and meta["segments"][0][0] // SECOND >= anchor_before:
                continue
            _, _, starts_t, ends_t, lengths = _day_condition_runs(dataset, day, clauses, req_cols)
            if not len(starts_t):
                continue
            if anchor_after is not None:
                pos = int(np.searchsorted(starts_t, anchor_after, side="right"))
                if pos < len(starts_t):
                    return _make_stretch(
                        product=product,
                        day=day,
                        symbol=meta["symbol"],
                        t0=int(starts_t[pos]),
                        t1=int(ends_t[pos]),
                        length=int(lengths[pos]),
                        req_cols=req_cols,
                        canonical=canonical,
                        minimal_pins=minimal_pins,
                        origin=origin,
                    )
            else:
                assert anchor_before is not None
                pos = int(np.searchsorted(starts_t, anchor_before, side="left")) - 1
                if pos >= 0:
                    return _make_stretch(
                        product=product,
                        day=day,
                        symbol=meta["symbol"],
                        t0=int(starts_t[pos]),
                        t1=int(ends_t[pos]),
                        length=int(lengths[pos]),
                        req_cols=req_cols,
                        canonical=canonical,
                        minimal_pins=minimal_pins,
                        origin=origin,
                    )
        return None

    # Directional step: use cached index if present, otherwise early-stop without retaining arrays.
    if (
        step_only
        and (after is not None) != (before is not None)
        and (cached is None or not cached["indexed"])
    ):
        hit = directional_scan(anchor_after=after, anchor_before=before)
        return dict(
            product=product,
            condition=canonical,
            pins=minimal_pins,
            total_stretches=cached["total_stretches"] if cached else None,
            matched_seconds=cached["matched_seconds"] if cached else None,
            defined_seconds=cached["defined_seconds"] if cached else None,
            matched_dates=cached["matched_dates"] if cached else None,
            next=hit if after is not None else None,
            prev=hit if before is not None else None,
            stretches=[hit] if hit is not None else [],
        )

    def _put_cache(entry: dict) -> None:
        global _FIND_CACHE_BYTES
        with _FIND_CACHE_LOCK:
            old = _FIND_CACHE.pop(cache_key, None)
            if old is not None:
                _FIND_CACHE_BYTES -= old["nbytes"]
            _FIND_CACHE[cache_key] = entry
            _FIND_CACHE.move_to_end(cache_key)
            _FIND_CACHE_BYTES += entry["nbytes"]
            while len(_FIND_CACHE) > _FIND_CACHE_MAX or (
                _FIND_CACHE_BYTES > _FIND_CACHE_MAX_BYTES and len(_FIND_CACHE) > 1
            ):
                _, dropped = _FIND_CACHE.popitem(last=False)
                _FIND_CACHE_BYTES -= dropped["nbytes"]

    if cached is None or (not cached["indexed"] and len(cached["head"]) < limit):
        starts_parts: list[np.ndarray] = []
        ends_parts: list[np.ndarray] = []
        lengths_parts: list[np.ndarray] = []
        day_idx_parts: list[np.ndarray] = []
        day_meta: list[tuple[str, str | None]] = []
        head_tuples: list[tuple[str, str | None, int, int, int]] = []
        matched_seconds = 0
        defined_seconds = 0
        matched_dates = 0
        total_stretches = 0
        retained_bytes = 0
        keep_index = True
        head_cap = max(limit, 50)
        scan_next: dict | None = None
        scan_prev: dict | None = None

        for day, meta in sorted(dataset.spec["days"].items()):
            if start_day and day < start_day:
                continue
            if end_day and day > end_day:
                continue
            if meta["status"] != "active":
                continue
            day_matched, day_defined, starts_t, ends_t, lengths = _day_condition_runs(
                dataset, day, clauses, req_cols
            )
            defined_seconds += day_defined
            if not day_matched:
                continue
            matched_seconds += day_matched
            matched_dates += 1
            n_day = len(starts_t)
            total_stretches += n_day

            if len(head_tuples) < head_cap:
                need = head_cap - len(head_tuples)
                for i in range(min(need, n_day)):
                    head_tuples.append(
                        (day, meta["symbol"], int(starts_t[i]), int(ends_t[i]), int(lengths[i]))
                    )
            if after is not None and scan_next is None:
                pos = int(np.searchsorted(starts_t, after, side="right"))
                if pos < n_day:
                    scan_next = _make_stretch(
                        product=product,
                        day=day,
                        symbol=meta["symbol"],
                        t0=int(starts_t[pos]),
                        t1=int(ends_t[pos]),
                        length=int(lengths[pos]),
                        req_cols=req_cols,
                        canonical=canonical,
                        minimal_pins=minimal_pins,
                        origin=origin,
                    )
            if before is not None:
                pos = int(np.searchsorted(starts_t, before, side="left")) - 1
                if pos >= 0:
                    scan_prev = _make_stretch(
                        product=product,
                        day=day,
                        symbol=meta["symbol"],
                        t0=int(starts_t[pos]),
                        t1=int(ends_t[pos]),
                        length=int(lengths[pos]),
                        req_cols=req_cols,
                        canonical=canonical,
                        minimal_pins=minimal_pins,
                        origin=origin,
                    )

            if keep_index:
                day_bytes = n_day * 28
                if retained_bytes + day_bytes <= _FIND_CACHE_MAX_ENTRY_BYTES:
                    d_i = len(day_meta)
                    day_meta.append((day, meta["symbol"]))
                    starts_parts.append(starts_t)
                    ends_parts.append(ends_t)
                    lengths_parts.append(lengths)
                    day_idx_parts.append(np.full(n_day, d_i, np.int32))
                    retained_bytes += day_bytes
                else:
                    # Exceeded per-entry byte budget: release arrays, retain only scalar totals.
                    keep_index = False
                    starts_parts.clear()
                    ends_parts.clear()
                    lengths_parts.clear()
                    day_idx_parts.clear()
                    day_meta.clear()
                    retained_bytes = 0

        if keep_index:
            s_arr = np.concatenate(starts_parts) if starts_parts else np.empty(0, np.int64)
            e_arr = np.concatenate(ends_parts) if ends_parts else np.empty(0, np.int64)
            l_arr = np.concatenate(lengths_parts) if lengths_parts else np.empty(0, np.int64)
            d_arr = np.concatenate(day_idx_parts) if day_idx_parts else np.empty(0, np.int32)
            nbytes = int(s_arr.nbytes + e_arr.nbytes + l_arr.nbytes + d_arr.nbytes)
            cached = dict(
                indexed=True,
                nbytes=nbytes,
                starts_t=s_arr,
                ends_t=e_arr,
                lengths=l_arr,
                day_idx=d_arr,
                day_meta=day_meta,
                head=head_tuples,
                total_stretches=total_stretches,
                matched_seconds=matched_seconds,
                defined_seconds=defined_seconds,
                matched_dates=matched_dates,
            )
            _put_cache(cached)
        else:
            cached = dict(
                indexed=False,
                nbytes=0,
                head=head_tuples,
                total_stretches=total_stretches,
                matched_seconds=matched_seconds,
                defined_seconds=defined_seconds,
                matched_dates=matched_dates,
            )
            _put_cache(cached)
            return dict(
                product=product,
                condition=canonical,
                pins=minimal_pins,
                total_stretches=total_stretches,
                matched_seconds=matched_seconds,
                defined_seconds=defined_seconds,
                matched_dates=matched_dates,
                next=scan_next,
                prev=scan_prev,
                stretches=_render_tuples(head_tuples[:limit]),
            )

    if not cached["indexed"]:
        return dict(
            product=product,
            condition=canonical,
            pins=minimal_pins,
            total_stretches=cached["total_stretches"],
            matched_seconds=cached["matched_seconds"],
            defined_seconds=cached["defined_seconds"],
            matched_dates=cached["matched_dates"],
            next=directional_scan(anchor_after=after) if after is not None else None,
            prev=directional_scan(anchor_before=before) if before is not None else None,
            stretches=_render_tuples(cached["head"][:limit]),
        )

    starts_t = cached["starts_t"]
    ends_t = cached["ends_t"]
    lengths = cached["lengths"]
    day_idx = cached["day_idx"]
    day_meta = cached["day_meta"]

    def materialize(idx: int) -> dict:
        day, sym = day_meta[int(day_idx[idx])]
        return _make_stretch(
            product=product,
            day=day,
            symbol=sym,
            t0=int(starts_t[idx]),
            t1=int(ends_t[idx]),
            length=int(lengths[idx]),
            req_cols=req_cols,
            canonical=canonical,
            minimal_pins=minimal_pins,
            origin=origin,
        )

    next_match = None
    if after is not None and len(starts_t):
        pos = int(np.searchsorted(starts_t, after, side="right"))
        if pos < len(starts_t):
            next_match = materialize(pos)
    prev_match = None
    if before is not None and len(starts_t):
        pos = int(np.searchsorted(starts_t, before, side="left")) - 1
        if pos >= 0:
            prev_match = materialize(pos)

    return dict(
        product=product,
        condition=canonical,
        pins=minimal_pins,
        total_stretches=cached["total_stretches"],
        matched_seconds=cached["matched_seconds"],
        defined_seconds=cached["defined_seconds"],
        matched_dates=cached["matched_dates"],
        next=next_match,
        prev=prev_match,
        stretches=[materialize(i) for i in range(min(limit, len(starts_t)))],
    )
