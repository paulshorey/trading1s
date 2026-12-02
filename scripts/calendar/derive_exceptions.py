"""Derive dated session exceptions from group-wide silence observed inside scheduled sessions.

Usage: derive_exceptions.py OUT.csv REVIEW.csv
Reads the activity audits in ~/tmp_trading/calendar-build/activity (through 2026-08-30 UTC).
"""

import csv
import json
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas_market_calendars as mcal
from strategy_core import reference_calendar as rc

ACT = Path.home() / "tmp_trading/calendar-build/activity"
CT = ZoneInfo("America/Chicago")
DAY = timedelta(days=1)
GROUPS = {
    "equity": ["ES", "NQ", "YM", "RTY"],
    "fx": ["6E", "6J", "6B", "6S"],
    "energy": ["CL", "NG"],
    "metals": ["GC", "SI"],
    "rates": ["ZN"],
}
MIN = 1800
LAST = date(2026, 8, 28)  # last trade date fully inside the scanned range
NEW_LABEL = date(2026, 6, 19)  # Friday holiday sessions take the next clearing date from here
ANNOUNCED = {
    date(2012, 10, 29),
    date(2012, 10, 30),
    date(2018, 12, 4),
    date(2018, 12, 5),
    date(2025, 1, 9),
}


def ts(text):
    return int(datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp())


def load(product):
    gaps, cond = [], {}
    for line in open(ACT / f"{product}.jsonl"):
        r = json.loads(line)
        if r["kind"] == "no_record_gap":
            gaps.append((ts(r["start_utc"]), ts(r["end_exclusive_utc"])))
        elif r["kind"] == "utc_day":
            cond[r["date"]] = r["dataset_condition"]
    return gaps, cond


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


def holidays():
    """Weekdays without CME clearing, plus the days around which hours are shortened."""
    nyse = mcal.get_calendar("NYSE")
    open_days = {d.date() for d in nyse.valid_days("2010-01-01", "2027-12-31")}
    special = {date(2012, 10, 29), date(2012, 10, 30), date(2018, 12, 5), date(2025, 1, 9)}
    clearing, near = set(), set()
    d = date(2010, 1, 1)
    while d <= date(2027, 12, 31):
        if d.weekday() < 5 and d not in open_days and d not in special:
            clearing.add(d)
        d += DAY
    for year in range(2010, 2028):
        first = date(year, 10, 1)
        columbus = first + timedelta(days=(7 - first.weekday()) % 7 + 7)
        fixed = [
            columbus,
            date(year, 11, 11),
            date(year, 12, 24),
            date(year, 12, 25),
            date(year, 12, 31),
            date(year, 1, 1),
            date(year, 7, 4),
        ]
        for h in fixed:
            for k in range(-4, 5):
                near.add(h + k * DAY)
    for h in clearing | ANNOUNCED:
        for k in range(-4, 5):
            near.add(h + k * DAY)
    return clearing, near


def snap(t):
    r = round(t / 300) * 300
    return (r, True) if abs(r - t) <= 120 else (t - t % 60, False)


def local(t):
    return datetime.fromtimestamp(t, CT).replace(tzinfo=None)


def next_clearing(day, clearing):
    day += DAY
    while day.weekday() >= 5 or day in clearing:
        day += DAY
    return day


rc._exceptions = lambda: {}  # derive from the regular template alone
clearing, near = holidays()


def _easter(year):
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    return date(year, (h + l - 7 * m + 114) // 31, (h + l - 7 * m + 114) % 31 + 1)


GOOD_FRIDAYS = {_easter(y) - 2 * DAY for y in range(2010, 2029)}
out_rows, review = [], []
for group, members in GROUPS.items():
    silent, cond = None, None
    for p in members:
        g, c = load(p)
        cond = cond or c
        if p == "RTY":
            g = [(0, ts("2017-07-10T21:00:00Z"))] + [
                x for x in g if x[0] >= ts("2017-07-09T00:00:00Z")
            ]
        silent = g if silent is None else intersect(silent, g)
    segs = rc.segments(members[0], date(2010, 6, 7), LAST)
    by_date = {}
    for s in segs:
        by_date.setdefault(s.trade_date, []).append(
            (int(s.open.timestamp()), int(s.close.timestamp()))
        )
    template = {d: list(v) for d, v in by_date.items()}
    pieces = {}  # trade date -> list of open pieces after removing scheduled silence
    flagged = set()
    j = 0
    for day in sorted(by_date):
        for lo, hi in by_date[day]:
            cuts = []
            while j < len(silent) and silent[j][1] <= lo:
                j += 1
            k = j
            while k < len(silent) and silent[k][0] < hi:
                a, b = max(lo, silent[k][0]), min(hi, silent[k][1])
                if b - a >= MIN:
                    da, db = local(a).date(), local(b - 1).date()
                    utc_days = {
                        datetime.fromtimestamp(t, UTC).date().isoformat() for t in (a, b - 1)
                    }
                    degraded = any(cond.get(u) == "degraded" for u in utc_days)
                    scheduled = (da in near or db in near) and not degraded
                    if scheduled:
                        (sa, oka), (sb, okb) = (
                            (a, True) if a == lo else snap(a),
                            (b, True) if b == hi else snap(b),
                        )
                        cuts.append((sa, sb))
                        if not (oka and okb):
                            review.append([group, "unsnapped_holiday", local(a), local(b), b - a])
                        flagged.add(day)
                    else:
                        review.append(
                            [group, "degraded" if degraded else "other", local(a), local(b), b - a]
                        )
                k += 1
            cur = lo
            for a, b in cuts:
                if a - cur >= 60:
                    pieces.setdefault(day, []).append((cur, a))
                cur = max(cur, b)
            if hi - cur >= 60:
                pieces.setdefault(day, []).append((cur, hi))
            pieces.setdefault(day, [])
    final = {}
    for day in sorted(pieces):
        target = day
        if day in clearing and day not in GOOD_FRIDAYS:  # Good Friday sessions keep Friday
            target = next_clearing(day, clearing)
        final.setdefault(target, []).extend(pieces[day])
        final.setdefault(day, [])
    for day in sorted(final):
        got = sorted(final[day])
        if got == template.get(day, []):
            continue
        if not got:
            out_rows.append(
                [
                    group,
                    day.isoformat(),
                    0,
                    "",
                    "",
                    "America/Chicago",
                    "closed",
                    "observed",
                    "bars",
                    "",
                ]
            )
            continue
        for i, (a, b) in enumerate(got):
            out_rows.append(
                [
                    group,
                    day.isoformat(),
                    i,
                    local(a).isoformat(timespec="minutes"),
                    local(b).isoformat(timespec="minutes"),
                    "America/Chicago",
                    "holiday",
                    "observed",
                    "bars",
                    "",
                ]
            )
with open(sys.argv[1], "w", newline="") as f:
    w = csv.writer(f, lineterminator="\n")
    w.writerow(
        [
            "scope",
            "trade_date",
            "segment",
            "open_local",
            "close_local",
            "zone",
            "kind",
            "evidence",
            "source",
            "note",
        ]
    )
    w.writerows(out_rows)
with open(sys.argv[2], "w", newline="") as f:
    w = csv.writer(f, lineterminator="\n")
    w.writerow(["group", "class", "start_ct", "end_ct", "seconds"])
    w.writerows(review)
print("exception rows", len(out_rows), "review", len(review))
