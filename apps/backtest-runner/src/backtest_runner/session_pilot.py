"""Build, reconcile and publish native GC session partitions for a benchmark period."""

import calendar as month_calendar
import hashlib
import json
import os
import tempfile
from collections import Counter, defaultdict
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
from databento_dbn import OHLCVMsg
from strategy_core.market import PRODUCTS, SECOND
from strategy_core.native_windows import FRAMES, LiveWindow, bulk

from .bar_archive import jobs, open_job, scan, select_contract
from .calendars import load_sessions
from .databento_common import DAY_NS, instrument_id, to_ns


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def utc_day(number):
    return datetime.fromtimestamp(int(number) * 86400, UTC).date()


def day_batches(store, job, start, end):
    parts = []
    previous = None
    for batch in scan(store, job, start, end):
        days = batch["ts_event"] // DAY_NS
        for number in np.unique(days):
            if parts and previous != number:
                yield utc_day(previous), np.concatenate(parts)
                parts = []
            parts.append(batch[days == number])
            previous = number
    if parts:
        yield utc_day(previous), np.concatenate(parts)


def mark_unobserved(dense, ends, part):
    if first := part.get("unproven_before_ns"):
        dense[ends <= first, 5] = 1
    if expiry := part.get("last_observable_end_ns"):
        dense[ends > expiry, 5] = 1
    for lo, hi in part.get("unknown_intervals", ()):
        dense[(ends > lo) & (ends <= hi), 5] = 1


