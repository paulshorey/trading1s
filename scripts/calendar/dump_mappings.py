"""Dump dated raw-symbol mapping intervals for every outright in each parent archive."""

import csv
import re
import sys
from pathlib import Path

from backtest_runner.bar_archive import jobs, open_job
from strategy_core.market import MONTH_CODES

out = Path(sys.argv[1])
for job in jobs():
    root = job["product"]
    store = open_job(job)
    pattern = re.compile(re.escape(root) + rf"[{MONTH_CODES}]\d{{1,2}}")
    with (out / f"{root}.csv").open("w", newline="") as stream:
        w = csv.writer(stream)
        w.writerow(["symbol", "start_date", "end_date", "instrument_id"])
        n = 0
        for symbol, intervals in sorted(store.mappings.items()):
            if not pattern.fullmatch(symbol):
                continue
            for i in intervals:
                w.writerow([symbol, i["start_date"], i["end_date"], i["symbol"]])
                n += 1
    print(root, n, flush=True)
