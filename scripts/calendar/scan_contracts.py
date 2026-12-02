"""Per instrument and UTC month: first and last bar, rows, volume and the price grid (GCD).

Reads one parent archive through 2026-08-30 UTC, before the reserved holdout.
"""

import csv
import itertools
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from backtest_runner.bar_archive import jobs, open_job, scan
from backtest_runner.databento_common import to_ns

root, out = sys.argv[1], Path(sys.argv[2])
job = next(j for j in jobs() if j["product"] == root)
store = open_job(job)
start, end = to_ns("2010-06-06"), to_ns("2026-08-31")
acc = {}
for batch in scan(store, job, start, end):
    ts = batch["ts_event"].astype(np.int64)
    months = ts.astype("datetime64[ns]").astype("datetime64[M]").astype(np.int64)
    key = batch["instrument_id"].astype(np.int64) * 10_000 + months
    order = np.argsort(key, kind="stable")
    key, ts = key[order], ts[order]
    prices = np.abs(
        np.stack([batch[f].astype(np.int64)[order] for f in ("open", "high", "low", "close")])
    )
    volume = batch["volume"].astype(np.int64)[order]
    bounds = np.flatnonzero(np.r_[True, key[1:] != key[:-1], True])
    for a, b in itertools.pairwise(bounds):
        g = int(np.gcd.reduce(prices[:, a:b], axis=None))
        k = int(key[a])
        item = acc.get(k)
        if item is None:
            acc[k] = [int(ts[a:b].min()), int(ts[a:b].max()), b - a, int(volume[a:b].sum()), g]
        else:
            item[0] = min(item[0], int(ts[a:b].min()))
            item[1] = max(item[1], int(ts[a:b].max()))
            item[2] += b - a
            item[3] += int(volume[a:b].sum())
            item[4] = int(np.gcd(item[4], g))
mappings = defaultdict(list)
for symbol, intervals in store.mappings.items():
    for i in intervals:
        mappings[int(i["symbol"])].append((str(i["start_date"]), str(i["end_date"]), symbol))
with (out / f"{root}.csv").open("w", newline="") as stream:
    w = csv.writer(stream)
    w.writerow(
        [
            "instrument_id",
            "month",
            "symbol",
            "first_bar_utc",
            "last_bar_utc",
            "rows",
            "volume",
            "price_gcd",
        ]
    )
    for k in sorted(acc):
        iid, m = divmod(k, 10_000)
        first, last, n, vol, g = acc[k]
        f = np.datetime64(first, "ns").astype("datetime64[s]")
        l = np.datetime64(last, "ns").astype("datetime64[s]")
        day = str(f)[:10]
        names = {s for a, b, s in mappings.get(iid, ()) if a <= day < b}
        w.writerow(
            [iid, str(np.datetime64(m, "M")), "|".join(sorted(names)), str(f), str(l), n, vol, g]
        )
print(root, len(acc), flush=True)
