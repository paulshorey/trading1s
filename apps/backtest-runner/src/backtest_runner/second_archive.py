"""Build immutable one-second decision partitions from verified native delivery bars."""

import fcntl
import json
import os
import shutil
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
STORAGE_FORMATS = ("npz", "parquet")
CHECKPOINT_MODES = ("all", "periodic")
MATRIX_COLUMNS = ("raw", "candle_1m", "candle_1h")
EXACT_INT64_COLUMNS = ("instrument_id",)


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


def _rows_filename(storage):
    if storage == "npz":
        return "rows.npz"
    if storage == "parquet":
        return "rows.parquet"
    raise ValueError(f"Unknown storage format: {storage!r}")


def _write_rows_parquet(path, chosen):
    import pyarrow as pa
    import pyarrow.parquet as pq

    arrays = {}
    for key in sorted(chosen):
        arr = np.asarray(chosen[key])
        if key in MATRIX_COLUMNS:
            if arr.ndim != 2 or arr.shape[1] != 6:
                raise ValueError(f"Expected (n, 6) array for {key}, got shape {arr.shape}")
            mat = np.asarray(arr, dtype=np.int64)
            for j in range(6):
                arrays[f"{key}_{j}"] = pa.array(np.ascontiguousarray(mat[:, j]), type=pa.int64())
        elif key in EXACT_INT64_COLUMNS or np.issubdtype(arr.dtype, np.integer):
            arrays[key] = pa.array(np.ascontiguousarray(arr, dtype=np.int64), type=pa.int64())
        else:
            arrays[key] = pa.array(np.ascontiguousarray(arr, dtype=np.float32), type=pa.float32())
    pq.write_table(pa.table(arrays), path, compression="zstd")


def _should_write_state(day, following, final_day, checkpoint_mode):
    if checkpoint_mode == "all":
        return True
    return day == final_day or following is None or following[:7] != day[:7]


def _warmup_counts(active):
    return {
        delivery: {
            "daily_bars": len(stream.daily_bars),
            "volumes": len(stream.volumes),
        }
        for delivery, stream in sorted(active.items())
    }


def _valid_warmup_counts(meta):
    warmed = meta.get("warmed")
    counts = meta.get("warmup_counts")
    if not isinstance(warmed, list) or not all(isinstance(d, str) for d in warmed):
        return False
    if not isinstance(counts, dict) or set(counts) != set(warmed):
        return False
    for entry in counts.values():
        if not isinstance(entry, dict) or set(entry) != {"daily_bars", "volumes"}:
            return False
        for value in entry.values():
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                return False
    return True


def _verify_cached_partition(folder, storage, expect_state, expected_id=None):
    day_json = folder / "day.json"
    if not day_json.is_file():
        raise ValueError("Corrupt decision partition")
    try:
        meta = json.loads(day_json.read_text())
    except (OSError, ValueError):
        raise ValueError("Corrupt decision partition") from None
    if (
        not isinstance(meta, dict)
        or meta.get("rows_format", "npz") != storage
        or (expected_id is not None and meta.get("id") != expected_id)
        or not _valid_warmup_counts(meta)
    ):
        raise ValueError("Corrupt decision partition")
    rows_path = folder / _rows_filename(storage)
    pivots_path = folder / "pivots.npz"
    if (
        not rows_path.is_file()
        or not pivots_path.is_file()
        or not isinstance(meta.get("rows_sha"), str)
        or not isinstance(meta.get("pivots_sha"), str)
        or digest(rows_path) != meta["rows_sha"]
        or digest(pivots_path) != meta["pivots_sha"]
        or "state_sha" not in meta
    ):
        raise ValueError("Corrupt decision partition")
    state_sha = meta["state_sha"]
    state_path = folder / "state.npz"
    if expect_state:
        if (
            not isinstance(state_sha, str)
            or not state_sha
            or not state_path.is_file()
            or digest(state_path) != state_sha
        ):
            raise ValueError("Corrupt decision partition")
    elif state_sha is not None or state_path.exists() or state_path.is_symlink():
        raise ValueError("Corrupt decision partition")
    return meta


def _delivery_eligible(part, ref, front, cutoffs):
    delivery = part["delivery_month"]
    if not ref and delivery not in front["delivery_evidence"]:
        return False
    return part["symbol"] in cutoffs


def _step_delivery(streams, delivery, tick, raw, ends, first):
    stream = streams.get(delivery)
    if stream is None or stream.tick != tick:
        stream = core.Delivery(tick)
    values, windows = stream.advance(raw, ends, first)
    stream.close_session(raw[:, 4].sum(), not raw[:, 5].any())
    return stream, values, windows


def _load_checkpoint_streams(state_path, meta):
    if not state_path.is_file() or digest(state_path) != meta["state_sha"]:
        raise ValueError("Corrupt decision partition")
    streams = {}
    with np.load(state_path, allow_pickle=False) as saved:
        for delivery in meta["warmed"]:
            stream = core.Delivery(meta["tick"])
            import_state(stream, saved, delivery + "/")
            streams[delivery] = stream
    return streams


def _materialize_without_state(root, alt_folder, alt_meta, folder, key, rows_name):
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp) / "build"
        stage.mkdir()
        shutil.copyfile(alt_folder / rows_name, stage / rows_name)
        shutil.copyfile(alt_folder / "pivots.npz", stage / "pivots.npz")
        meta = dict(alt_meta, id=key, state_sha=None)
        _json(stage / "day.json", meta)
        stage.rename(folder)
    return meta


