"""Agent-friendly inspection, condition search, and pattern annotations on one-second decisions."""

from __future__ import annotations

import fcntl
import json
import os
import re
import tempfile
import threading
import uuid
from collections import OrderedDict
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import numpy as np
from strategy_core import conditions, second_summary
from strategy_core.market import PX, SECOND

from . import chart_overlays
from .databento_common import ROOT
from .json_server import Conflict
from .periods import research_dates
from .second_archive import STORE
from .second_data import LEVELS, Dataset, calendar_edition, revisions

_FIND_CACHE: OrderedDict[tuple, dict] = OrderedDict()
_FIND_CACHE_LOCK = threading.Lock()
_FIND_CACHE_MAX = 32
_FIND_CACHE_MAX_BYTES = 16 * 1024 * 1024
_FIND_CACHE_MAX_ENTRY_BYTES = 4 * 1024 * 1024
_FIND_CACHE_BYTES = 0

ANNOTATIONS = ROOT / "data/research/annotations.jsonl"
MAX_EXACT_SECONDS = 400_000
MAX_NOTE_CHARS = 2_000
MAX_TAG_CHARS = 64
TAG_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
ANNOTATION_ID_RE = re.compile(r"^[a-f0-9]{12,32}$")
POLARITIES = ("positive", "negative", "note")
DEFAULT_COMPARE_COLUMNS = (
    "rsi_1",
    "rsi_15",
    "rsi_60",
    "rsi_change_15",
    "rsi_low_class_15",
    "rsi_high_class_15",
    "price_low_class_15",
    "price_high_class_15",
    "low_agreement_15",
    "high_agreement_15",
    "price_trend_15",
    "rsi_trend_15",
    "mom_5",
    "mom_15",
    "mom_60",
    "flow_15",
    "support_distance_15",
)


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


def _locate_second(
    dataset: Dataset, target_t: int, *, snap: str = "none"
) -> tuple[str, int, bool] | None:
    """Resolve `target_t` to `(day, resolved_t, snapped)` on completed seconds `(lo, hi]`."""
    if snap not in ("none", "nearest"):
        raise ValueError("snap must be 'none' or 'nearest'")
    t = int(target_t)
    target_ns = t * SECOND
    for day, meta in dataset.spec["days"].items():
        for lo, hi in meta["segments"]:
            if lo < target_ns <= hi:
                return day, t, False
    if snap == "none":
        return None
    best: tuple[int, int, str] | None = None
    for day, meta in dataset.spec["days"].items():
        for lo, hi in meta["segments"]:
            first_s = lo // SECOND + 1
            last_s = hi // SECOND
            if first_s > last_s:
                continue
            cand = min(max(t, first_s), last_s)
            key = (abs(cand - t), cand, day)
            if best is None or key < best:
                best = key
    if best is None:
        return None
    return best[2], best[1], True


