"""Build immutable one-second decision partitions from verified native delivery bars."""

import fcntl
import json
import os
import tempfile
from dataclasses import asdict
from datetime import date
from functools import cache
from pathlib import Path

import numpy as np
from strategy_core import (
    calendar_features,
    decision_structure,
    kernels,
    market,
    native_pivots,
    state,
    swings,
)
from strategy_core import reference_calendar as rc
from strategy_core import second_features as core
from strategy_core.market import SECOND
from strategy_core.state import export_state, import_state

from . import (
    bar_archive,
    databento_common,
    decision_view,
    gc_roll,
    reference_clocks,
    reference_source,
    session_pilot,
    source_edition,
)
from .databento_common import ROOT
from .decision_view import native_seconds, session_clock, verified_source
from .feature_archive import fingerprint
from .gc_roll import front_table
from .panel import PEERS
from .periods import research_dates
from .reference_clocks import checked_segments
from .reference_source import lead_cutoff
from .session_pilot import digest

STORE = ROOT / "data/research/seconds"
FORMAT = "decision-seconds.v1"


@cache
def specification(product):
    local = {k: asdict(v) for k, v in core.inventory().items()}
    for peer in PEERS.get(product, ()):
        for m in core.MOMENTUM:
            local[f"peer_{peer}_mom_{m}"] = dict(
                local[f"mom_{m}"],
                description=f"{peer} {m}-minute momentum",
                readiness=f"Same completed second in an eligible {peer} delivery",
            )
    events = [e for e in rc.event_types() if rc.applies(e, product)]
    for name, unit in calendar_features.columns(events).items():
        local[name] = dict(
            unit=unit,
            description=f"Reference calendar · {name}",
            readiness="Inside the pinned calendar coverage",
        )
    return local


@cache
def calendar_intervals(product):
    return np.array(
        [
            (int(s.open.timestamp()) * SECOND, int(s.close.timestamp()) * SECOND)
            for s in rc.segments(product, rc.FIRST, rc.LAST)
        ],
        np.int64,
    )


def roll_day(row, incumbent, pending, cutoffs, following):
    """Decide before today's open using yesterday's evidence and already dated cutoffs."""
    preferred = row["selected"]
    if not preferred:
        return incumbent, None, None, "abstain"
    candidates = [c for c in row["candidates"] if c["reason"] == "eligible"]
    eligible = {c["symbol"]: c for c in candidates}
    if pending in eligible:
        return pending, None, pending, "post_roll"
    if incumbent is None:
        incumbent = preferred["symbol"]
    if incumbent not in eligible:
        # No late hold of a delivery after its cutoff. Block this entire session
        # before selecting the replacement, even after an unexpected loss of evidence.
        return incumbent, preferred["symbol"], None, "pre_roll"
    old = eligible[incumbent]
    alternatives = [
        c
        for c in candidates
        if c["delivery"] > old["delivery"]
        and (following is None or following < cutoffs.get(c["symbol"], "9999"))
    ]
    expires = following is not None and following >= cutoffs.get(incumbent, "9999")
    if expires or preferred["delivery"] > old["delivery"]:
        candidate = min(
            alternatives, key=lambda c: (-c["prior_volume"], c["delivery"]), default=None
        )
        return incumbent, candidate["symbol"] if candidate else None, incumbent, "pre_roll"
    return incumbent, None, incumbent, "active"


def _json(path, data):
    path.write_text(json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n")


def build(sources, destination=STORE, through=None):
    if not sources:
        raise ValueError("No development sources")
    first = verified_source(sources[0])
    root = destination / first[1]["product"]
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".writer").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _build(sources, root, through, first)


