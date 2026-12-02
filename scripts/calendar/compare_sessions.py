"""Compare the reference sessions of each group with observed group-wide silence.

A group is silent when every product in it has a no-record gap of at least 600 s. Reports
(a) silent runs of at least `MIN` seconds inside scheduled segments and (b) activity inside
scheduled closures. Times print in Chicago wall time.
"""

import csv
import json
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from strategy_core import reference_calendar as rc

ACT = Path.home() / "tmp_trading/calendar-build/activity"
CT = ZoneInfo("America/Chicago")
GROUPS = {
    "equity": ["ES", "NQ", "YM", "RTY"],
    "fx": ["6E", "6J", "6B", "6S"],
    "energy": ["CL", "NG"],
    "metals": ["GC", "SI"],
    "rates": ["ZN"],
}
END = datetime(2026, 8, 31, tzinfo=UTC)
MIN = int(sys.argv[2]) if len(sys.argv) > 2 else 1800


def ts(text):
    return int(datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp())


def gaps(product):
    out = []
    for line in open(ACT / f"{product}.jsonl"):
        r = json.loads(line)
        if r["kind"] == "no_record_gap":
            out.append((ts(r["start_utc"]), ts(r["end_exclusive_utc"])))
    return out


def intersect(a, b):
    out, i, j = [], 0, 0
    while i < len(a) and j < len(b):
        lo, hi = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        if lo < hi:
            out.append((lo, hi))
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return out


def subtract(a, b):
    """Parts of intervals `a` not covered by intervals `b` (both sorted, disjoint)."""
    out, j = [], 0
    for lo, hi in a:
        cur = lo
        while j < len(b) and b[j][1] <= cur:
            j += 1
        k = j
        while k < len(b) and b[k][0] < hi:
            if b[k][0] > cur:
                out.append((cur, b[k][0]))
            cur = max(cur, b[k][1])
            k += 1
        if cur < hi:
            out.append((cur, hi))
    return out


def fmt(t):
    return datetime.fromtimestamp(t, CT).strftime("%Y-%m-%d %a %H:%M:%S")


group = sys.argv[1]
members = GROUPS[group]
silent = None
for p in members:
    g = gaps(p)
    if p == "RTY":  # not listed before July 2017: ignore it until then
        g = [(0, ts("2017-07-10T21:00:00Z"))] + [x for x in g if x[0] >= ts("2017-07-09T00:00:00Z")]
    silent = g if silent is None else intersect(silent, g)
segs = rc.segments(members[0], date(2010, 6, 7), date(2026, 8, 28))
opened = [(int(s.open.timestamp()), int(s.close.timestamp())) for s in segs]
lo, hi = opened[0][0], opened[-1][1]
closed = subtract([(lo, hi)], opened)
quiet = [(a, b) for a, b in intersect(opened, silent) if b - a >= MIN]
active = [(a, b) for a, b in subtract(closed, silent) if b - a >= 60]
out = Path.home() / f"tmp_trading/calendar-build/compare-{group}.csv"
with out.open("w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["kind", "start_ct", "end_ct", "seconds"])
    for a, b in quiet:
        w.writerow(["silent_in_session", fmt(a), fmt(b), b - a])
    for a, b in active:
        w.writerow(["active_in_closure", fmt(a), fmt(b), b - a])
print(
    group,
    "segments",
    len(opened),
    "silent_in_session",
    len(quiet),
    "active_in_closure",
    len(active),
)
