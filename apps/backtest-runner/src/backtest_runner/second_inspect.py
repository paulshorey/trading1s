"""Agent-friendly inspection, condition search, and pattern annotations on one-second decisions."""

from __future__ import annotations

import fcntl
import json
import os
import re
import tempfile
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import numpy as np
from strategy_core import conditions, second_summary
from strategy_core.market import PX, SECOND

from . import chart_overlays
from .databento_common import ROOT
from .periods import research_dates
from .second_archive import STORE
from .second_data import LEVELS, Dataset, revisions

ANNOTATIONS = ROOT / "data/research/annotations.jsonl"
MAX_EXACT_SECONDS = 400_000
MAX_NOTE_CHARS = 2_000
MAX_TAG_CHARS = 64
TAG_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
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
    params = parse_qs(fragment, keep_blank_values=False)

    def one(key: str) -> str | None:
        values = params.get(key)
        return values[0] if values else None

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
    cols_raw = one("c") or ""
    columns = list(dict.fromkeys(c.strip() for c in cols_raw.split(",") if c.strip()))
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
    columns: list[str] | tuple[str, ...] = (),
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
    if columns:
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


def _read_exact_slice(dataset: Dataset, start: int, end: int, required: list[str], candle: str):
    """Read exact 1-second arrays across all days overlapping (start, end]."""
    start_ns = start * SECOND
    end_ns = end * SECOND
    ends_parts = []
    raw_parts = []
    candle_parts = []
    elig_parts = []
    col_parts: dict[str, list[np.ndarray]] = {k: [] for k in required}
    sessions = []
    warmup_by_day: dict[str, dict] = {}
    day_of_row = []
    symbol_of_row = []
    status_of_row = []
    reason_of_row = []
    ticks = []
    total_rows = 0

    for day, meta in dataset.spec["days"].items():
        if meta["segments"][0][0] >= end_ns or meta["segments"][-1][1] <= start_ns:
            continue
        record = dataset.day(day, required)
        mask = (record.ends > start_ns) & (record.ends <= end_ns)
        if not mask.any():
            continue
        idx = np.flatnonzero(mask)
        total_rows += len(idx)
        if total_rows > MAX_EXACT_SECONDS:
            return None
        warmup = dataset.session_warmup(day, required)
        warmup_by_day[day] = warmup
        sessions.append(
            dict(
                day=day,
                symbol=meta["symbol"],
                status=meta["status"],
                reason=meta.get("reason"),
                tick=meta["tick"],
                tick_size=meta["tick"] / PX,
                segments=[[a // SECOND, b // SECOND] for a, b in meta["segments"]],
            )
        )
        ends_parts.append(record.ends[idx] // SECOND)
        raw_parts.append(record.raw[idx])
        elig_parts.append(record.eligible[idx])
        for k in required:
            col_parts[k].append(record.values[k][idx])
        if candle in ("1m", "1h") and meta["symbol"]:
            from .second_data import columns as load_columns

            key = "candle_" + candle
            rolling = load_columns(dataset.root, dataset.product, meta, [key])[key]
            candle_parts.append(rolling[idx])
        else:
            candle_parts.append(None)
        day_of_row.extend([day] * len(idx))
        symbol_of_row.extend([meta["symbol"]] * len(idx))
        status_of_row.extend([meta["status"]] * len(idx))
        reason_of_row.extend([meta.get("reason")] * len(idx))
        ticks.append(meta["tick"])

    if not ends_parts:
        return dict(
            ends=np.empty(0, np.int64),
            raw=np.empty((0, 6), np.int64),
            candle=None,
            eligible=np.empty(0, bool),
            values={k: np.empty(0, np.float64) for k in required},
            sessions=sessions,
            warmup_by_day=warmup_by_day,
            day_of_row=day_of_row,
            symbol_of_row=symbol_of_row,
            status_of_row=status_of_row,
            reason_of_row=reason_of_row,
            tick=1,
        )
    rolling_all = None
    if candle in ("1m", "1h"):
        stacked = []
        for part, raw in zip(candle_parts, raw_parts, strict=True):
            if part is None:
                empty = np.zeros((len(raw), 6), np.int64)
                empty[:, 5] = 1
                stacked.append(empty)
            else:
                stacked.append(part)
        rolling_all = np.concatenate(stacked)
    return dict(
        ends=np.concatenate(ends_parts),
        raw=np.concatenate(raw_parts),
        candle=rolling_all,
        eligible=np.concatenate(elig_parts),
        values={k: np.concatenate(v) for k, v in col_parts.items()},
        sessions=sessions,
        warmup_by_day=warmup_by_day,
        day_of_row=day_of_row,
        symbol_of_row=symbol_of_row,
        status_of_row=status_of_row,
        reason_of_row=reason_of_row,
        tick=ticks[-1],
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
) -> dict | None:
    """Read the exact decision second <= target_t (or nearest scheduled second in the day)."""
    target_ns = target_t * SECOND
    chosen_day = None
    for day, meta in dataset.spec["days"].items():
        if meta["segments"][0][0] <= target_ns <= meta["segments"][-1][1]:
            chosen_day = day
            break
    if chosen_day is None:
        return None
    extra = conditions.names(clauses) if clauses else []
    required = list(dict.fromkeys([*columns, *extra]))
    record = dataset.day(chosen_day, required)
    pos = int(np.searchsorted(record.ends, target_ns, side="right")) - 1
    if pos < 0:
        pos = 0
    if pos >= len(record.ends):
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
            candle_ohlc = [round(float(x / PX), 8) for x in bar[:4]]
    elif printed:
        candle_ohlc = [round(float(x / PX), 8) for x in raw[:4]]
    vals = {}
    unavailable = {}
    for col in columns:
        v = _clean_float(record.values[col][pos])
        vals[col] = v
        if v is None:
            spec = dataset.spec["features"][col]
            unavailable[col] = dict(
                readiness=spec.get("readiness"),
                session_warmup=warmup.get(col),
            )
    where_match = None
    if clauses:
        match, _ = conditions.evaluate(clauses, lambda k: record.values[k][pos : pos + 1])
        where_match = bool(record.eligible[pos] and match[0])
    ready_all = bool(record.ready(columns)[pos]) if columns else bool(record.eligible[pos])
    return dict(
        t=int(record.ends[pos] // SECOND),
        t_utc=fmt_utc(int(record.ends[pos] // SECOND)),
        requested_t=int(target_t),
        day=chosen_day,
        symbol=meta["symbol"],
        status=meta["status"],
        reason=meta.get("reason"),
        covered=covered,
        printed=printed,
        eligible=ready_all,
        base_eligible=bool(record.eligible[pos]),
        raw_ohlcv=(
            dict(
                open=round(float(raw[0] / PX), 8),
                high=round(float(raw[1] / PX), 8),
                low=round(float(raw[2] / PX), 8),
                close=round(float(raw[3] / PX), 8),
                volume=int(raw[4]),
            )
            if printed
            else None
        ),
        candle_ohlc=candle_ohlc,
        values=vals,
        unavailable=unavailable,
        where_match=where_match,
    )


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
    exact = _read_exact_slice(dataset, start, end, required, candle)
    summary_resolution = 1

    if exact is not None:
        ends = exact["ends"]
        raw = exact["raw"]
        sessions = exact["sessions"]
        price_summary = second_summary.summarize_price(ends, raw, exact["tick"])
        for key in ("open_t", "high_t", "low_t", "close_t"):
            price_summary[key.removesuffix("_t") + "_utc"] = fmt_utc(price_summary[key])
        feature_summaries = {}
        for col in cols:
            spec = dataset.spec["features"][col]
            discrete = second_summary.is_discrete_feature(col, spec.get("unit"))
            summary = _format_feature_summary(
                second_summary.summarize_series(ends, exact["values"][col], discrete=discrete)
            )
            summary.update(
                unit=spec.get("unit"),
                description=spec.get("description"),
                readiness=spec.get("readiness"),
            )
            feature_summaries[col] = summary
        condition_summary = None
        if clauses and len(ends):
            match, defined = conditions.evaluate(clauses, exact["values"].__getitem__)
            elig_match = exact["eligible"] & match
            elig_defined = exact["eligible"] & defined
            starts_i, ends_i = conditions.runs(elig_match)
            stretches = [
                dict(
                    start=int(ends[int(a)]),
                    end=int(ends[int(b)]),
                    start_utc=fmt_utc(int(ends[int(a)])),
                    end_utc=fmt_utc(int(ends[int(b)])),
                    length_seconds=int(b - a + 1),
                )
                for a, b in zip(starts_i[:20], ends_i[:20], strict=True)
            ]
            defined_count = int(elig_defined.sum())
            matched_count = int(elig_match.sum())
            condition_summary = dict(
                condition=conditions.text(clauses),
                matched_seconds=matched_count,
                defined_seconds=defined_count,
                match_share=round(matched_count / defined_count, 6) if defined_count else None,
                total_stretches=len(starts_i),
                stretches=stretches,
            )
        focus_t = at if at is not None else (int(ends[-1]) if len(ends) else end)
    else:
        # Wide multi-day range: summarize at the chart bucket resolution so inspection stays fast.
        summary_resolution = max(used_step, _choose_step(end - start, 4000))
        bucketed = dataset.window(start, end, summary_resolution, cols, candle=candle)
        blocks = bucketed["blocks"]
        sessions = [
            dict(day=b["day"], symbol=b["symbol"], status=b["status"], reason=b["reason"])
            for b in blocks
        ]
        all_t = np.asarray([t for b in blocks for t in b["t"]], np.int64)
        bars = [bar for b in blocks for bar in b["ohlc"]]
        valid_bars = [
            (t, bar) for t, bar in zip(all_t.tolist(), bars, strict=True) if bar[0] is not None
        ]
        if valid_bars:
            hi_t, hi_bar = max(valid_bars, key=lambda item: item[1][1])
            lo_t, lo_bar = min(valid_bars, key=lambda item: item[1][2])
            price_summary = dict(
                scheduled_seconds=len(all_t) * summary_resolution,
                open=valid_bars[0][1][0],
                high=hi_bar[1],
                low=lo_bar[2],
                close=valid_bars[-1][1][3],
                open_t=valid_bars[0][0],
                high_t=hi_t,
                low_t=lo_t,
                close_t=valid_bars[-1][0],
                open_utc=fmt_utc(valid_bars[0][0]),
                high_utc=fmt_utc(hi_t),
                low_utc=fmt_utc(lo_t),
                close_utc=fmt_utc(valid_bars[-1][0]),
                net_change=round(valid_bars[-1][1][3] - valid_bars[0][1][0], 8),
                range_price=round(hi_bar[1] - lo_bar[2], 8),
                note=(
                    f"Window exceeded {MAX_EXACT_SECONDS}s; "
                    f"summarized at {summary_resolution}s buckets."
                ),
            )
        else:
            price_summary = dict(scheduled_seconds=0, open=None, high=None, low=None, close=None)
        feature_summaries = {}
        for col in cols:
            spec = dataset.spec["features"][col]
            discrete = second_summary.is_discrete_feature(col, spec.get("unit"))
            vals = np.asarray(
                [np.nan if v is None else float(v) for b in blocks for v in b["columns"][col]],
                np.float64,
            )
            summary = _format_feature_summary(
                second_summary.summarize_series(all_t, vals, discrete=discrete)
            )
            summary.update(
                unit=spec.get("unit"),
                description=spec.get("description"),
                readiness=spec.get("readiness"),
            )
            feature_summaries[col] = summary
        condition_summary = None
        focus_t = at if at is not None else (int(all_t[-1]) if len(all_t) else end)

    point = _read_single_point(dataset, focus_t, cols, candle, clauses)

    events_out = []
    if include_events:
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
            columns=cols,
            pins=minimal_pins,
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


def _fmt_num(val: float | int | None, digits: int = 4) -> str:
    if val is None:
        return "—"
    if isinstance(val, int):
        return str(val)
    if abs(val - round(val)) < 1e-9 and abs(val) < 1e12:
        return str(round(val))
    return f"{val:.{digits}f}".rstrip("0").rstrip(".")


def format_inspect_markdown(report: dict, *, note: str | None = None) -> str:
    """Format an inspection report as compact, paste-ready Markdown for AI collaboration."""
    m = report["meta"]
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
                f"O `{_fmt_num(o, 6)}` · H `{_fmt_num(h, 6)}` · "
                f"L `{_fmt_num(lo, 6)}` · C `{_fmt_num(c, 6)}`"
            )
        if point.get("raw_ohlcv"):
            r = point["raw_ohlcv"]
            lines.append(
                f"- **1s Raw OHLCV:** "
                f"O `{_fmt_num(r['open'], 6)}` · H `{_fmt_num(r['high'], 6)}` · "
                f"L `{_fmt_num(r['low'], 6)}` · C `{_fmt_num(r['close'], 6)}` · V `{r['volume']}`"
            )
        if point.get("where_match") is not None:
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

    price = report.get("price") or {}
    if price.get("open") is not None:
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
            f"- **Open:** `{_fmt_num(price['open'], 6)}` @ `{price.get('open_utc')}` · "
            f"**Close:** `{_fmt_num(price['close'], 6)}` @ `{price.get('close_utc')}` · "
            f"**Net:** `{_fmt_num(price.get('net_change'), 6)}`{net_ticks}"
        )
        lines.append(
            f"- **High:** `{_fmt_num(price['high'], 6)}` @ `{price.get('high_utc')}` · "
            f"**Low:** `{_fmt_num(price['low'], 6)}` @ `{price.get('low_utc')}` · "
            f"**Range:** `{_fmt_num(price.get('range_price'), 6)}`{rng_ticks}"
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
        lines.append("### Window Input Behavior")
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
        for name, s in feats.items():
            if s.get("turning_points"):
                seq = " → ".join(
                    f"{tp['relation'] or tp['kind']} {_fmt_num(tp['value'], 2)} "
                    f"@ {tp['t_utc'][11:19]}"
                    for tp in s["turning_points"]
                )
                details.append(f"- **`{name}` swings:** {seq}")
            if s.get("transitions"):
                flips = ", ".join(
                    f"{tr['t_utc'][11:19]} "
                    f"(`{_fmt_num(tr['from_value'])}`→`{_fmt_num(tr['to_value'])}`)"
                    for tr in s["transitions"][:10]
                )
                extra = (
                    f" (+{s['total_transitions'] - 10} more)"
                    if s.get("total_transitions", 0) > 10
                    else ""
                )
                details.append(f"- **`{name}` state flips:** {flips}{extra}")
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
    if events:
        lines.append("")
        lines.append("### Nearby Reference Calendar Events (±30m)")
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
            lines.append(f"| `{row['t_utc'][5:19]}` | `{_fmt_num(close_v, 6)}` | {cells} |")

    return "\n".join(lines) + "\n"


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
) -> dict:
    """Find stretches where a condition holds on eligible one-second decisions."""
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

    all_stretches: list[dict] = []
    matched_seconds = 0
    defined_seconds = 0
    matched_dates: set[str] = set()

    for day, meta in sorted(dataset.spec["days"].items()):
        if start_day and day < start_day:
            continue
        if end_day and day > end_day:
            continue
        if meta["status"] != "active":
            continue
        rows = dataset.day(day, req_cols)
        match, defined = conditions.evaluate(clauses, rows.values.__getitem__)
        elig_match = rows.eligible & match
        elig_defined = rows.eligible & defined
        defined_seconds += int(elig_defined.sum())
        day_matched = int(elig_match.sum())
        if not day_matched:
            continue
        matched_seconds += day_matched
        matched_dates.add(day)
        starts_i, ends_i = conditions.runs(elig_match)
        for a, b in zip(starts_i.tolist(), ends_i.tolist(), strict=True):
            t0 = int(rows.ends[a] // SECOND)
            t1 = int(rows.ends[b] // SECOND)
            all_stretches.append(
                dict(
                    day=day,
                    symbol=meta["symbol"],
                    start=t0,
                    end=t1,
                    start_utc=fmt_utc(t0),
                    end_utc=fmt_utc(t1),
                    length_seconds=int(b - a + 1),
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
            )

    next_match = (
        next((s for s in all_stretches if s["start"] > after), None) if after is not None else None
    )
    prev_match = (
        next((s for s in reversed(all_stretches) if s["start"] < before), None)
        if before is not None
        else None
    )
    return dict(
        product=product,
        condition=canonical,
        pins=minimal_pins,
        total_stretches=len(all_stretches),
        matched_seconds=matched_seconds,
        defined_seconds=defined_seconds,
        matched_dates=len(matched_dates),
        next=next_match,
        prev=prev_match,
        stretches=all_stretches[:limit],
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
    path: Path = ANNOTATIONS, *, product: str | None = None, tag: str | None = None
) -> list[dict]:
    """List saved pattern annotations, newest first."""
    items = _read_annotations(path)
    if product:
        items = [i for i in items if i.get("product") == product]
    if tag:
        items = [i for i in items if i.get("tag") == tag]
    items.sort(key=lambda i: i.get("created_at", ""), reverse=True)
    return items


def save_annotation(payload: dict, *, path: Path = ANNOTATIONS, root: Path = STORE) -> dict:
    """Validate and append one developer pattern annotation on development data."""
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
    where = str(payload.get("where") or "").strip() or None
    if where:
        where = conditions.text(conditions.parse(where))
    pins_in = payload.get("pins")
    resolved_pins = _pick_pins(root, product, pins_in if isinstance(pins_in, dict) else None)
    dataset = Dataset(root, product, resolved_pins)
    unknown = set(columns) - dataset.spec["features"].keys()
    if unknown:
        raise ValueError(f"Unknown inputs: {sorted(unknown)}")
    # Verify that the annotated date lies strictly in the development period.
    at_day = datetime.fromtimestamp(at, UTC).date()
    research_dates("development", at_day, at_day)
    point = _read_single_point(dataset, at, columns, candle)
    if point is not None:
        d = date.fromisoformat(point["day"])
        research_dates("development", d, d)
    minimal_pins = _subset_pins(resolved_pins, product, columns)
    record = dict(
        id=uuid.uuid4().hex[:12],
        created_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        product=product,
        tag=tag,
        polarity=polarity,
        note=note,
        start=start,
        end=end,
        at=point["t"] if point else at,
        at_utc=fmt_utc(point["t"] if point else at),
        day=point["day"] if point else at_day.isoformat(),
        symbol=point["symbol"] if point else None,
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
            at=point["t"] if point else at,
            where=where,
            pins=minimal_pins,
        ),
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(".lock")
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, sort_keys=True, allow_nan=False) + "\n")
    return record


def delete_annotation(annotation_id: str, *, path: Path = ANNOTATIONS) -> dict:
    """Remove an annotation by id atomically."""
    if not re.fullmatch(r"[a-f0-9]{12}", annotation_id):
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
    path: Path = ANNOTATIONS,
    product: str | None = None,
    columns: list[str] | tuple[str, ...] | None = None,
    lookback_seconds: int = 300,
) -> dict:
    """Inspect all tagged examples and generalize separating features & candidate conditions."""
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
    for item in items:
        prod = item["product"]
        pins = _pick_pins(root, prod, item.get("pins"))
        dataset = Dataset(root, prod, pins)
        valid_cols = [c for c in feature_names if c in dataset.spec["features"]]
        for c in valid_cols:
            if second_summary.is_discrete_feature(c, dataset.spec["features"][c].get("unit")):
                discrete_names.add(c)
        pt = _read_single_point(dataset, int(item["at"]), valid_cols, item.get("candle", "1m"))
        values = dict(pt["values"]) if pt else {}
        deltas = {}
        if pt and lookback_seconds > 0:
            earlier = _read_single_point(
                dataset, int(item["at"]) - lookback_seconds, valid_cols, item.get("candle", "1m")
            )
            if earlier:
                for c in valid_cols:
                    now_v, old_v = values.get(c), earlier["values"].get(c)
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
                note=item.get("note", ""),
                explorer_url=item.get("explorer_url"),
                values=values,
                deltas=deltas,
            )
        )

    summary = second_summary.generalize_examples(
        examples, feature_names, discrete_names=discrete_names
    )
    report = dict(
        tag=tag,
        product=product,
        lookback_seconds=lookback_seconds,
        columns=feature_names,
        **summary,
        examples=examples,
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
    if report.get("candidate_condition"):
        lines.append(f"- **Suggested candidate condition:** `{report['candidate_condition']}`")
    lines.append("")
    lines.append(
        "| Input | Pos median (p25..p75) | Neg median (p25..p75) | Separation | Suggested clause |"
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
        lines.append(f"| `{feat['name']}` | {pos_str} | {neg_str} | {sep_str} | {clause} |")
    lines.append("")
    lines.append("### Tagged Instances")
    for ex in report["examples"]:
        note = f" — {ex['note']}" if ex.get("note") else ""
        sym = ex.get("symbol") or "—"
        lines.append(f"- `[{ex['polarity']}]` `{ex['product']}` `{ex['at_utc']}` ({sym}){note}")
    return "\n".join(lines) + "\n"
