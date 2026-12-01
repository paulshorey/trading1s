"""Historical activity evidence from dated outright bars, on a UTC wall clock."""

import json
import re
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
from strategy_core.market import MONTH_CODES, SECOND

from .bar_archive import jobs, open_job, read_job
from .databento_common import to_ns
from .session_pilot import day_batches, digest
from .source_edition import read_edition

DAY = timedelta(days=1)


def stamp(ns):
    return datetime.fromtimestamp(int(ns) // SECOND, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def outright_seconds(product, day, rows, mappings):
    """Aggregate activity by second only after classifying every observed instrument."""
    ids, groups = np.unique(rows["instrument_id"], return_inverse=True)
    pattern = re.compile(re.escape(product) + rf"[{MONTH_CODES}]\d{{1,2}}")
    selected = []
    for iid in ids:
        names = {symbol for start, end, symbol in mappings.get(int(iid), ()) if start <= day < end}
        if len(names) != 1:
            raise ValueError(f"Expected one dated mapping for instrument {iid} on {day}")
        selected.append(bool(pattern.fullmatch(names.pop())))
    bars = rows[np.asarray(selected)[groups]]
    times = bars["ts_event"].astype(np.int64)
    if np.any(times % SECOND) or np.any(bars["volume"] == 0):
        raise ValueError(f"Invalid outright bar on {day}")
    if len(np.unique(bars[["instrument_id", "ts_event"]])) != len(bars):
        raise ValueError(f"Duplicate outright bar on {day}")
    return np.unique(times), len(bars)


def gap(start, end, window_start, window_end, conditions):
    first = date.fromisoformat(stamp(start)[:10])
    last = date.fromisoformat(stamp(end - SECOND)[:10])
    return dict(
        kind="no_record_gap",
        start_utc=stamp(start),
        end_exclusive_utc=stamp(end),
        seconds=(end - start) // SECOND,
        touches_range_start=start == window_start,
        touches_range_end=end == window_end,
        dataset_conditions=sorted(
            {
                conditions.get(str(first + i * DAY), "unknown")
                for i in range((last - first).days + 1)
            }
        ),
    )


def calendar_segments(path, product, start, end):
    if path is None:
        return []
    edition, _, _, _ = read_edition(path)
    if edition["product"] != product:
        raise ValueError("Calendar edition is for a different product")
    segments = []
    for day, intervals in sorted(edition["sessions"].items()):
        for opening, closing in intervals:
            lo, hi = to_ns(opening), to_ns(closing)
            if not start <= lo < hi <= end:
                raise ValueError("Requested UTC range must cover the entire calendar edition")
            segments.append(
                dict(
                    kind="scheduled_segment",
                    trade_date=day,
                    scheduled_open_utc=stamp(lo),
                    scheduled_close_utc=stamp(hi),
                    first_bar_utc=None,
                    last_bar_utc=None,
                    observed_seconds=0,
                )
            )
    return segments


def activity_report(product, first, end_exclusive, min_gap=900, edition_path=None):
    """Yield one header, UTC days, gaps, optional scheduled segments, and a completion row."""
    if first >= end_exclusive or min_gap < 1:
        raise ValueError("Supply a nonempty UTC date range and a positive minimum gap")
    start, end = to_ns(str(first)), to_ns(str(end_exclusive))
    matches = [
        j
        for j in jobs()
        if j["product"] == product and to_ns(j["start"]) < end and to_ns(j["end_exclusive"]) > start
    ]
    if (
        len(matches) != 1
        or to_ns(matches[0]["start"]) > start
        or to_ns(matches[0]["end_exclusive"]) < end
    ):
        raise ValueError("Expected one source job covering the complete requested range")
    folder = Path(matches[0]["file"]).parent
    job = read_job(folder, verify=True)
    files = json.loads((folder / "manifest.json").read_text())["files"]
    conditions = {
        r["date"]: r["condition"] for r in json.loads((folder / "condition.json").read_text())
    }
    segments = calendar_segments(edition_path, product, start, end)
    store = open_job(job)
    mappings = defaultdict(list)
    for symbol, intervals in store.mappings.items():
        for interval in intervals:
            mappings[int(interval["symbol"])].append(
                (interval["start_date"], interval["end_date"], symbol)
            )
    yield dict(
        kind="activity_audit",
        version=1,
        product=product,
        job_id=job["job_id"],
        source_hashes={f["filename"]: f["hash"] for f in files},
        start_utc=stamp(start),
        end_exclusive_utc=stamp(end),
        min_gap_seconds=min_gap,
        calendar_edition_sha256=digest(edition_path) if edition_path else None,
    )
    batches = iter(day_batches(store, job, start, end))
    batch = next(batches, None)
    after_last = start
    total = 0
    segment_idx = 0
    within_edition = 0
    if segments:
        extent = [
            to_ns(segments[0]["scheduled_open_utc"]),
            to_ns(segments[-1]["scheduled_close_utc"]),
        ]
    for offset in range((end_exclusive - first).days):
        day = first + offset * DAY
        times = np.empty(0, dtype=np.int64)
        count = 0
        if batch is not None and batch[0] == day:
            times, count = outright_seconds(product, day, batch[1], mappings)
            batch = next(batches, None)
        yield dict(
            kind="utc_day",
            date=str(day),
            dataset_condition=conditions.get(str(day), "unknown"),
            observed_seconds=len(times),
            outright_bars=count,
            first_bar_utc=stamp(times[0]) if len(times) else None,
            last_bar_utc=stamp(times[-1]) if len(times) else None,
        )
        if not len(times):
            continue
        total += len(times)
        starts = np.r_[after_last, times[:-1] + SECOND]
        for i in np.flatnonzero(times - starts >= min_gap * SECOND):
            yield gap(int(starts[i]), int(times[i]), start, end, conditions)
        after_last = int(times[-1]) + SECOND
        if segments:
            left, right = times.searchsorted(extent)
            within_edition += int(right - left)
        # A venue segment may span UTC midnight or contain no observed bar at all.
        while segment_idx < len(segments):
            segment = segments[segment_idx]
            lo, hi = to_ns(segment["scheduled_open_utc"]), to_ns(segment["scheduled_close_utc"])
            if lo > times[-1]:
                break
            left, right = times.searchsorted([lo, hi])
            if right > left:
                segment["first_bar_utc"] = segment["first_bar_utc"] or stamp(times[left])
                segment["last_bar_utc"] = stamp(times[right - 1])
                segment["observed_seconds"] += int(right - left)
            if hi > times[-1]:
                break
            segment_idx += 1
    if end - after_last >= min_gap * SECOND:
        yield gap(after_last, end, start, end, conditions)
    yield from segments
    summary = dict(kind="complete", observed_seconds=total)
    if segments:
        summary["observed_seconds_between_segments"] = within_edition - sum(
            s["observed_seconds"] for s in segments
        )
    yield summary
