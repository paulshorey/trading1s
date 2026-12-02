"""Compare transcribed CME holiday schedule documents with the reference sessions.

Usage: compare_documents.py SESSIONS.csv [SESSIONS.csv ...]
Each open..halt/close pair in a document must equal one reference segment (local Chicago
times), and its stated trade date must match. Prints mismatches and a summary.
"""

import collections
import csv
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from strategy_core import reference_calendar as rc

CT = ZoneInfo("America/Chicago")
REP = {"equity": "ES", "fx": "6E", "energy": "CL", "metals": "GC", "rates": "ZN"}
stats = collections.Counter()
bad = []
matched = set()  # (group, trade_date) confirmed by a document
for path in sys.argv[1:]:
    rows = [r for r in csv.DictReader(open(path)) if r["group"] in REP]
    groups = collections.defaultdict(list)
    for r in rows:
        groups[(r["year"], r["holiday"], r["group"], r["document"])].append(r)
    for (year, holiday, group, document), items in groups.items():
        timed = []
        for r in items:
            if r["action"] in ("closed", "regular") or not r["local_time"]:
                continue
            local = datetime.fromisoformat(f"{r['local_date']}T{r['local_time']}")
            if r["zone"] == "America/New_York":
                local = (
                    local.replace(tzinfo=ZoneInfo("America/New_York"))
                    .astimezone(CT)
                    .replace(tzinfo=None)
                )
            timed.append((local, r["action"], r["trade_date"]))
        timed.sort()
        if not timed:
            continue
        lo, hi = timed[0][0].date() - timedelta(days=4), timed[-1][0].date() + timedelta(days=4)
        segs = rc.segments(REP[group], max(lo, date(2010, 6, 7)), hi)
        by_span = {(s.open_local, s.close_local): s for s in segs}
        closes = {s.close_local: s for s in segs}
        opens = {s.open_local: s for s in segs}
        start = None
        for local, action, trade_date in timed:
            if action == "open":
                start = (local, trade_date)
                continue
            if start is None:  # a standalone close: only its time can be checked
                seg = closes.get(local)
                key = "close_only_ok" if seg else "close_only_MISSING"
                stats[key] += 1
                if not seg:
                    bad.append((year, holiday, group, "no segment closes at", local, document))
                continue
            seg = by_span.get((start[0], local))
            first = opens.get(start[0])
            if not seg and group == "equity" and first:
                # Documents often print the equity close without the 15:15-15:30 halt.
                same = [s for s in segs if s.trade_date == first.trade_date]
                if same[-1].close_local == local and first.close_local.strftime("%H:%M") == "15:15":
                    stats["span_ok_halt_omitted"] += 1
                    matched.add((group, first.trade_date.isoformat(), document))
                    start = None
                    continue
            if not seg:
                stats["span_MISSING"] += 1
                near = opens.get(start[0])
                bad.append(
                    (
                        year,
                        holiday,
                        group,
                        f"doc {start[0]} -> {local}",
                        f"ref closes {near.close_local if near else None}",
                        document,
                    )
                )
            else:
                td = trade_date or start[1]
                if td and td != seg.trade_date.isoformat():
                    stats["trade_date_DIFF"] += 1
                    bad.append(
                        (
                            year,
                            holiday,
                            group,
                            f"{start[0]} -> {local} trade date doc {td}",
                            f"ref {seg.trade_date}",
                            document,
                        )
                    )
                else:
                    stats["span_ok"] += 1
                    matched.add((group, seg.trade_date.isoformat(), document))
            start = None
print(dict(stats))
for b in bad[:80]:
    print("  ", *b)
with open("/Users/pshorey/tmp_trading/calendar-build/document-matched.csv", "a", newline="") as f:
    w = csv.writer(f)
    for g, d, doc in sorted(matched):
        w.writerow([g, d, doc])