def _restore_streams(root, days, history, storage):
    streams = {}
    replay_start = 0
    for idx in range(len(history) - 1, -1, -1):
        entry = history[idx]
        last = days[entry["day"]]
        if last.get("state_sha"):
            streams = _load_checkpoint_streams(root / last["id"] / "state.npz", last)
            replay_start = idx + 1
            break
        alt_key = entry.get("alt_state_key")
        if alt_key is not None:
            alt_folder = root / alt_key
            if alt_folder.exists():
                alt_meta = _verify_cached_partition(alt_folder, storage, True, expected_id=alt_key)
                streams = _load_checkpoint_streams(alt_folder / "state.npz", alt_meta)
                replay_start = idx + 1
                break
    for entry in history[replay_start:]:
        ends = session_clock(entry["info"])
        active = {}
        for part in entry["day_parts"]:
            name = part["symbol"]
            if not _delivery_eligible(part, entry["ref"], entry["front"], entry["cutoffs"]):
                continue
            if entry["day"] >= entry["cutoffs"][name]:
                continue
            raw, _ = native_seconds(
                entry["source"],
                part,
                name,
                ends,
                entry["info"]["utc_conditions"],
                entry["mappings"],
            )
            delivery = part["delivery_month"]
            stream, _, _ = _step_delivery(
                streams, delivery, entry["tick"], raw, ends, entry["first"]
            )
            active[delivery] = stream
        streams = active
    return streams


def build(sources, destination=STORE, through=None, *, storage="npz", checkpoint_mode="all"):
    if not sources:
        raise ValueError("No development sources")
    if storage not in STORAGE_FORMATS:
        raise ValueError(f"Unknown storage format: {storage!r}")
    if checkpoint_mode not in CHECKPOINT_MODES:
        raise ValueError(f"Unknown checkpoint mode: {checkpoint_mode!r}")
    first = verified_source(sources[0])
    root = destination / first[1]["product"]
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".writer").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _build(
            sources, root, through, first, storage=storage, checkpoint_mode=checkpoint_mode
        )


def _build(sources, root, through, first_source, *, storage="npz", checkpoint_mode="all"):
    streams = {}
    days = {}
    history = []
    previous = prior_info = prior_parts = prior_mappings = None
    previous_logical_key = None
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
    loaded = []
    final_day = None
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
        for original in front["sessions"]:
            day = original["trade_date"]
            if day > stop:
                break
            final_day = day
        loaded.append((source, m, front, parts, mappings, source_days, stop, ref, source_id))
    all_days = (
        sorted({str(s.trade_date) for s in rc.segments(product, rc.FIRST, rc.LAST)})
        if loaded
        else []
    )
    rows_name = _rows_filename(storage)
    for source, m, front, parts, mappings, source_days, stop, ref, source_id in loaded:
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
            logical_key = fingerprint(
                [
                    FORMAT,
                    code,
                    edition,
                    source_id,
                    previous_logical_key,
                    day,
                    tick,
                    status,
                    symbol,
                    pending,
                    storage,
                ]
            )
            write_state = _should_write_state(day, following, final_day, checkpoint_mode)
            key = fingerprint([logical_key, write_state])
            alt_state_key = fingerprint([logical_key, True]) if not write_state else None
            folder = root / key
            if folder.exists():
                meta = _verify_cached_partition(folder, storage, write_state, expected_id=key)
                # Restore only when needed before processing uncached data.
                streams = None
            else:
                alt_folder = root / alt_state_key if alt_state_key is not None else None
                if alt_folder is not None and alt_folder.exists():
                    alt_meta = _verify_cached_partition(
                        alt_folder, storage, True, expected_id=alt_state_key
                    )
                    meta = _materialize_without_state(
                        root, alt_folder, alt_meta, folder, key, rows_name
                    )
                    streams = None
                else:
                    if streams is None:
                        streams = _restore_streams(root, days, history, storage)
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
                            if not _delivery_eligible(part, ref, front, cutoffs):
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
                            stream, values, windows = _step_delivery(
                                streams, delivery, tick, raw, ends, first
                            )
                            active[delivery] = stream
                            if write_state:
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
                            raise ValueError(
                                f"Missing selected contract partition on {day}: {symbol}"
                            )
                        if not chosen_pivots:
                            chosen_pivots = {
                                f"{series}_{side}_{m}": np.empty(0, dtype=native_pivots.RECORD)
                                for series in ("price", "rsi")
                                for side in ("high", "low")
                                for m in core.FRAMES
                            }
                        if storage == "parquet":
                            _write_rows_parquet(stage / rows_name, chosen)
                        else:
                            np.savez_compressed(stage / rows_name, **chosen)
                        if write_state:
                            np.savez_compressed(stage / "state.npz", **checkpoints)
                            state_sha = digest(stage / "state.npz")
                        else:
                            state_sha = None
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
                            warmup_counts=_warmup_counts(active),
                            rows_format=storage,
                            rows_sha=digest(stage / rows_name),
                            state_sha=state_sha,
                            pivots_sha=digest(stage / "pivots.npz"),
                        )
                        _json(stage / "day.json", meta)
                        stage.rename(folder)
            days[day] = meta
            history.append(
                dict(
                    source=source,
                    day=day,
                    first=first,
                    info=info,
                    day_parts=day_parts,
                    mappings=mappings,
                    ref=ref,
                    front=front,
                    cutoffs=cutoffs,
                    tick=tick,
                    alt_state_key=alt_state_key,
                )
            )
            previous, prior_info, prior_parts, prior_mappings = day, info, day_parts, mappings
            previous_logical_key = logical_key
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