def _stream_window(
    dataset: Dataset,
    start: int,
    end: int,
    cols: list[str],
    clauses: list | None,
    *,
    max_exact_seconds: int = MAX_EXACT_SECONDS,
) -> dict:
    """Stream exact 1s raw price and condition reductions across partitions.

    When total scheduled seconds in `(start, end]` do not exceed `max_exact_seconds`,
    also collects exact 1s feature arrays for `cols`.
    """
    start_ns = start * SECOND
    end_ns = end * SECOND
    clause_cols = conditions.names(clauses) if clauses else []
    overlapping: list[tuple[str, dict]] = []
    total_scheduled = 0
    for day, meta in sorted(dataset.spec["days"].items()):
        if meta["segments"][0][0] >= end_ns or meta["segments"][-1][1] <= start_ns:
            continue
        day_sched = sum(
            max(0, min(hi, end_ns) - max(lo, start_ns)) // SECOND for lo, hi in meta["segments"]
        )
        if day_sched > 0:
            overlapping.append((day, meta))
            total_scheduled += day_sched

    exact_features = total_scheduled <= max_exact_seconds
    day_required = list(dict.fromkeys([*cols, *clause_cols])) if exact_features else clause_cols

    sessions: list[dict] = []
    exact_slices: list[tuple[str | None, np.ndarray, dict[str, np.ndarray]]] = []
    last_decision_t: int | None = None

    # Exact 1s raw price streaming accumulators (per delivery so rolls never look like price moves).
    delivery_order: list[str] = []
    delivery_acc: dict[str, second_summary.PriceAccumulator] = {}
    delivery_symbol: dict[str, str | None] = {}
    overall_acc = second_summary.PriceAccumulator()

    # Exact 1s per-clearing-date condition accumulators (same boundary rule as `find_condition`).
    cond_matched = 0
    cond_defined = 0
    cond_total_stretches = 0
    cond_stretches: list[dict] = []

    for day, meta in overlapping:
        record = dataset.day(day, day_required)
        mask = (record.ends > start_ns) & (record.ends <= end_ns)
        if not mask.any():
            continue
        idx = np.flatnonzero(mask)
        ends_s = record.ends[idx] // SECOND
        raw = record.raw[idx]
        last_decision_t = int(ends_s[-1])
        sessions.append(
            dict(
                day=day,
                symbol=meta["symbol"],
                delivery=meta.get("delivery"),
                status=meta["status"],
                reason=meta.get("reason"),
                tick=meta["tick"],
                tick_size=meta["tick"] / PX,
                segments=[[a // SECOND, b // SECOND] for a, b in meta["segments"]],
            )
        )
        day_tick = int(meta["tick"])
        overall_acc.add(ends_s, raw, day_tick)
        delivery = meta.get("delivery")
        if delivery:
            if delivery not in delivery_acc:
                delivery_order.append(delivery)
                delivery_acc[delivery] = second_summary.PriceAccumulator(day_tick)
                delivery_symbol[delivery] = meta.get("symbol")
            delivery_acc[delivery].add(ends_s, raw, day_tick)

        if clauses is not None and meta["status"] == "active":
            day_vals = {k: record.values[k][idx] for k in clause_cols}
            match, defined = conditions.evaluate(clauses, day_vals.__getitem__)
            elig = record.eligible[idx]
            elig_match = elig & match
            elig_defined = elig & defined
            cond_defined += int(elig_defined.sum())
            day_matched = int(elig_match.sum())
            if day_matched:
                cond_matched += day_matched
                starts_i, ends_i = conditions.runs(elig_match)
                cond_total_stretches += len(starts_i)
                if len(cond_stretches) < 20:
                    room = 20 - len(cond_stretches)
                    for a, b in zip(starts_i[:room].tolist(), ends_i[:room].tolist(), strict=True):
                        t0, t1 = int(ends_s[a]), int(ends_s[b])
                        cond_stretches.append(
                            dict(
                                day=day,
                                start=t0,
                                end=t1,
                                start_utc=fmt_utc(t0),
                                end_utc=fmt_utc(t1),
                                length_seconds=int(b - a + 1),
                            )
                        )

        if exact_features:
            exact_slices.append((delivery, ends_s, {k: record.values[k][idx] for k in cols}))

    def _with_utc(summary: dict) -> dict:
        out = dict(summary)
        for key in ("open_t", "high_t", "low_t", "close_t"):
            out[key.removesuffix("_t") + "_utc"] = fmt_utc(out[key])
        return out

    if len(delivery_order) > 1:
        overall = overall_acc.finalize()
        by_delivery = [
            dict(
                delivery=deliv,
                symbol=delivery_symbol[deliv],
                **_with_utc(delivery_acc[deliv].finalize()),
            )
            for deliv in delivery_order
        ]
        price_summary = dict(
            cross_delivery=True,
            deliveries=delivery_order,
            scheduled_seconds=overall["scheduled_seconds"],
            covered_seconds=overall["covered_seconds"],
            printed_seconds=overall["printed_seconds"],
            activity_share=overall["activity_share"],
            volume=overall["volume"],
            tick_size=overall["tick_size"],
            open=None,
            high=None,
            low=None,
            close=None,
            open_t=None,
            high_t=None,
            low_t=None,
            close_t=None,
            open_utc=None,
            high_utc=None,
            low_utc=None,
            close_utc=None,
            net_change=None,
            net_ticks=None,
            range_price=None,
            range_ticks=None,
            by_delivery=by_delivery,
        )
    else:
        price_summary = _with_utc(overall_acc.finalize())
        price_summary["cross_delivery"] = False
        price_summary["delivery"] = delivery_order[0] if delivery_order else None

    condition_summary = None
    if clauses is not None:
        condition_summary = dict(
            condition=conditions.text(clauses),
            matched_seconds=cond_matched,
            defined_seconds=cond_defined,
            match_share=round(cond_matched / cond_defined, 6) if cond_defined else None,
            total_stretches=cond_total_stretches,
            stretches=cond_stretches,
        )

    if len(delivery_order) > 1:
        ends_out = np.empty(0, np.int64)
        values_out = {k: np.empty(0, np.float64) for k in cols}
        ends_by_deliv_out = {}
        values_by_deliv_out = {}
        for d in delivery_order:
            d_slices = [(e, v) for deliv, e, v in exact_slices if deliv == d]
            ends_by_deliv_out[d] = (
                np.concatenate([e for e, _ in d_slices]) if d_slices else np.empty(0, np.int64)
            )
            values_by_deliv_out[d] = {
                k: (
                    np.concatenate([v[k] for _, v in d_slices])
                    if d_slices
                    else np.empty(0, np.float64)
                )
                for k in cols
            }
        unassigned_slices = [(e, v) for deliv, e, v in exact_slices if not deliv]
        unassigned_values = {
            k: (
                np.concatenate([v[k] for _, v in unassigned_slices])
                if unassigned_slices
                else np.empty(0, np.float64)
            )
            for k in cols
        }
    else:
        # Preserve strict chronological order across active and abstain sessions.
        ends_out = (
            np.concatenate([e for _, e, _ in exact_slices])
            if exact_slices
            else np.empty(0, np.int64)
        )
        values_out = {
            k: (
                np.concatenate([v[k] for _, _, v in exact_slices])
                if exact_slices
                else np.empty(0, np.float64)
            )
            for k in cols
        }
        ends_by_deliv_out = {}
        values_by_deliv_out = {}
        unassigned_values = {}

    return dict(
        exact_features=exact_features,
        total_scheduled=total_scheduled,
        delivery_order=delivery_order,
        delivery_symbol=delivery_symbol,
        sessions=sessions,
        price=price_summary,
        condition=condition_summary,
        last_decision_t=last_decision_t,
        ends=ends_out,
        values=values_out,
        ends_by_delivery=ends_by_deliv_out,
        values_by_delivery=values_by_deliv_out,
        unassigned_values=unassigned_values,
    )


def _format_feature_summary(summary: dict) -> dict:
    out = dict(summary)
    for key in ("first_t", "last_t", "min_t", "max_t"):
        if key in out:
            out[key.removesuffix("_t") + "_utc"] = fmt_utc(out[key])
    if "transitions" in out:
        out["transitions"] = [{**tr, "t_utc": fmt_utc(tr["t"])} for tr in out["transitions"]]
    if "turning_points" in out:
        out["turning_points"] = [{**tp, "t_utc": fmt_utc(tp["t"])} for tp in out["turning_points"]]
    return out


def _read_single_point(
    dataset: Dataset,
    target_t: int,
    columns: list[str],
    candle: str,
    clauses: list | None = None,
    *,
    snap: str = "none",
    include_raw: bool = False,
) -> dict | None:
    """Read one completed decision second from `dataset` (exact or nearest)."""
    located = _locate_second(dataset, target_t, snap=snap)
    if located is None:
        return None
    chosen_day, resolved_t, snapped = located
    extra = conditions.names(clauses) if clauses else []
    required = list(dict.fromkeys([*columns, *extra]))
    record = dataset.day(chosen_day, required)
    resolved_ns = resolved_t * SECOND
    pos = int(np.searchsorted(record.ends, resolved_ns))
    if pos >= len(record.ends) or int(record.ends[pos]) != resolved_ns:
        return None
    meta = dataset.spec["days"][chosen_day]
    warmup = dataset.session_warmup(chosen_day, columns)
    raw = record.raw[pos]
    covered = bool(raw[5] == 0)
    printed = bool(covered and raw[4] > 0)
    candle_ohlc = None
    if candle in ("1m", "1h") and meta["symbol"]:
        from .second_data import columns as load_columns

        bar = load_columns(dataset.root, dataset.product, meta, ["candle_" + candle])[
            "candle_" + candle
        ][pos]
        if bar[5] == 0:
            candle_ohlc = [round(float(x / PX), 9) for x in bar[:4]]
    elif printed:
        candle_ohlc = [round(float(x / PX), 9) for x in raw[:4]]
    vals = {}
    raw_vals = {}
    unavailable = {}
    for col in columns:
        raw_val = float(record.values[col][pos])
        exact_v = raw_val if np.isfinite(raw_val) else None
        raw_vals[col] = exact_v
        v = round(exact_v, 6) if exact_v is not None else None
        vals[col] = v
        if exact_v is None:
            spec = dataset.spec["features"][col]
            unavailable[col] = dict(
                readiness=spec.get("readiness"),
                session_warmup=warmup.get(col),
            )
    where_match: bool | None = None
    where_defined: bool | None = None
    if clauses:
        match, defined = conditions.evaluate(clauses, lambda k: record.values[k][pos : pos + 1])
        where_defined = bool(record.eligible[pos] and defined[0])
        where_match = bool(match[0]) if where_defined else None
    ready_all = bool(record.ready(columns)[pos]) if columns else bool(record.eligible[pos])
    point_out = dict(
        t=resolved_t,
        t_utc=fmt_utc(resolved_t),
        requested_t=int(target_t),
        snapped=snapped,
        day=chosen_day,
        symbol=meta["symbol"],
        status=meta["status"],
        reason=meta.get("reason"),
        tick_size=meta["tick"] / PX,
        covered=covered,
        printed=printed,
        eligible=ready_all,
        base_eligible=bool(record.eligible[pos]),
        raw_ohlcv=(
            dict(
                open=round(float(raw[0] / PX), 9),
                high=round(float(raw[1] / PX), 9),
                low=round(float(raw[2] / PX), 9),
                close=round(float(raw[3] / PX), 9),
                volume=int(raw[4]),
            )
            if printed
            else None
        ),
        candle_ohlc=candle_ohlc,
        values=vals,
        unavailable=unavailable,
        session_warmup=warmup,
        where_defined=where_defined,
        where_match=where_match,
    )
    if include_raw:
        point_out["raw_values"] = raw_vals
    return point_out


def read_point(
    root: Path,
    product: str,
    target_t: int,
    columns: list[str] | tuple[str, ...],
    *,
    candle: str = "1m",
    pins: dict[str, str] | None = None,
    where: str | None = None,
    snap: str = "none",
) -> dict | None:
    """Shared exact-point reader used by the Explorer sidebar, UTC jump, snapshots, and casebook."""
    if candle not in ("display", "1m", "1h"):
        raise ValueError("Choose display, 1m, or 1h candles")
    resolved_pins = _pick_pins(root, product, pins)
    dataset = Dataset(root, product, resolved_pins)
    cols = list(dict.fromkeys(c for c in columns if c))
    if len(cols) > 24:
        raise ValueError("Inspect at most 24 columns at once")
    clauses = conditions.parse(where) if where and where.strip() else None
    required = list(dict.fromkeys([*cols, *(conditions.names(clauses) if clauses else ())]))
    unknown = set(required) - dataset.spec["features"].keys()
    if unknown:
        raise ValueError(f"Unknown inputs: {sorted(unknown)}")
    return _read_single_point(dataset, target_t, cols, candle, clauses, snap=snap)


def inspect_window(
    root: Path,
    product: str,
    start: int,
    end: int,
    columns: list[str] | tuple[str, ...],
    *,
    at: int | None = None,
    step: int | None = None,
    candle: str = "1m",
    pins: dict[str, str] | None = None,
    where: str | None = None,
    include_events: bool = True,
    include_series: bool = False,
    max_rows: int = 120,
    origin: str = "",
) -> dict:
    """Return a structured, agent-readable snapshot of a UTC window and focus decision second."""
    if end <= start:
        raise ValueError("End timestamp must be after start timestamp")
    if candle not in ("display", "1m", "1h"):
        raise ValueError("Choose display, 1m, or 1h candles")
    resolved_pins = _pick_pins(root, product, pins)
    dataset = Dataset(root, product, resolved_pins)
    cols = list(dict.fromkeys(c for c in columns if c))
    if len(cols) > 24:
        raise ValueError("Inspect at most 24 columns at once")
    clauses = conditions.parse(where) if where and where.strip() else None
    clause_cols = conditions.names(clauses) if clauses else []
    required = list(dict.fromkeys([*cols, *clause_cols]))
    unknown = set(required) - dataset.spec["features"].keys()
    if unknown:
        raise ValueError(f"Unknown inputs: {sorted(unknown)}")

    used_step = step if step in LEVELS else _choose_step(end - start, max_rows)
    streamed = _stream_window(
        dataset, start, end, cols, clauses, max_exact_seconds=MAX_EXACT_SECONDS
    )
    sessions = streamed["sessions"]
    price_summary = streamed["price"]
    condition_summary = streamed["condition"]
    features_sampled = not streamed["exact_features"]
    features_note: str | None = None

    delivery_order = streamed["delivery_order"]
    delivery_symbol = streamed["delivery_symbol"]
    cross_delivery = len(delivery_order) > 1

    def _summarize_feature(
        col: str,
        *,
        sampled: bool,
        sample_step: int,
        ends_arr: np.ndarray,
        vals_arr: np.ndarray,
        per_delivery: list[tuple[str, str | None, np.ndarray, np.ndarray]] | None,
        unassigned_arr: np.ndarray | None = None,
    ) -> dict:
        spec = dataset.spec["features"][col]
        discrete = second_summary.is_discrete_feature(col, spec.get("unit"))
        extra_meta: dict = dict(
            unit=spec.get("unit"),
            description=spec.get("description"),
            readiness=spec.get("readiness"),
            sampled=sampled,
        )
        if sampled:
            extra_meta["sample_step_seconds"] = sample_step
        if per_delivery is not None:
            by_deliv = [
                dict(
                    delivery=deliv,
                    symbol=sym,
                    **_format_feature_summary(
                        second_summary.summarize_series(d_ends, d_vals, discrete=discrete)
                    ),
                )
                for deliv, sym, d_ends, d_vals in per_delivery
            ]
            un_count = len(unassigned_arr) if unassigned_arr is not None else 0
            un_valid = (
                int(np.isfinite(unassigned_arr).sum())
                if unassigned_arr is not None and un_count
                else 0
            )
            un_missing = un_count - un_valid
            total_count = sum(d["count"] for d in by_deliv) + un_count
            total_valid = sum(d["valid"] for d in by_deliv) + un_valid
            total_missing = sum(d["missing"] for d in by_deliv) + un_missing
            out = dict(
                cross_delivery=True,
                count=total_count,
                valid=total_valid,
                missing=total_missing,
                missing_share=round(total_missing / total_count, 6) if total_count else None,
                discrete=discrete,
                by_delivery=by_deliv,
                **extra_meta,
            )
            if un_count:
                out["unassigned_count"] = un_count
                out["unassigned_valid"] = un_valid
                out["unassigned_missing"] = un_missing
            return out
        summary = _format_feature_summary(
            second_summary.summarize_series(ends_arr, vals_arr, discrete=discrete)
        )
        summary["cross_delivery"] = False
        summary.update(extra_meta)
        return summary

    if not features_sampled:
        summary_resolution = 1
        ends = streamed["ends"]
        feature_summaries = {}
        for col in cols:
            per_deliv = (
                [
                    (
                        d,
                        delivery_symbol.get(d),
                        streamed["ends_by_delivery"][d],
                        streamed["values_by_delivery"][d][col],
                    )
                    for d in delivery_order
                    if d in streamed["ends_by_delivery"]
                ]
                if cross_delivery
                else None
            )
            feature_summaries[col] = _summarize_feature(
                col,
                sampled=False,
                sample_step=1,
                ends_arr=ends,
                vals_arr=streamed["values"][col],
                per_delivery=per_deliv,
                unassigned_arr=streamed["unassigned_values"].get(col) if cross_delivery else None,
            )
    else:
        summary_resolution = max(used_step, _choose_step(end - start, 4000))
        features_note = (
            f"Window has {streamed['total_scheduled']} scheduled seconds "
            f"(>{MAX_EXACT_SECONDS}); input summaries use {summary_resolution}s bucket-end samples "
            "while price and condition summaries remain exact 1s raw."
        )
        bucketed = dataset.window(start, end, summary_resolution, cols, candle="display")
        blocks = bucketed["blocks"]
        all_t = np.asarray([t for b in blocks for t in b["t"]], np.int64)
        blocks_by_delivery: dict[str, list[dict]] = {}
        unassigned_blocks: list[dict] = []
        if cross_delivery:
            for b in blocks:
                deliv = dataset.spec["days"].get(b["day"], {}).get("delivery")
                if deliv:
                    blocks_by_delivery.setdefault(deliv, []).append(b)
                else:
                    unassigned_blocks.append(b)
        feature_summaries = {}
        for col in cols:
            vals = np.asarray(
                [np.nan if v is None else float(v) for b in blocks for v in b["columns"][col]],
                np.float64,
            )
            per_deliv = (
                [
                    (
                        d,
                        delivery_symbol.get(d),
                        np.asarray(
                            [t for b in blocks_by_delivery.get(d, ()) for t in b["t"]], np.int64
                        ),
                        np.asarray(
                            [
                                np.nan if v is None else float(v)
                                for b in blocks_by_delivery.get(d, ())
                                for v in b["columns"][col]
                            ],
                            np.float64,
                        ),
                    )
                    for d in delivery_order
                ]
                if cross_delivery
                else None
            )
            unassigned_arr = (
                np.asarray(
                    [
                        np.nan if v is None else float(v)
                        for b in unassigned_blocks
                        for v in b["columns"][col]
                    ],
                    np.float64,
                )
                if cross_delivery and unassigned_blocks
                else None
            )
            feature_summaries[col] = _summarize_feature(
                col,
                sampled=True,
                sample_step=summary_resolution,
                ends_arr=all_t,
                vals_arr=vals,
                per_delivery=per_deliv,
                unassigned_arr=unassigned_arr,
            )

    focus_t = at if at is not None else streamed["last_decision_t"]
    point = (
        _read_single_point(dataset, focus_t, cols, candle, clauses, snap="none")
        if focus_t is not None
        else None
    )

    events_out = []
    events_note: str | None = None
    if include_events:
        runtime_edition = calendar_edition()
        if dataset.spec["edition"] != runtime_edition:
            events_note = (
                f"Calendar events omitted: pinned dataset edition ({dataset.spec['edition']}) "
                f"differs from runtime reference calendar ({runtime_edition})."
            )
        else:
            try:
                ev = chart_overlays.events(product, start - 1800, end + 1800, limit=60)
                events_out = [
                    dict(
                        t=item[0],
                        t_utc=fmt_utc(item[0]),
                        event=item[1],
                        status=item[2],
                        local=item[3],
                    )
                    for item in ev["events"]
                ]
            except Exception:
                events_out = []

    series_rows = None
    series_step = None
    if include_series:
        series_step = used_step
        if (end - start) // series_step > max_rows:
            series_step = _choose_step(end - start, max_rows)
        bucketed = dataset.window(start, end, series_step, cols, candle=candle)
        rows_out = []
        for block in bucketed["blocks"]:
            for i, ts in enumerate(block["t"]):
                bar = block["ohlc"][i]
                rows_out.append(
                    dict(
                        t=ts,
                        t_utc=fmt_utc(ts),
                        day=block["day"],
                        symbol=block["symbol"],
                        eligible=block["eligible"][i],
                        ohlc=bar,
                        values={k: _clean_float(block["columns"][k][i]) for k in cols},
                    )
                )
        series_rows = rows_out[-max_rows:]

    minimal_pins = _subset_pins(resolved_pins, product, required)
    explorer_url = build_explorer_url(
        product=product,
        start=start,
        end=end,
        columns=cols,
        candle=candle,
        step=step,
        at=point["t"] if point else at,
        where=conditions.text(clauses) if clauses else None,
        pins=minimal_pins,
        origin=origin,
    )
    return dict(
        meta=dict(
            product=product,
            start=int(start),
            end=int(end),
            start_utc=fmt_utc(start),
            end_utc=fmt_utc(end),
            span_seconds=int(end - start),
            candle=candle,
            step=step,
            summary_resolution_seconds=summary_resolution,
            features_sampled=features_sampled,
            features_note=features_note,
            events_note=events_note,
            requested_at=int(at) if at is not None else None,
            columns=cols,
            pins=minimal_pins,
            edition=dataset.spec["edition"],
            explorer_url=explorer_url,
            inspect_command=f"uv run research second-inspect --url '{explorer_url}'",
        ),
        sessions=sessions,
        point=point,
        price=price_summary,
        features=feature_summaries,
        condition=condition_summary,
        events=events_out,
        series_step=series_step,
        series=series_rows,
    )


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


def format_inspect_markdown(report: dict, *, note: str | None = None) -> str:
    """Format an inspection report as compact, paste-ready Markdown for AI collaboration."""
    m = report["meta"]
    price = report.get("price") or {}
    sessions_list = report.get("sessions") or []
    point = report.get("point")
    px_digits = max(
        [
            _price_digits(price.get("tick_size")),
            *(_price_digits(s.get("tick_size")) for s in sessions_list),
            *(_price_digits(dp.get("tick_size")) for dp in (price.get("by_delivery") or ())),
            _price_digits(point.get("tick_size") if isinstance(point, dict) else None),
        ]
    )
    lines = [
        f"## Trading1s Snapshot · {m['product']}",
        (
            f"- **Window (UTC):** `{m['start_utc']}` → `{m['end_utc']}` "
            f"({m['span_seconds']}s, candles: `{m['candle']}`, "
            f"display step: `{m['step'] or 'auto'}`, "
            f"summary resolution: `{m['summary_resolution_seconds']}s`)"
        ),
        f"- **Explorer URL:** {m['explorer_url']}",
        f"- **CLI inspect:** `{m['inspect_command']}`",
    ]
    if note and note.strip():
        lines.append(f"- **Developer note:** {note.strip()}")

    point = report.get("point")
    if point:
        elig_label = "eligible" if point["eligible"] else "ineligible"
        contract = point["symbol"] or "No contract"
        lines.append("")
        lines.append(
            f"### Focus Second: `{point['t_utc']}` · `{contract}` ({point['status']}, {elig_label})"
        )
        if point.get("candle_ohlc"):
            o, h, lo, c = point["candle_ohlc"]
            lines.append(
                f"- **Candle ({m['candle']}) OHLC:** "
                f"O `{_fmt_num(o, px_digits)}` · H `{_fmt_num(h, px_digits)}` · "
                f"L `{_fmt_num(lo, px_digits)}` · C `{_fmt_num(c, px_digits)}`"
            )
        if point.get("raw_ohlcv"):
            r = point["raw_ohlcv"]
            lines.append(
                f"- **1s Raw OHLCV:** "
                f"O `{_fmt_num(r['open'], px_digits)}` · H `{_fmt_num(r['high'], px_digits)}` · "
                f"L `{_fmt_num(r['low'], px_digits)}` · C `{_fmt_num(r['close'], px_digits)}` · "
                f"V `{r['volume']}`"
            )
        if point.get("where_defined") is False:
            reason = (
                "ineligible second" if not point.get("base_eligible", True) else "missing input"
            )
            lines.append(f"- **Condition match at focus second:** `unevaluable` ({reason})")
        elif point.get("where_match") is not None:
            lines.append(f"- **Condition match at focus second:** `{point['where_match']}`")
        if point["values"]:
            lines.append("")
            lines.append("| Input | Value | Readiness / Note |")
            lines.append("| --- | ---: | --- |")
            for k, v in point["values"].items():
                note_cell = ""
                if k in point.get("unavailable", {}):
                    info = point["unavailable"][k]
                    note_cell = info.get("readiness") or "Unavailable"
                    wu = info.get("session_warmup")
                    if wu:
                        note_cell += f" ({wu['available']}/{wu['required']} prior sessions)"
                lines.append(f"| `{k}` | `{_fmt_num(v)}` | {note_cell} |")
    elif m.get("requested_at") is not None:
        lines.append("")
        lines.append(
            f"- **Focus second:** No completed decision second at `{fmt_utc(m['requested_at'])}`."
        )

    if price.get("cross_delivery") and price.get("by_delivery"):
        lines.append("")
        lines.append("### Window Price Summary (1s Raw, per delivery)")
        lines.append(
            "- Window spans multiple deliveries; aggregate price movement is omitted "
            "across the roll boundary."
        )
        for dp in price["by_delivery"]:
            if dp.get("open") is None:
                continue
            d_deliv = dp.get("delivery")
            d_digits = max(
                [
                    _price_digits(dp.get("tick_size")),
                    *(
                        _price_digits(s.get("tick_size"))
                        for s in sessions_list
                        if s.get("delivery") == d_deliv
                    ),
                ]
            )
            net_ticks = (
                f" ({_fmt_num(dp.get('net_ticks'), 2)} ticks)"
                if dp.get("net_ticks") is not None
                else ""
            )
            rng_ticks = (
                f" ({_fmt_num(dp.get('range_ticks'), 2)} ticks)"
                if dp.get("range_ticks") is not None
                else ""
            )
            label = dp.get("symbol") or dp.get("delivery")
            lines.append(
                f"- **`{label}` ({dp['delivery']}):** "
                f"O `{_fmt_num(dp['open'], d_digits)}` → C `{_fmt_num(dp['close'], d_digits)}` "
                f"(net `{_fmt_num(dp.get('net_change'), d_digits)}`{net_ticks}), "
                f"H `{_fmt_num(dp['high'], d_digits)}` / L `{_fmt_num(dp['low'], d_digits)}` "
                f"(range `{_fmt_num(dp.get('range_price'), d_digits)}`{rng_ticks})"
            )
        if price.get("activity_share") is not None:
            pct = price["activity_share"] * 100
            lines.append(
                f"- **Activity:** `{price['printed_seconds']}/{price['scheduled_seconds']}` "
                f"seconds printed ({pct:.1f}%), volume `{price['volume']}`"
            )
    elif price.get("open") is not None:
        lines.append("")
        lines.append("### Window Price Summary (1s Raw)")
        net_ticks = (
            f" ({_fmt_num(price.get('net_ticks'), 2)} ticks)"
            if price.get("net_ticks") is not None
            else ""
        )
        rng_ticks = (
            f" ({_fmt_num(price.get('range_ticks'), 2)} ticks)"
            if price.get("range_ticks") is not None
            else ""
        )
        lines.append(
            f"- **Open:** `{_fmt_num(price['open'], px_digits)}` @ `{price.get('open_utc')}` · "
            f"**Close:** `{_fmt_num(price['close'], px_digits)}` @ `{price.get('close_utc')}` · "
            f"**Net:** `{_fmt_num(price.get('net_change'), px_digits)}`{net_ticks}"
        )
        lines.append(
            f"- **High:** `{_fmt_num(price['high'], px_digits)}` @ `{price.get('high_utc')}` · "
            f"**Low:** `{_fmt_num(price['low'], px_digits)}` @ `{price.get('low_utc')}` · "
            f"**Range:** `{_fmt_num(price.get('range_price'), px_digits)}`{rng_ticks}"
        )
        if price.get("activity_share") is not None:
            pct = price["activity_share"] * 100
            lines.append(
                f"- **Activity:** `{price['printed_seconds']}/{price['scheduled_seconds']}` "
                f"seconds printed ({pct:.1f}%), volume `{price['volume']}`"
            )

    feats = report.get("features") or {}
    if feats:
        lines.append("")
        has_cross = any(s.get("cross_delivery") for s in feats.values())
        if m.get("features_sampled") and has_cross:
            lines.append(
                f"### Window Input Behavior (per delivery, sampled every "
                f"{m['summary_resolution_seconds']}s)"
            )
        elif has_cross:
            lines.append("### Window Input Behavior (per delivery)")
        elif m.get("features_sampled"):
            lines.append(
                f"### Window Input Behavior (sampled every {m['summary_resolution_seconds']}s)"
            )
        else:
            lines.append("### Window Input Behavior")
        if m.get("features_note"):
            lines.append(f"- **Sampling note:** {m['features_note']}")
        if has_cross:
            lines.append(
                "| Input | Delivery | Start → End (Δ) | Min @ UTC | Max @ UTC | Valid / Missing |"
            )
            lines.append("| --- | --- | --- | --- | --- | --- |")
            for name, s in feats.items():
                for ds in s.get("by_delivery") or []:
                    d_label = ds.get("symbol") or ds.get("delivery")
                    if ds.get("valid", 0) == 0:
                        lines.append(
                            f"| `{name}` | `{d_label}` | — | — | — | `0 / {ds.get('missing', 0)}` |"
                        )
                        continue
                    min_t = (ds.get("min_utc") or "")[11:19]
                    max_t = (ds.get("max_utc") or "")[11:19]
                    lines.append(
                        f"| `{name}` | `{d_label}` | `{_fmt_num(ds['first'])}` → "
                        f"`{_fmt_num(ds['last'])}` (`{_fmt_num(ds['delta'])}`) | "
                        f"`{_fmt_num(ds['min'])}` @ `{min_t}` | `{_fmt_num(ds['max'])}` @ "
                        f"`{max_t}` | `{ds['valid']} / {ds['missing']}` |"
                    )
                if s.get("unassigned_count"):
                    un_missing = s.get("unassigned_missing", 0)
                    un_valid = s.get("unassigned_valid", s["unassigned_count"] - un_missing)
                    lines.append(
                        f"| `{name}` | `(unassigned)` | — | — | — | `{un_valid} / {un_missing}` |"
                    )
        else:
            lines.append("| Input | Start → End (Δ) | Min @ UTC | Max @ UTC | Valid / Missing |")
            lines.append("| --- | --- | --- | --- | --- |")
            for name, s in feats.items():
                if s.get("valid", 0) == 0:
                    lines.append(f"| `{name}` | — | — | — | `0 / {s.get('missing', 0)}` |")
                    continue
                min_t = (s.get("min_utc") or "")[11:19]
                max_t = (s.get("max_utc") or "")[11:19]
                lines.append(
                    f"| `{name}` | `{_fmt_num(s['first'])}` → `{_fmt_num(s['last'])}` "
                    f"(`{_fmt_num(s['delta'])}`) | `{_fmt_num(s['min'])}` @ `{min_t}` | "
                    f"`{_fmt_num(s['max'])}` @ `{max_t}` | `{s['valid']} / {s['missing']}` |"
                )
        # Turning points & discrete transitions are the key sequence signal for AI agents.
        details = []

        def _append_seq_details(label: str, seg: dict) -> None:
            if seg.get("turning_points"):
                seq = " → ".join(
                    f"{tp['relation'] or tp['kind']} {_fmt_num(tp['value'], 2)} "
                    f"@ {tp['t_utc'][11:19]}"
                    for tp in seg["turning_points"]
                )
                details.append(f"- **`{label}` swings:** {seq}")
            if seg.get("transitions"):
                flips = ", ".join(
                    f"{tr['t_utc'][11:19]} "
                    f"(`{_fmt_num(tr['from_value'])}`→`{_fmt_num(tr['to_value'])}`)"
                    for tr in seg["transitions"][:10]
                )
                extra = (
                    f" (+{seg['total_transitions'] - 10} more)"
                    if seg.get("total_transitions", 0) > 10
                    else ""
                )
                details.append(f"- **`{label}` state flips:** {flips}{extra}")

        for name, s in feats.items():
            if s.get("cross_delivery"):
                for ds in s.get("by_delivery") or []:
                    d_label = ds.get("symbol") or ds.get("delivery")
                    _append_seq_details(f"{name} [{d_label}]", ds)
            else:
                _append_seq_details(name, s)
        if details:
            lines.append("")
            lines.append("### Turning Points & State Transitions")
            lines.extend(details)

    cond = report.get("condition")
    if cond:
        lines.append("")
        lines.append(
            f"### Condition `{cond['condition']}`: "
            f"{cond['matched_seconds']}/{cond['defined_seconds']} eligible seconds matched "
            f"({cond['total_stretches']} stretches)"
        )
        for st in cond["stretches"][:10]:
            lines.append(f"- `{st['start_utc']}` → `{st['end_utc']}` ({st['length_seconds']}s)")

    events = report.get("events") or []
    if events or m.get("events_note"):
        lines.append("")
        lines.append("### Nearby Reference Calendar Events (±30m)")
        if m.get("events_note"):
            lines.append(f"- {m['events_note']}")
        for ev in events[:15]:
            lines.append(f"- `{ev['t_utc']}` · `{ev['event']}` ({ev['status']})")

    series = report.get("series")
    if series:
        cols = m["columns"]
        lines.append("")
        lines.append(f"### Sampled Series (step={report['series_step']}s, {len(series)} rows)")
        header = "| UTC | Close | " + " | ".join(f"`{c}`" for c in cols) + " |"
        sep = "| --- | ---: | " + " | ".join("---:" for _ in cols) + " |"
        lines.extend([header, sep])
        for row in series:
            close_v = row["ohlc"][3] if row["ohlc"] else None
            cells = " | ".join(_fmt_num(row["values"][c]) for c in cols)
            lines.append(f"| `{row['t_utc'][5:19]}` | `{_fmt_num(close_v, px_digits)}` | {cells} |")

    return "\n".join(lines) + "\n"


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


def _read_annotations(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    out = []
    for line in path.read_text().splitlines():
        text = line.strip()
        if text:
            out.append(json.loads(text))
    return out


def list_annotations(
    path: Path | None = None, *, product: str | None = None, tag: str | None = None
) -> list[dict]:
    """List saved pattern annotations, newest first."""
    items = _read_annotations(ANNOTATIONS if path is None else path)
    if product:
        items = [i for i in items if i.get("product") == product]
    if tag:
        items = [i for i in items if i.get("tag") == tag]
    items.sort(key=lambda i: i.get("created_at", ""), reverse=True)
    return items


def save_annotation(payload: dict, *, path: Path | None = None, root: Path | None = None) -> dict:
    """Validate and append one developer pattern annotation on development data."""
    path = ANNOTATIONS if path is None else path
    root = STORE if root is None else root
    if not isinstance(payload, dict):
        raise ValueError("Annotation payload must be a JSON object")
    product = str(payload.get("product", "")).strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{1,8}", product):
        raise ValueError("Valid product is required")
    tag = str(payload.get("tag", "")).strip().lower()
    if not TAG_RE.fullmatch(tag):
        raise ValueError(
            "Tag must be 1..64 lowercase letters, digits, hyphens, dots, or underscores"
        )
    polarity = str(payload.get("polarity", "positive")).strip().lower()
    if polarity not in POLARITIES:
        raise ValueError(f"Polarity must be one of {POLARITIES}")
    note = str(payload.get("note", "")).strip()
    if len(note) > MAX_NOTE_CHARS:
        raise ValueError(f"Note must be at most {MAX_NOTE_CHARS} characters")
    start = parse_utc(payload["start"])
    end = parse_utc(payload["end"])
    if end <= start:
        raise ValueError("Annotation end must be after start")
    at = parse_utc(payload["at"]) if payload.get("at") is not None else end
    if not (start < at <= end):
        raise ValueError("Annotation focus `at` must fall inside (start, end]")
    candle = str(payload.get("candle") or "1m")
    if candle not in ("display", "1m", "1h"):
        raise ValueError("Choose display, 1m, or 1h candles")
    step = payload.get("step")
    step_val = int(step) if step is not None and int(step) > 0 else None
    if step_val is not None and step_val not in LEVELS:
        raise ValueError("Invalid display step")
    cols_raw = payload.get("columns") or []
    if not isinstance(cols_raw, list):
        raise ValueError("columns must be a list")
    columns = list(dict.fromkeys(str(c).strip() for c in cols_raw if str(c).strip()))
    where_raw = str(payload.get("where") or "").strip() or None
    clauses = conditions.parse(where_raw) if where_raw else None
    where = conditions.text(clauses) if clauses else None
    where_cols = conditions.names(clauses) if clauses else []
    all_cols = list(dict.fromkeys([*columns, *where_cols]))
    pins_in = payload.get("pins")
    resolved_pins = _pick_pins(root, product, pins_in if isinstance(pins_in, dict) else None)
    dataset = Dataset(root, product, resolved_pins)
    unknown = set(all_cols) - dataset.spec["features"].keys()
    if unknown:
        raise ValueError(f"Unknown inputs: {sorted(unknown)}")
    # Resolve `at` to a completed second and check its clearing date before loading values.
    located = _locate_second(dataset, at, snap="none")
    if located is None:
        raise ValueError(
            f"No completed decision second at {fmt_utc(at)} in pinned {product} dataset"
        )
    clearing_day, resolved_t, _ = located
    d = date.fromisoformat(clearing_day)
    research_dates("development", d, d)
    if not (start < resolved_t <= end):
        raise ValueError("Annotation focus `at` must fall inside (start, end]")
    # Validate all referenced peer dependencies and evaluate the saved condition before writing.
    for col in all_cols:
        if col.startswith("peer_"):
            parts = col.split("_", 2)
            if len(parts) == 3:
                peer = parts[1]
                if peer not in resolved_pins:
                    raise ValueError(f"Missing dataset pin for peer product {peer!r}")
                Dataset(root, peer, resolved_pins)
    minimal_pins = _subset_pins(resolved_pins, product, all_cols)
    point = _read_single_point(dataset, resolved_t, columns, candle, clauses, snap="none")
    if point is None:
        raise ValueError(
            f"No completed decision second at {fmt_utc(resolved_t)} in pinned {product} dataset"
        )
    raw_id = payload.get("id")
    if raw_id is not None:
        if not isinstance(raw_id, str) or not ANNOTATION_ID_RE.fullmatch(raw_id.strip()):
            raise ValueError("Invalid annotation id (use 12–32 lowercase hex characters)")
        ann_id = raw_id.strip()
    else:
        ann_id = uuid.uuid4().hex[:12]
    record = dict(
        id=ann_id,
        created_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        product=product,
        tag=tag,
        polarity=polarity,
        note=note,
        start=start,
        end=end,
        at=point["t"],
        at_utc=fmt_utc(point["t"]),
        day=point["day"],
        symbol=point["symbol"],
        candle=candle,
        step=step_val,
        columns=columns,
        where=where,
        pins=minimal_pins,
        explorer_url=build_explorer_url(
            product=product,
            start=start,
            end=end,
            columns=columns,
            candle=candle,
            step=step_val,
            at=point["t"],
            where=where,
            pins=minimal_pins,
        ),
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(".lock")
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        existing_items = _read_annotations(path)
        for existing in existing_items:
            if existing.get("id") == ann_id:
                existing_body = {k: v for k, v in existing.items() if k != "created_at"}
                incoming_body = {k: v for k, v in record.items() if k != "created_at"}
                if existing_body == incoming_body:
                    return existing
                raise Conflict(f"Annotation id {ann_id!r} already exists with different content")
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, sort_keys=True, allow_nan=False) + "\n")
    return record


def delete_annotation(annotation_id: str, *, path: Path | None = None) -> dict:
    """Remove an annotation by id atomically."""
    path = ANNOTATIONS if path is None else path
    if not ANNOTATION_ID_RE.fullmatch(annotation_id):
        raise ValueError("Invalid annotation id")
    if not path.is_file():
        raise FileNotFoundError("Annotation not found")
    lock_path = path.with_suffix(".lock")
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        items = _read_annotations(path)
        kept = [item for item in items if item.get("id") != annotation_id]
        if len(kept) == len(items):
            raise FileNotFoundError("Annotation not found")
        with tempfile.NamedTemporaryFile(
            dir=path.parent, mode="w", encoding="utf-8", delete=False
        ) as temp:
            for item in kept:
                temp.write(json.dumps(item, sort_keys=True, allow_nan=False) + "\n")
            temp_path = Path(temp.name)
        os.replace(temp_path, path)
    return dict(deleted=annotation_id, remaining=len(kept))


def compare_annotations(
    root: Path,
    tag: str,
    *,
    path: Path | None = None,
    product: str | None = None,
    columns: list[str] | tuple[str, ...] | None = None,
    pins: dict[str, str] | None = None,
    lookback_seconds: int = 300,
) -> dict:
    """Inspect all tagged examples and generalize separating features & candidate conditions.

    When `pins` is provided (e.g. from the open chart), every example is evaluated against
    those exact pins so reported coverage agrees with what Find where will match.
    """
    path = ANNOTATIONS if path is None else path
    if lookback_seconds < 0 or lookback_seconds > 86400:
        raise ValueError("lookback_seconds must be between 0 and 86400")
    items = list_annotations(path, product=product, tag=tag)
    if not items:
        raise ValueError(f"No annotations found for tag {tag!r}")
    # Union of explicit columns or columns stored on the annotations.
    if columns:
        feature_names = list(dict.fromkeys(c for c in columns if c))
    else:
        seen = [c for item in items for c in item.get("columns", [])]
        feature_names = list(dict.fromkeys(seen)) or list(DEFAULT_COMPARE_COLUMNS)

    examples = []
    discrete_names: set[str] = set()
    pin_mismatches = 0
    for item in items:
        prod = item["product"]
        saved_pins = item.get("pins") or {}
        if pins is not None:
            eval_pins = _pick_pins(root, prod, pins)
        else:
            eval_pins = _pick_pins(root, prod, saved_pins or None)
        dataset = Dataset(root, prod, eval_pins)
        valid_cols = [c for c in feature_names if c in dataset.spec["features"]]
        if pins is not None:
            saved_relevant = _subset_pins(saved_pins, prod, valid_cols)
            eval_relevant = _subset_pins(eval_pins, prod, valid_cols)
            if saved_relevant != eval_relevant:
                pin_mismatches += 1
        for c in valid_cols:
            if second_summary.is_discrete_feature(c, dataset.spec["features"][c].get("unit")):
                discrete_names.add(c)
        pt = _read_single_point(
            dataset, int(item["at"]), valid_cols, item.get("candle", "1m"), include_raw=True
        )
        values = dict(pt["values"]) if pt else {}
        raw_values = dict(pt["raw_values"]) if pt else {}
        base_eligible = bool(pt["base_eligible"]) if pt else False
        deltas = {}
        if pt and lookback_seconds > 0:
            earlier = _read_single_point(
                dataset,
                int(item["at"]) - lookback_seconds,
                valid_cols,
                item.get("candle", "1m"),
                include_raw=True,
            )
            if earlier:
                for c in valid_cols:
                    now_v, old_v = raw_values.get(c), earlier["raw_values"].get(c)
                    if now_v is not None and old_v is not None:
                        deltas[c] = round(now_v - old_v, 6)
        examples.append(
            dict(
                id=item["id"],
                product=prod,
                polarity=item["polarity"],
                at=item["at"],
                at_utc=item["at_utc"],
                symbol=pt["symbol"] if pt else item.get("symbol"),
                eligible=base_eligible,
                saved_pins=saved_pins,
                note=item.get("note", ""),
                explorer_url=item.get("explorer_url"),
                values=values,
                raw_values=raw_values,
                deltas=deltas,
            )
        )

    summary = second_summary.generalize_examples(
        examples, feature_names, discrete_names=discrete_names
    )
    public_examples = [{k: v for k, v in ex.items() if k != "raw_values"} for ex in examples]
    report = dict(
        tag=tag,
        product=product,
        lookback_seconds=lookback_seconds,
        columns=feature_names,
        evaluated_pins=(_subset_pins(pins, product, feature_names) if pins and product else pins),
        pin_mismatches=pin_mismatches,
        **summary,
        examples=public_examples,
    )
    report["markdown"] = format_comparison_markdown(report)
    return report


def format_comparison_markdown(report: dict) -> str:
    """Format a cross-example generalization summary for an AI agent."""
    c = report["counts"]
    lines = [
        f"## Pattern Comparison · `{report['tag']}`",
        (
            f"- **Tagged examples:** {c['total']} total (`{c['positive']}` positive, "
            f"`{c['negative']}` negative look-alikes, `{c['note']}` notes)"
        ),
    ]
    if report.get("evaluated_pins"):
        pins_str = json.dumps(report["evaluated_pins"], separators=(",", ":"), sort_keys=True)
        lines.append(f"- **Evaluated pins:** `{pins_str}`")
    if report.get("pin_mismatches"):
        lines.append(
            f"- **Dataset revision note:** Evaluated on the current chart pins "
            f"(`{report['pin_mismatches']}` example(s) were saved under different pins)."
        )
    if report.get("candidate_condition"):
        lines.append(f"- **Suggested candidate condition:** `{report['candidate_condition']}`")
        cov = report.get("candidate_coverage")
        if cov:
            pos_part = (
                f"`{cov['positive_matched']}/{cov['positive_defined']}` evaluable positive matched "
                f"(`{cov['positive_missing']}` missing, `{cov['positive_ineligible']}` ineligible)"
            )
            neg_part = (
                f", `{cov['negative_matched']}/{cov['negative_defined']}` evaluable negative "
                f"matched (`{cov['negative_missing']}` missing, "
                f"`{cov['negative_ineligible']}` ineligible)"
                if cov.get("negative_total")
                else ""
            )
            lines.append(f"- **Candidate coverage on tagged examples:** {pos_part}{neg_part}")
    lines.append("")
    lines.append(
        "| Input | Pos median (p25..p75) | Neg median (p25..p75) "
        "| Separation | Suggested clause (coverage) |"
    )
    lines.append("| --- | --- | --- | ---: | --- |")
    for feat in report["features"]:
        pos = feat["positive"]
        neg = feat["negative"]
        pos_str = (
            f"`{_fmt_num(pos['median'])}` "
            f"(`{_fmt_num(pos['p25'])}`..`{_fmt_num(pos['p75'])}`, n={pos['count']})"
            if pos.get("count")
            else "—"
        )
        neg_str = (
            f"`{_fmt_num(neg['median'])}` "
            f"(`{_fmt_num(neg['p25'])}`..`{_fmt_num(neg['p75'])}`, n={neg['count']})"
            if neg.get("count")
            else "—"
        )
        sep_str = f"`{feat['separation']:+.2f}`" if feat["separation"] is not None else "—"
        clause = f"`{feat['suggested_clause']}`" if feat.get("suggested_clause") else ""
        cc = feat.get("clause_coverage")
        if clause and cc:
            neg_bit = (
                f", {cc['negative_matched']}/{cc['negative_defined']} neg"
                if cc.get("negative_total")
                else ""
            )
            clause += f" ({cc['positive_matched']}/{cc['positive_defined']} pos{neg_bit})"
        lines.append(f"| `{feat['name']}` | {pos_str} | {neg_str} | {sep_str} | {clause} |")
    lines.append("")
    lines.append("### Tagged Instances")
    for ex in report["examples"]:
        note = f" — {ex['note']}" if ex.get("note") else ""
        sym = ex.get("symbol") or "—"
        lines.append(f"- `[{ex['polarity']}]` `{ex['product']}` `{ex['at_utc']}` ({sym}){note}")
    return "\n".join(lines) + "\n"