def _build(sources, root, through, first_source):
    streams = {}
    days = {}
    previous = prior_info = prior_parts = prior_mappings = None
    incumbent = pending = incumbent_month = product = None
    contracts = rc.contracts()
    edition = rc.edition()
    code = {
        Path(p).name: digest(Path(p))
        for p in (
            __file__,
            core.__file__,
            kernels.__file__,
            native_pivots.__file__,
            swings.__file__,
            decision_structure.__file__,
            calendar_features.__file__,
            rc.__file__,
            market.__file__,
            state.__file__,
            bar_archive.__file__,
            databento_common.__file__,
            decision_view.__file__,
            gc_roll.__file__,
            reference_clocks.__file__,
            reference_source.__file__,
            session_pilot.__file__,
            source_edition.__file__,
        )
    }
    previous_end = None
    by_source = []
    for source_index, source in enumerate(sources):
        m, front, parts, mappings = verified_source(source) if source_index else first_source
        if product and product != front["product"]:
            raise ValueError("Supply contiguous sources for the same product")
        product = front["product"]
        source_days = sorted(m["sessions"])
        stop = min(through or source_days[-1], source_days[-1])
        if stop < source_days[0]:
            break
        research_dates("development", date.fromisoformat(source_days[0]), date.fromisoformat(stop))
        ref = m.get("reference")
        if ref and ref.get("reference_edition", edition) != edition:
            raise ValueError("Reference edition differs from source")
        checked_segments(product, m["sessions"])
        source_id = digest(source / "manifest.json")
        by_source.append(source_id)
        all_days = sorted({str(s.trade_date) for s in rc.segments(product, rc.FIRST, rc.LAST)})
        cutoffs = {
            c["symbol"]: str(lead_cutoff(product, c))
            for c in contracts
            if c["product"] == product
            and source_days[0][:4] <= c["last_trade"][:4] <= str(int(source_days[-1][:4]) + 2)
        }
        if ref:
            cutoffs = {}
            cutoffs.update({s: v["exclude_from"] for s, v in ref["deliveries"].items()})
        for original in front["sessions"]:
            day = original["trade_date"]
            if day > stop:
                break
            info = m["sessions"][day]
            ends = session_clock(info)
            first = info["first_ordinal"]
            if previous and (
                first != previous_end or previous != all_days[all_days.index(day) - 1]
            ):
                raise ValueError("Nonconsecutive source partitions")
            day_parts = [v for (d, _), v in parts.items() if d == day]
            row = original
            if previous:
                row = front_table(
                    {previous: prior_info, day: info},
                    prior_parts,
                    mappings,
                    edition=ref,
                    incumbent=incumbent_month,
                    previous_mappings=prior_mappings,
                )["sessions"][-1]
            index = all_days.index(day)
            following = all_days[index + 1] if index + 1 < len(all_days) else None
            old = incumbent
            incumbent, pending, symbol, status = roll_day(
                row, incumbent, pending, cutoffs, following
            )
            month = next(
                (c["delivery"] for c in row["candidates"] if c["symbol"] == incumbent),
                incumbent_month,
            )
            incumbent_month = month
            tick = rc.product_term(product, date.fromisoformat(day))[1]
            key = fingerprint(
                [
                    FORMAT,
                    code,
                    edition,
                    source_id,
                    previous and days[previous]["id"],
                    day,
                    tick,
                    status,
                    symbol,
                    pending,
                ]
            )
            folder = root / key
            if folder.exists():
                meta = json.loads((folder / "day.json").read_text())
                if (
                    not (folder / "rows.npz").is_file()
                    or not (folder / "state.npz").is_file()
                    or not (folder / "pivots.npz").is_file()
                    or not isinstance(meta.get("rows_sha"), str)
                    or not isinstance(meta.get("state_sha"), str)
                    or not isinstance(meta.get("pivots_sha"), str)
                    or digest(folder / "rows.npz") != meta["rows_sha"]
                    or digest(folder / "state.npz") != meta["state_sha"]
                    or digest(folder / "pivots.npz") != meta["pivots_sha"]
                ):
                    raise ValueError("Corrupt decision partition")
                # Restore only the final cached day before processing new data.
                streams = None
            else:
                if streams is None:
                    streams = {}
                    last = days[previous]
                    with np.load(root / last["id"] / "state.npz", allow_pickle=False) as saved:
                        for delivery in last["warmed"]:
                            stream = core.Delivery(last["tick"])
                            import_state(stream, saved, delivery + "/")
                            streams[delivery] = stream
                with tempfile.TemporaryDirectory(dir=root) as tmp:
                    stage = Path(tmp) / "build"
                    stage.mkdir()
                    chosen = {}
                    chosen_pivots = {}
                    opens = {}
                    active = {}
                    checkpoints = {}
                    for part in day_parts:
                        name = part["symbol"]
                        delivery = part["delivery_month"]
                        if not ref and delivery not in front["delivery_evidence"]:
                            continue
                        if name not in cutoffs:
                            continue
                        raw, ids = native_seconds(
                            source, part, name, ends, info["utc_conditions"], mappings
                        )
                        if name != symbol:
                            printed = np.flatnonzero((raw[:, 4] > 0) & (raw[:, 5] == 0))
                            if len(printed):
                                i = printed[0]
                                opens[delivery] = [int(i), int(raw[i, 0])]
                        if day >= cutoffs[name]:
                            continue
                        stream = streams.get(delivery)
                        if stream is None or stream.tick != tick:
                            stream = core.Delivery(tick)
                        values, windows = stream.advance(raw, ends, first)
                        stream.close_session(raw[:, 4].sum(), not raw[:, 5].any())
                        active[delivery] = stream
                        checkpoints.update(export_state(stream, delivery + "/"))
                        if name == symbol:
                            chosen = dict(
                                raw=raw,
                                instrument_id=ids,
                                **values,
                                candle_1m=windows[1],
                                candle_1h=windows[60],
                            )
                            chosen_pivots = {k: v.copy() for k, v in stream.last_pivots.items()}
                    if symbol and not chosen:
                        raise ValueError(f"Missing selected contract partition on {day}: {symbol}")
                    if not chosen_pivots:
                        chosen_pivots = {
                            f"{series}_{side}_{m}": np.empty(0, dtype=native_pivots.RECORD)
                            for series in ("price", "rsi")
                            for side in ("high", "low")
                            for m in core.FRAMES
                        }
                    np.savez_compressed(stage / "rows.npz", **chosen)
                    np.savez_compressed(stage / "state.npz", **checkpoints)
                    np.savez_compressed(stage / "pivots.npz", **chosen_pivots)
                    streams = active
                    meta = dict(
                        id=key,
                        day=day,
                        first=first,
                        segments=info["intervals"],
                        symbol=symbol,
                        delivery=incumbent_month if symbol else None,
                        status=status,
                        previous=old,
                        pending=pending,
                        reason=row["reason"],
                        first_other_opens=opens,
                        tick=tick,
                        warmed=sorted(active),
                        rows_sha=digest(stage / "rows.npz"),
                        state_sha=digest(stage / "state.npz"),
                        pivots_sha=digest(stage / "pivots.npz"),
                    )
                    _json(stage / "day.json", meta)
                    stage.rename(folder)
            days[day] = meta
            previous, prior_info, prior_parts, prior_mappings = day, info, day_parts, mappings
            previous_end = first + len(ends)
    if not days:
        raise ValueError("No development sessions")
    manifest = dict(
        format=FORMAT,
        product=product,
        edition=edition,
        code=code,
        sources=by_source,
        features=specification(product),
        days=days,
    )
    revision = fingerprint(manifest)
    target = root / (revision + ".json")
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as temp:
        path = Path(temp.name)
    _json(path, manifest)
    os.replace(path, target)
    with tempfile.NamedTemporaryFile(dir=root, mode="w", delete=False) as temp:
        temp.write(revision)
    os.replace(temp.name, root / "current")
    return target
