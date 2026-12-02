"""Build a selected decision view from verified native partitions."""

import json
import tempfile
from collections import Counter
from functools import lru_cache
from pathlib import Path

import numpy as np
from strategy_core.decision_view import HORIZONS, HorizonFlag, horizon_flags, joined_windows
from strategy_core.market import SECOND
from strategy_core.native_windows import FRAMES, GAP, VALID

from .bar_archive import jobs, open_job
from .databento_common import DAY_NS, instrument_id
from .periods import check_bar_dates
from .session_pilot import digest, mark_unobserved, utc_day


def session_clock(info):
    ends = np.concatenate(
        [
            np.arange(lo + SECOND, hi + SECOND, SECOND, dtype=np.int64)
            for lo, hi in info["intervals"]
        ]
    )
    if len(ends) != info["scheduled_seconds"] or np.any(np.diff(ends) <= 0):
        raise ValueError("Invalid source session clock")
    return ends


def native_seconds(folder, part, symbol, ends, conditions, mappings):
    """Materialize only the required seconds; preserve unknown coverage and silence."""
    dense = np.zeros((len(ends), 6), dtype=np.int64)
    ids = np.full(len(ends), -1, dtype=np.int64)
    for number in np.unique((ends - SECOND) // DAY_NS):
        day = utc_day(number)
        mask = (ends - SECOND) // DAY_NS == number
        iid = instrument_id(mappings, symbol, day)
        if iid is not None:
            ids[mask] = iid
        if iid is None or conditions.get(str(day)) != "available":
            dense[mask, 5] = 1
    mark_unobserved(dense, ends, part)
    path = folder / part["path"]
    if digest(path) != part["sha256"]:
        raise ValueError(f"Partition checksum mismatch: {path.name}")
    records = np.load(path, allow_pickle=False)
    times = records["ts_event"].astype(np.int64) + SECOND
    keep = (times >= ends[0]) & (times <= ends[-1])
    times, records = times[keep], records[keep]
    idx = ends.searchsorted(times)
    if not np.array_equal(ends[idx], times) or not np.array_equal(
        ids[idx], records["instrument_id"]
    ):
        raise ValueError(f"Unexpected slot or dated mapping in {path.name}")
    for col, key in enumerate(("open", "high", "low", "close", "volume")):
        dense[idx, col] = records[key]
    return dense, ids


@lru_cache(maxsize=32)
def _payload_digest(path, identity):
    return digest(path)


def payload_digest(path):
    def identity():
        item = path.stat()
        return item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns, item.st_ctime_ns

    before = identity()
    result = _payload_digest(path, before)
    if identity() != before:
        raise ValueError("Native payload changed during verification")
    return result


def verified_source(source: Path):
    manifest_path = source / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    front_path = source / "front-selection.json"
    if manifest["version"] == 5:
        from .source_edition import validate_edition

        edition, product, cal, scheduled = validate_edition(manifest["reference"])
        if edition.get("reference_edition"):
            from .reference_source import source_editions

            canonical = list(
                source_editions(product.root, scheduled[0].trade_date, scheduled[-1].trade_date)
            )
            if canonical != [edition]:
                raise ValueError("Source does not match the current pinned reference edition")
        if product.root != manifest["product"] or sorted(manifest["sessions"]) != [
            str(s.trade_date) for s in scheduled
        ]:
            raise ValueError("Source disagrees with reference edition")
        for s in scheduled:
            info = manifest["sessions"][str(s.trade_date)]
            expected = cal.slot_ends(s.open, s.close, SECOND)
            ordinal = int(cal.slot_ordinals(expected[:1], SECOND)[0]) + edition["first_ordinal"] - 1
            if ordinal != info["first_ordinal"] or not np.array_equal(
                expected, session_clock(info)
            ):
                raise ValueError("Session clock disagrees with reference edition")
    elif (manifest["version"], manifest.get("product", "GC"), manifest["month"]) != (
        4,
        "GC",
        "2021",
    ):
        raise ValueError("Expected verified v4 GC 2021 or v5 source")
    if digest(front_path) != manifest["front_selection_sha256"]:
        raise ValueError("Front selection checksum mismatch")
    table = json.loads(front_path.read_text())
    sessions = manifest["sessions"]
    days = sorted(sessions)
    root = manifest.get("product", "GC")
    if table["product"] != root or [r["trade_date"] for r in table["sessions"]] != days:
        raise ValueError("Front table and session dates differ")
    parts = {(p["trade_date"], p["symbol"]): p for p in manifest["partitions"]}
    if len(parts) != len(manifest["partitions"]) or any(day not in sessions for day, _ in parts):
        raise ValueError("Duplicate or unscheduled source partition")
    if manifest["version"] == 5:
        for (day, symbol), part in parts.items():
            missing = sessions[day].get("unknown_intervals", [])
            if part.get("unknown_intervals", []) != missing or any(
                not any(lo <= gap[0] < gap[1] <= hi for lo, hi in sessions[day]["intervals"])
                for gap in missing
            ):
                raise ValueError("Partition unknown coverage differs from scheduled segments")
            ref = edition["deliveries"].get(symbol)
            expected = (
                ref["delivery_month"] if ref else edition["observed_delivery_months"].get(symbol)
            )
            if (
                expected is None
                or part["delivery_month"] != expected
                or (ref and not ref["listed"] <= day <= ref["last_trade"])
            ):
                raise ValueError("Partition disagrees with dated delivery evidence")
    matches = [j for j in jobs() if j["job_id"] == manifest["job_id"] and j["product"] == root]
    if len(matches) != 1:
        raise ValueError("Expected one source matching the partition manifest")
    job = matches[0]
    payload = Path(job["file"])
    if manifest["source_files"][payload.name] != "sha256:" + payload_digest(payload):
        raise ValueError("Mapping source checksum mismatch")
    mappings = open_job(job).mappings
    return manifest, table, parts, mappings


def build_view(source: Path, destination: Path):
    manifest, table, parts, mappings = verified_source(source)
    check_bar_dates(manifest["sessions"])
    sessions = manifest["sessions"]
    days = sorted(sessions)
    manifest_path = source / "manifest.json"
    front_path = source / "front-selection.json"
    destination.mkdir(parents=True, exist_ok=True)
    final = destination / f"{table['product']}-{manifest['month']}-decisions"
    counts = Counter()
    with tempfile.TemporaryDirectory(dir=destination) as tmp:
        folder = Path(tmp) / "view"
        folder.mkdir()
        index = {}
        last_delivery = None
        last_ordinal = None
        for i, (day, selection) in enumerate(zip(days, table["sessions"], strict=True)):
            info = sessions[day]
            ends = session_clock(info)
            first = info["first_ordinal"]
            if last_ordinal is not None and last_ordinal + 1 != first:
                raise ValueError(f"Nonconsecutive session clock on {day}")
            last_ordinal = first + len(ends) - 1
            if selection["open_ns"] != int(ends[0]) - SECOND:
                raise ValueError("Selection open disagrees with clock")
            chosen = selection["selected"]
            roll = np.zeros(len(ends), dtype=bool)
            if chosen:
                symbol = chosen["symbol"]
                delivery = chosen["delivery"]
                roll[0] = last_delivery is not None and delivery != last_delivery
                last_delivery = delivery
                part = parts.get((day, symbol))
                if part is None:
                    raise ValueError(f"Unclassified missing selected partition on {day}: {symbol}")
                if part["delivery_month"] != delivery:
                    raise ValueError("Selected delivery disagrees with partition")
                dense, ids = native_seconds(
                    source, part, symbol, ends, info["utc_conditions"], mappings
                )
                if ids[0] != chosen["instrument_id"]:
                    raise ValueError("Opening instrument ID differs from front table")
                # 3600 prior slots include the preceding slow emission at a session open.
                histories = []
                clocks = []
                remaining = 3600
                back = i - 1
                while back >= 0 and remaining:
                    old = days[back]
                    prior = parts.get((old, symbol))
                    if prior is None or prior["delivery_month"] != delivery:
                        break
                    old_ends = session_clock(sessions[old])[-remaining:]
                    prefix, _ = native_seconds(
                        source, prior, symbol, old_ends, sessions[old]["utc_conditions"], mappings
                    )
                    histories.append(prefix)
                    clocks.append(old_ends)
                    remaining -= len(prefix)
                    back -= 1
                h = 3600 - remaining
                windows = joined_windows(
                    np.concatenate([*reversed(histories), dense]),
                    np.concatenate([*reversed(clocks), ends]),
                    first - h,
                    h,
                    verify=True,
                )
            else:
                dense = np.zeros((len(ends), 6), dtype=np.int64)
                ids = np.full(len(ends), -1, dtype=np.int64)
                windows = {}
                for frame in FRAMES:
                    values = np.zeros_like(dense)
                    values[:, 5] = GAP
                    windows[frame.name] = values
                    windows[frame.name + "_end_ns"] = np.full_like(ends, -1)
            known = (dense[:, 5] == 0) & bool(chosen)
            eligible = known.copy()
            for frame in FRAMES:
                eligible &= windows[frame.name][:, 5] == VALID
            observed = dense[:, 4] > 0
            path = folder / f"{day}.npz"
            np.savez_compressed(
                path,
                end_ns=ends,
                slot_ordinal=np.arange(first, first + len(ends)),
                instrument_id=ids,
                observed=observed,
                close=dense[:, 3],
                coverage_known=known,
                eligible=eligible,
                roll=roll,
                **windows,
            )
            index[day] = dict(
                selected=chosen, reason=selection["reason"], rows=len(ends), sha256=digest(path)
            )
            counts.update(
                rows=len(ends),
                eligible=int(eligible.sum()),
                rolls=int(roll.sum()),
                observed=int(observed.sum()),
            )
        # Keep future targets separate from decision rows.
        # Decision coverage exclusions already use retrospective vendor conditions.
        future = np.empty((0, 5), dtype=bool)
        valid_counts = np.zeros(len(HORIZONS), dtype=np.int64)
        for day in reversed(days):
            entry = index[day]
            with np.load(folder / f"{day}.npz", allow_pickle=False) as data:
                selected = np.full(entry["rows"], bool(entry["selected"]))
                starts = np.zeros_like(selected)
                starts[0] = True
                current = np.column_stack(
                    (
                        selected,
                        data["roll"],
                        selected & ~data["coverage_known"],
                        data["observed"],
                        starts,
                    )
                )
            joined = np.concatenate((current, future))
            flags = horizon_flags(*joined.T, len(current))
            valid_counts += (flags == 0).sum(axis=0)
            path = folder / f"{day}.horizons.npy"
            np.save(path, flags)
            entry["horizon_sha256"] = digest(path)
            future = joined[: max(HORIZONS)].copy()
        meta = dict(
            version=1,
            source_manifest=digest(manifest_path),
            front_sha256=digest(front_path),
            latency_ns=0,
            window_columns=["open", "high", "low", "close", "volume", "status"],
            horizons=list(HORIZONS),
            horizon_bits={b.name: int(b) for b in HorizonFlag},
            same_session_observed_pairs=valid_counts.tolist(),
            counts=dict(counts),
            sessions=index,
        )
        index_path = folder / "manifest.json"
        index_path.write_text(json.dumps(meta, sort_keys=True, indent=2) + "\n")
        if final.exists():
            if index_path.read_bytes() != (final / "manifest.json").read_bytes() or any(
                digest(final / name) != entry[key]
                for day, entry in index.items()
                for name, key in (
                    (f"{day}.npz", "sha256"),
                    (f"{day}.horizons.npy", "horizon_sha256"),
                )
            ):
                raise ValueError(f"Existing decision view differs: {final}")
        else:
            folder.rename(final)
    return dict(path=str(final), **counts, same_session_observed_pairs=valid_counts.tolist())
