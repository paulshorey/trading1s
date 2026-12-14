"""Agent-friendly point/window inspection and Markdown formatting on one-second decisions."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from strategy_core import conditions, second_summary
from strategy_core.market import PX, SECOND

from . import chart_overlays, second_pivots
from .second_annotations import (
    ANNOTATION_ID_RE,
    ANNOTATIONS,
    DEFAULT_COMPARE_COLUMNS,
    MAX_NOTE_CHARS,
    MAX_TAG_CHARS,
    POLARITIES,
    TAG_RE,
    _read_annotations,
    compare_annotations,
    delete_annotation,
    format_comparison_markdown,
    list_annotations,
    save_annotation,
)
from .second_archive import STORE
from .second_data import LEVELS, Dataset, calendar_edition
from .second_find import (
    _day_condition_runs,
    _make_stretch,
    find_condition,
)
from .second_urls import (
    _choose_step,
    _clean_float,
    _fmt_num,
    _pick_pins,
    _price_digits,
    _select_pins,
    _subset_pins,
    build_explorer_url,
    fmt_utc,
    normalize_selected_columns,
    parse_derived_pivots,
    parse_explorer_url,
    parse_pivot_frame,
    parse_pivot_sensitivity,
    parse_run_id,
    parse_utc,
)

MAX_EXACT_SECONDS = 400_000

__all__ = [
    "ANNOTATIONS",
    "ANNOTATION_ID_RE",
    "DEFAULT_COMPARE_COLUMNS",
    "MAX_EXACT_SECONDS",
    "MAX_NOTE_CHARS",
    "MAX_TAG_CHARS",
    "POLARITIES",
    "STORE",
    "TAG_RE",
    "_choose_step",
    "_clean_float",
    "_day_condition_runs",
    "_fmt_num",
    "_format_feature_summary",
    "_locate_second",
    "_make_stretch",
    "_pick_pins",
    "_price_digits",
    "_read_annotations",
    "_read_single_point",
    "_stream_window",
    "_subset_pins",
    "build_explorer_url",
    "compare_annotations",
    "delete_annotation",
    "find_condition",
    "fmt_utc",
    "format_comparison_markdown",
    "format_inspect_markdown",
    "inspect_window",
    "list_annotations",
    "parse_explorer_url",
    "parse_utc",
    "read_point",
    "save_annotation",
]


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
            match, defined = record.evaluate(clauses, rows=idx)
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
        match, defined = record.evaluate(clauses, rows=np.array([pos]))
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
        delivery=meta.get("delivery"),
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
    cols = normalize_selected_columns(columns, None)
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
    pivots: int | None = None,
    pivot_sensitivity: float | int | str | None = None,
    derived_pivots: str | None = None,
    run: str | None = None,
    include_events: bool = True,
    include_series: bool = False,
    max_rows: int = 120,
    origin: str = "",
) -> dict:
    """Return a structured, agent-readable snapshot of a UTC window and focus decision second."""
    if end <= start:
        raise ValueError("End timestamp must be after start timestamp")
    if at is not None and int(at) > int(end):
        raise ValueError("Focus timestamp `at` cannot be after window `end`")
    if candle not in ("display", "1m", "1h"):
        raise ValueError("Choose display, 1m, or 1h candles")
    pivots_val = parse_pivot_frame(pivots)
    pvs_val = parse_pivot_sensitivity(pivot_sensitivity)
    dpv_val = parse_derived_pivots(derived_pivots)
    run_val = parse_run_id(run)
    resolved_pins = _pick_pins(root, product, pins)
    dataset = Dataset(root, product, resolved_pins)
    cols = normalize_selected_columns(
        columns,
        dpv_val,
        available_features=dataset.spec["features"],
        allow_unavailable_derived=True,
    )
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

    pivots_summary: dict[str, dict] | None = None
    if pivots_val is not None or dpv_val is not None:
        eff_sens = pvs_val if pvs_val is not None else 1.0

        def _summarize_pivots(payload: dict) -> dict:
            enriched = [
                {
                    **p,
                    "extreme_utc": fmt_utc(p["extreme_t"]),
                    "confirmed_utc": fmt_utc(p["confirmed_t"]),
                }
                for p in payload.get("pivots") or ()
            ]
            prov = payload.get("provisional")
            if isinstance(prov, dict):
                prov = {
                    **prov,
                    "extreme_utc": fmt_utc(prov.get("extreme_t")),
                    "asof_utc": fmt_utc(prov.get("asof_t")),
                }
            trend_obj = payload.get("trend")
            latest_trend = None
            if isinstance(trend_obj, dict) and trend_obj.get("v"):
                latest_trend = trend_obj["v"][-1]
            return dict(
                series=payload["series"],
                frame=payload["frame"],
                sensitivity=payload.get("sensitivity", 1.0),
                source=payload.get("source"),
                available=payload.get("available", False),
                total=payload.get("total", len(enriched)),
                truncated=payload.get("truncated", False),
                pivots=enriched,
                provisional=prov,
                latest_trend=latest_trend,
            )

        pivots_summary = {}
        if pivots_val is not None:
            pivots_summary["price"] = _summarize_pivots(
                second_pivots.window_pivots(
                    dataset,
                    start,
                    end,
                    frame=pivots_val,
                    series="price",
                    sensitivity=eff_sens,
                    limit=120,
                    keep="tail",
                )
            )
        if dpv_val is not None:
            pivots_summary[dpv_val] = _summarize_pivots(
                second_pivots.window_pivots(
                    dataset,
                    start,
                    end,
                    frame=pivots_val or 15,
                    series=dpv_val,
                    sensitivity=eff_sens,
                    limit=120,
                    keep="tail",
                )
            )

    minimal_pins = _select_pins(resolved_pins, product, required, preserve_all=run_val is not None)
    url_dpv = dpv_val if (dpv_val is not None and dpv_val in dataset.spec["features"]) else None
    url_pvs = pvs_val if (pivots_val is not None or url_dpv is not None) else None
    explorer_url = build_explorer_url(
        product=product,
        start=start,
        end=end,
        columns=cols,
        candle=candle,
        step=step,
        at=point["t"] if point else at,
        where=conditions.text(clauses) if clauses else None,
        pivots=pivots_val,
        pivot_sensitivity=url_pvs,
        derived_pivots=url_dpv,
        run=run_val,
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
            pivots=pivots_val,
            pivot_sensitivity=pvs_val,
            derived_pivots=dpv_val,
            run=run_val,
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
        pivots=pivots_summary,
        events=events_out,
        series_step=series_step,
        series=series_rows,
    )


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

    pivots_map = report.get("pivots") or {}
    if pivots_map:

        def _fmt_piv_ts(utc_text: str | None) -> str:
            return (utc_text or "")[:19]

        lines.append("")
        lines.append("### Causal Pivots")
        for key, pdata in pivots_map.items():
            sens = pdata.get("sensitivity", 1.0)
            sens_label = f"{sens:g}×"
            digits = px_digits if key == "price" else 4
            if key == "price":
                title = f"Price ({pdata.get('frame')}m, {sens_label})"
            else:
                title = f"`{key}` (raw, {sens_label})"
            if not pdata.get("available"):
                lines.append(f"- **{title}:** unavailable on this dataset revision")
                continue
            items = pdata.get("pivots") or []
            parts: list[str] = []
            if items:
                shown = items[-12:]
                total_count = int(pdata.get("total", len(items)))
                omitted = max(0, total_count - len(shown))
                prefix = f"(+{omitted} earlier) " if omitted > 0 else ""
                seq_items = []
                show_contract = len({p.get("symbol") for p in shown if p.get("symbol")}) > 1
                prev_sym: str | None = None
                for p in shown:
                    cls_v = p.get("classification")
                    is_high = p.get("side") == "high"
                    if cls_v is None:
                        tag = "H" if is_high else "L"
                    elif cls_v == 0:
                        tag = "EH" if is_high else "EL"
                    else:
                        tag = ("H" if cls_v > 0 else "L") + ("H" if is_high else "L")
                    ext_s = _fmt_piv_ts(p.get("extreme_utc"))
                    conf_s = _fmt_piv_ts(p.get("confirmed_utc"))
                    sym = p.get("symbol")
                    sym_prefix = ""
                    if show_contract and sym and sym != prev_sym:
                        sym_prefix = f"[{sym}] "
                        prev_sym = sym
                    seq_items.append(
                        f"{sym_prefix}{tag} `{_fmt_num(p.get('level'), digits)}` @ `{ext_s}` "
                        f"(conf `{conf_s}`)"
                    )
                parts.append(prefix + " → ".join(seq_items))
            else:
                parts.append("0 confirmed in window")
            prov = pdata.get("provisional")
            if isinstance(prov, dict) and prov.get("level") is not None:
                pct = round(max(0.0, min(1.0, float(prov.get("progress") or 0.0))) * 100)
                ext_s = _fmt_piv_ts(prov.get("extreme_utc"))
                rem = prov.get("reversal_remaining")
                rem_note = f"; rem `{_fmt_num(rem, digits)}`" if rem is not None else ""
                parts.append(
                    f"developing {prov['side']} `{_fmt_num(prov['level'], digits)}` @ `{ext_s}` "
                    f"({pct}% max rev to confirm{rem_note})"
                )
            if pdata.get("latest_trend") is not None:
                tr = int(pdata["latest_trend"])
                parts.append(f"trend `{tr:+d}`" if tr != 0 else "trend `0`")
            lines.append(f"- **{title}:** " + "; ".join(parts))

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
