"""Per UTC month: share of outright volume whose close lies on each candidate price grid."""

import csv
import re
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from backtest_runner.bar_archive import jobs, open_job, scan
from backtest_runner.databento_common import to_ns
from strategy_core.market import MONTH_CODES

BASE = {
    "6B": 10000,
    "6E": 10000,
    "6J": 100,
    "6L": 50000,
    "6S": 50000,
    "CL": 2500000,
    "ES": 50000000,
    "GC": 100000000,
    "NG": 250000,
    "NQ": 50000000,
    "PL": 100000000,
    "RTY": 50000000,
    "SI": 1000000,
    "YM": 1000000000,
    "ZN": 7812500,
}
MULT = (1, 2, 4, 5, 10, 20, 25, 50, 100)
root, out = sys.argv[1], Path(sys.argv[2])
job = next(j for j in jobs() if j["product"] == root)
store = open_job(job)
pattern = re.compile(re.escape(root) + rf"[{MONTH_CODES}]\d{{1,2}}")
outright = defaultdict(list)
for symbol, intervals in store.mappings.items():
    if pattern.fullmatch(symbol):
        for i in intervals:
            outright[int(i["symbol"])].append(
                (np.datetime64(str(i["start_date"])), np.datetime64(str(i["end_date"])))
            )
acc = defaultdict(lambda: np.zeros(len(MULT) + 1, dtype=np.int64))
for batch in scan(store, job, to_ns("2010-06-06"), to_ns("2026-08-31")):
    days = batch["ts_event"].astype("datetime64[ns]").astype("datetime64[D]")
    keep = np.zeros(len(batch), dtype=bool)
    for iid in np.unique(batch["instrument_id"]):
        rows = batch["instrument_id"] == iid
        for a, b in outright.get(int(iid), ()):
            keep |= rows & (days >= a) & (days < b)
    if not keep.any():
        continue
    close = np.abs(batch["close"].astype(np.int64)[keep])
    volume = batch["volume"].astype(np.int64)[keep]
    months = days[keep].astype("datetime64[M]")
    for m in np.unique(months):
        sel = months == m
        row = acc[str(m)]
        row[0] += volume[sel].sum()
        for k, mult in enumerate(MULT):
            row[k + 1] += volume[sel][close[sel] % (BASE[root] * mult) == 0].sum()
with (out / f"{root}.csv").open("w", newline="") as stream:
    w = csv.writer(stream)
    w.writerow(["month", "volume", *[BASE[root] * m for m in MULT]])
    for m in sorted(acc):
        row = acc[m]
        w.writerow([m, int(row[0]), *[round(int(v) / max(int(row[0]), 1), 5) for v in row[1:]]])
print(root, len(acc), flush=True)
