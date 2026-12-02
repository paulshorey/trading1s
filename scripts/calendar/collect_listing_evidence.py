"""Extend observed contract identities beyond the initial reference scan using OHLCV metadata.

Usage: uv run python scripts/calendar/collect_listing_evidence.py OUTPUT.csv
Reads the existing contract comparison and each pinned parent archive once. Records
identities and UTC bounds only for deliveries missing from that comparison.
"""

import csv
import json
import re
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
from backtest_runner.bar_archive import jobs, open_job, read_job
from backtest_runner.databento_common import to_ns
from backtest_runner.session_pilot import day_batches
from contract_terms import BASE, HORIZON, clamp, delivery, last_trade
from strategy_core import reference_calendar as rc
from strategy_core.market import MONTH_CODES


def collect(output):
    with (BASE / "contract-compare.csv").open() as f:
        prior = {
            (r["product"], r["delivery"]): r["symbol"]
            for r in csv.DictReader(f)
            if r["first_bar_utc"]
        }
    found = {}
    for job in jobs():
        root = job["product"]
        read_job(Path(job["file"]).parent, verify=True)
        payload = Path(job["file"])
        entries = json.loads((payload.parent / "manifest.json").read_text())["files"]
        payload_hash = next(entry["hash"] for entry in entries if entry["filename"] == payload.name)
        scan_end = job["observed_outrights"]["scan_end_utc"]
        first = date.fromisoformat(scan_end) + timedelta(days=1)
        store = open_job(job)
        mappings = {}
        for symbol, intervals in store.mappings.items():
            if re.fullmatch(re.escape(root) + rf"[{MONTH_CODES}]\d{{1,2}}", symbol):
                for item in intervals:
                    mappings.setdefault(int(item["symbol"]), []).append((symbol, item))
        for day, rows in day_batches(store, job, to_ns(str(first)), to_ns(job["end_exclusive"])):
            ids = rows["instrument_id"]
            unique, start = np.unique(ids, return_index=True)
            _, reverse = np.unique(ids[::-1], return_index=True)
            for iid, a, back in zip(unique, start, reverse, strict=True):
                names = [
                    symbol
                    for symbol, item in mappings.get(int(iid), ())
                    if item["start_date"] <= day < item["end_date"]
                ]
                if not names:
                    continue
                if len(names) != 1:
                    raise ValueError(f"Ambiguous {root} identity on {day}")
                symbol = names[0]
                # The scan only uses instrument ID and event time. Both endpoints
                # are looked up in the day's source mapping before assigning a month.
                lo, hi = (
                    datetime.fromtimestamp(int(rows["ts_event"][i]) // 1_000_000_000, UTC)
                    for i in (a, len(rows) - 1 - back)
                )
                year, month = delivery(symbol, root, hi)
                key = (root, f"{year:04}-{month:02}")
                if key in prior:
                    if prior[key] != symbol:
                        raise ValueError(f"Dated alias for {key}: {prior[key]} and {symbol}")
                    continue
                if symbol[len(root)] != MONTH_CODES[month - 1]:
                    raise ValueError(f"Invalid delivery identity {symbol}")
                if key in found and found[key][0] != symbol:
                    raise ValueError(f"Undocumented alias for {key}")
                old = found.get(key, (symbol, lo, hi, payload_hash))
                found[key] = (symbol, min(old[1], lo), max(old[2], hi), payload_hash)
        print(root, flush=True)
    with output.open("x", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(
            ("product", "delivery", "symbol", "first_bar_utc", "last_bar_utc", "payload_sha256")
        )
        for (root, month), (symbol, lo, hi, payload_hash) in sorted(found.items()):
            year, number = map(int, month.split("-"))
            lt, tm = last_trade(root, year, number)
            if lt <= HORIZON:
                tm = clamp(rc, root, lt, tm)
            if hi > rc.to_utc(datetime.fromisoformat(f"{lt}T{tm}"), "America/Chicago"):
                raise ValueError(f"Print after expiration for {root} {month}")
            writer.writerow(
                (root, month, symbol, lo.date().isoformat(), hi.date().isoformat(), payload_hash)
            )


if __name__ == "__main__":
    collect(Path(sys.argv[1]))