def verify_windows(folder, partitions, schedule, conditions, mappings):
    """Replay every scheduled second of each observed partition from disk."""
    by_contract = defaultdict(list)
    for part in partitions:
        by_contract[part["symbol"]].append(part)
    counts = Counter()
    for symbol, parts in by_contract.items():
        last = None
        for part in sorted(parts, key=lambda p: p["trade_date"]):
            ends, first = schedule[part["trade_date"]]
            if first != last:
                live = [LiveWindow(f.seconds) for f in FRAMES]
                history = np.zeros((0, 6), dtype=np.int64)
            records = np.load(folder / part["path"], allow_pickle=False)
            if digest(folder / part["path"]) != part["sha256"]:
                raise ValueError("Partition checksum mismatch")
            dense = np.zeros((len(ends), 6), dtype=np.int64)
            for number in np.unique((ends - SECOND) // DAY_NS):
                day = utc_day(number)
                if (
                    conditions.get(str(day)) != "available"
                    or instrument_id(mappings, symbol, day) is None
                ):
                    dense[(ends - SECOND) // DAY_NS == number, 5] = 1
            mark_unobserved(dense, ends, part)
            indices = np.searchsorted(ends, records["ts_event"] + SECOND)
            for col, key in enumerate(("open", "high", "low", "close", "volume")):
                dense[indices, col] = records[key]
            joined = np.concatenate((history, dense))
            for frame, stream in zip(FRAMES, live, strict=True):
                step = frame.seconds
                expected = bulk(joined, first - len(history), step)[len(history) // step :]
                # Feed even the silent seconds, using the same ordinal through the closure.
                actual = np.empty_like(expected)
                written = 0
                for ordinal, row in enumerate(dense, first):
                    result = stream.update(ordinal, row)
                    if result is not None:
                        actual[written] = result
                        written += 1
                if written != len(expected) or not np.array_equal(actual, expected):
                    raise ValueError(f"Replay mismatch: {symbol} {part['trade_date']} {frame.name}")
                counts[frame.name] += written
            history = joined[-3600:]
            last = first + len(ends)
    return dict(counts)


def build(month, output):
    annual = month == "2021"
    first_day = date(2021, 1, 1) if annual else date.fromisoformat(month + "-01")
    end_day = (
        date(2021, 12, 31)
        if annual
        else first_day.replace(day=month_calendar.monthrange(first_day.year, first_day.month)[1])
    )
    if end_day > date(2022, 12, 31):
        raise ValueError("Pilot restricted to development months through December 2022")
    product = PRODUCTS["GC"]
    cal, _, sessions = load_sessions(product, first_day, end_day, 0, gc_history=True)
    return build_sessions(month, output, product, cal, sessions, annual)


def build_edition(path, output):
    from .source_edition import read_edition

    edition, product, cal, sessions = read_edition(path)
    period = f"{sessions[0].trade_date}_{sessions[-1].trade_date}"
    return build_sessions(period, output, product, cal, sessions, True, edition)


def build_sessions(
    month, output, product, cal, sessions, annual, edition=None, *, native=None, verify_replay=True
):
    trade_date_overrides = {
        str(session.holiday_segment_date): str(session.trade_date)
        for session in sessions
        if session.holiday_segment_date is not None
    }
    start, end = sessions[0].open, sessions[-1].close
    scan_start = (
        to_ns(edition["previous_close"]) if edition and edition.get("previous_close") else start
    )
    if native is None:
        matches = [
            j
            for j in jobs()
            if j["product"] == product.root
            and to_ns(j["start"]) < end
            and to_ns(j["end_exclusive"]) > start
        ]
        if (
            len(matches) != 1
            or to_ns(matches[0]["start"]) > scan_start
            or to_ns(matches[0]["end_exclusive"]) < end
        ):
            raise ValueError("Expected one complete, nonoverlapping product source")
        job = matches[0]
        from .bar_archive import read_job

        read_job(Path(job["file"]).parent, verify=True)
        store = open_job(job)
        mappings = store.mappings
    else:
        job = native.job
        mappings = native.mappings
    path = Path(job["file"])
    manifest = json.loads((path.parent / "manifest.json").read_text())
    conditions = {
        r["date"]: r["condition"] for r in json.loads((path.parent / "condition.json").read_text())
    }
    schedule = {}
    for session in sessions:
        ends = cal.slot_ends(session.open, session.close, SECOND)
        first = int(cal.slot_ordinals(ends[:1], SECOND)[0])
        schedule[str(session.trade_date)] = (
            ends,
            first + (edition["first_ordinal"] - 1 if edition else 0),
        )
    closes = np.array([s.close for s in sessions])
    output.mkdir(parents=True, exist_ok=True)
    dest = output / f"{product.root}-{month}"
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        folder = Path(tmp) / "month"
        folder.mkdir()
        reference = edition and edition.get("reference_edition")
        printed = set()
        intervals = (
            {
                str(s.trade_date): [
                    (int(lo), int(hi))
                    for lo, hi in zip(cal.opens, cal.closes, strict=True)
                    if s.open <= lo < s.close
                ]
                for s in sessions
            }
            if reference
            else {}
        )
        total = excluded = 0
        record_dtype = np.dtype(OHLCVMsg._dtypes)
        if native is not None:
            from .native_shards import staged_days

            files = native.stage(Path(tmp), scan_start, end)
            batches = staged_days(files, scan_start)
        else:
            batches = day_batches(store, job, scan_start, end)
        # Write each UTC slice into its venue trade date and dated outright.
        for day, rows in batches:
            total += len(rows)
            record_dtype = rows.dtype
            names = {}
            for symbol in mappings:
                iid = instrument_id(mappings, symbol, day)
                if iid is not None:
                    if iid in names and names[iid] != symbol:
                        raise ValueError(f"Ambiguous mapping {day} {iid}")
                    names[iid] = symbol
            for iid in np.unique(rows["instrument_id"]):
                raw = rows[rows["instrument_id"] == iid]
                symbol = names.get(int(iid))
                if symbol is None:
                    raise ValueError(f"No mapping for instrument {iid} on {day}")
                if not product.is_outright(symbol):
                    excluded += len(raw)
                    continue
                if raw["ts_event"][0] < start:
                    raise ValueError(
                        "Source contains observations during the declared inter-shard closure"
                    )
                if any(
                    np.any(raw[k] % product.tick_size) for k in ("open", "high", "low", "close")
                ) or np.any(raw["volume"] == 0):
                    raise ValueError(f"Invalid price grid or volume {day} {symbol}")
                times = raw["ts_event"]
                session_idx = closes.searchsorted(times, side="right")
                for ix in np.unique(session_idx):
                    key = str(sessions[ix].trade_date)
                    block = raw[session_idx == ix]
                    ends = schedule[key][0]
                    if not np.isin(block["ts_event"] + SECOND, ends).all():
                        raise ValueError(f"Off-calendar observations for {symbol} {key}")
                    if reference:
                        for lo, hi in intervals[key]:
                            if np.any((block["ts_event"] >= lo) & (block["ts_event"] < hi)):
                                printed.add((key, lo))
                        expiry = edition["last_trade_instants"].get(symbol)
                        if expiry is not None and block["ts_event"].max() > to_ns(expiry):
                            raise ValueError(f"Print after referenced expiry for {symbol} on {key}")
                    target = folder / key
                    target.mkdir(exist_ok=True)
                    np.save(target / f"{symbol}.{day}.npy", block)
        parts = []
        totals = Counter()
        for key in schedule:
            directory = folder / key
            for symbol in sorted({p.name.split(".")[0] for p in directory.glob("*.npy")}):
                chunks = sorted(directory.glob(f"{symbol}.*.npy"))
                rows = np.concatenate([np.load(p) for p in chunks])
                p = directory / f"{symbol}.npy"
                np.save(p, rows)
                for chunk in chunks:
                    chunk.unlink()
                volume = int(rows["volume"].sum())
                totals[key] += len(rows)
                delivery = str(product.contract_month(symbol, date.fromisoformat(key)))
                if edition:
                    ref = edition["deliveries"].get(symbol)
                    if ref and not ref["listed"] <= key <= ref["last_trade"]:
                        raise ValueError(f"Observed {symbol} outside referenced listing on {key}")
                    delivery = (
                        ref["delivery_month"]
                        if ref
                        else edition["observed_delivery_months"].get(symbol)
                    )
                    if not delivery:
                        raise ValueError(f"Missing dated delivery identity for {symbol} on {key}")
                parts.append(
                    dict(
                        path=str(p.relative_to(folder)),
                        trade_date=key,
                        symbol=symbol,
                        delivery_month=delivery,
                        rows=len(rows),
                        volume=volume,
                        sha256=digest(p),
                    )
                )
        if edition:
            present = {(p["trade_date"], p["symbol"]) for p in parts}
            for key in schedule:
                for symbol, ref in edition["deliveries"].items():
                    if (key, symbol) in present or not ref["listed"] <= key <= ref["last_trade"]:
                        continue
                    # The full source scan found no prints. Dated mapping and condition
                    # still determine whether each dense second is known or unknown.
                    path = folder / key / f"{symbol}.npy"
                    path.parent.mkdir(exist_ok=True)
                    np.save(path, np.empty(0, dtype=record_dtype))
                    parts.append(
                        dict(
                            path=str(path.relative_to(folder)),
                            trade_date=key,
                            symbol=symbol,
                            delivery_month=ref["delivery_month"],
                            rows=0,
                            volume=0,
                            sha256=digest(path),
                            absence="no_native_prints_in_source_interval",
                        )
                    )
        missing = {
            day: [[lo, hi] for lo, hi in pairs if (day, lo) not in printed]
            for day, pairs in intervals.items()
        }
        if native is not None:
            for day, pairs in intervals.items():
                for lo, hi in pairs:
                    if [lo, hi] in missing[day]:
                        continue
                    if native.lo > lo:
                        missing[day].append([lo, min(native.lo, hi)])
                    if native.hi < hi:
                        missing[day].append([max(native.hi, lo), hi])
                missing[day].sort()
        for part in parts:
            if reference:
                ref = edition["deliveries"].get(part["symbol"], {})
                expiry = to_ns(edition["last_trade_instants"][part["symbol"]]) + SECOND
                if schedule[part["trade_date"]][0][-1] > expiry:
                    part["last_observable_end_ns"] = expiry
                if ref.get("listing_basis") == "listed_by_first_observed_utc_date":
                    cutoff = to_ns(ref["listed"]) + DAY_NS
                    ends = schedule[part["trade_date"]][0]
                    if ends[0] <= cutoff:
                        rows = np.load(folder / part["path"], mmap_mode="r")
                        proof = min(cutoff, int(rows["ts_event"][0])) if len(rows) else cutoff
                        part["unproven_before_ns"] = proof
            if gaps := missing.get(part["trade_date"]):
                part["unknown_intervals"] = gaps
        if (not parts and not edition) or sum(totals.values()) + excluded != total:
            raise ValueError("Incomplete partition build")
        # Compare each native UTC day against the overlapping venue sessions.
        compared = 0
        check_days = (
            staged_days(files, start)
            if native is not None
            else day_batches(open_job(job), job, start, end)
        )
        for day, raw in check_days:
            lo = to_ns(str(day))
            hi = lo + DAY_NS
            by_symbol = defaultdict(list)
            for p in parts:
                ends, _ = schedule[p["trade_date"]]
                if ends[0] - SECOND >= hi or ends[-1] <= lo:
                    continue
                r = np.load(folder / p["path"])
                by_symbol[p["symbol"]].append(r[(r["ts_event"] >= lo) & (r["ts_event"] < hi)])
            for symbol, pieces in by_symbol.items():
                actual = np.concatenate(pieces)
                if instrument_id(mappings, symbol, day) is None and not len(actual):
                    continue
                native = list(select_contract(job, symbol, day, mappings, [raw]))
                expected = np.concatenate(native) if native else raw[:0]
                if not np.array_equal(actual, expected):
                    raise ValueError(f"Native reconciliation failed {day} {symbol}")
                compared += len(actual)
        if compared != total - excluded:
            raise ValueError("Native reconciliation count mismatch")
        windows = (
            verify_windows(folder, parts, schedule, conditions, mappings) if verify_replay else {}
        )
        report = dict(
            version=4,
            month=month,
            calendar=cal.name,
            trade_date_overrides=trade_date_overrides,
            job_id=job["job_id"],
            source_files={f["filename"]: f["hash"] for f in manifest["files"]},
            parent_rows=total,
            non_outright_rows=excluded,
            reconciled=compared,
            windows={} if reference else windows,
            sessions={
                key: dict(
                    first_ordinal=o,
                    scheduled_seconds=len(t),
                    intervals=[
                        [int(part[0] - SECOND), int(part[-1])]
                        for part in np.split(t, np.where(np.diff(t) != SECOND)[0] + 1)
                    ],
                    utc_conditions={
                        str(utc_day(d)): conditions.get(str(utc_day(d)), "unknown")
                        for d in np.unique((t - SECOND) // DAY_NS)
                    },
                )
                for key, (t, o) in schedule.items()
            },
            partitions=parts,
        )
        if reference:
            report["window_parity"] = "see_optional_window_parity_receipt"
            for day, gaps in missing.items():
                report["sessions"][day]["unknown_intervals"] = gaps
        if edition:
            report.update(version=5, product=product.root, reference=edition)
        if annual:
            from .gc_roll import front_table

            table = front_table(report["sessions"], parts, mappings, edition=edition)
            rolls = folder / "front-selection.json"
            rolls.write_text(json.dumps(table, sort_keys=True, indent=2) + "\n")
            report["front_selection_sha256"] = digest(rolls)
        index = folder / "manifest.json"
        index.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n")
        try:
            folder.rename(dest)
        except OSError:
            if not dest.is_dir():
                raise
            existing_rolls = dest / "front-selection.json"
            if (
                (
                    annual
                    and (
                        not existing_rolls.is_file()
                        or digest(existing_rolls) != report["front_selection_sha256"]
                    )
                )
                or index.read_bytes() != (dest / "manifest.json").read_bytes()
                or any(digest(dest / p["path"]) != p["sha256"] for p in parts)
            ):
                raise ValueError(f"Existing partition set differs: {dest}") from None
        if reference and verify_replay:
            receipt = Path(tmp) / "window-parity.json"
            receipt.write_text(
                json.dumps(
                    dict(source=digest(dest / "manifest.json"), windows=windows), sort_keys=True
                )
                + "\n"
            )
            target = dest / receipt.name
            try:
                os.link(receipt, target)
            except FileExistsError:
                if receipt.read_bytes() != target.read_bytes():
                    raise ValueError("Existing window parity receipt differs") from None
    return dict(
        path=str(dest),
        sessions=len(sessions),
        partitions=len(parts),
        reconciled=compared,
        windows=windows,
    )
