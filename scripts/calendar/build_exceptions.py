"""Dated session exceptions from CME holiday documents, cross-checked against the bars.

Inside the time window a document covers, a group is open where the document says so and
the regular template is open (documents often omit the daily halt and maintenance break).
Trade dates come from the document. Trade dates outside every document window keep the
exceptions derived from observed silence. Writes exceptions-final.csv and a discrepancy report.
"""

import collections
import csv
import glob
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from strategy_core import reference_calendar as rc

BASE = Path.home() / "tmp_trading/calendar-build"
ACT = BASE / "activity"
CT, NY = ZoneInfo("America/Chicago"), ZoneInfo("America/New_York")
DAY = timedelta(days=1)
REP = {"equity": "ES", "fx": "6E", "energy": "CL", "metals": "GC", "rates": "ZN"}
MEMBERS = {
    "equity": ["ES", "NQ", "YM", "RTY"],
    "fx": ["6E", "6J", "6B", "6S"],
    "energy": ["CL", "NG"],
    "metals": ["GC", "SI"],
    "rates": ["ZN"],
}
SCAN_END = int(datetime(2026, 8, 28, 21, tzinfo=UTC).timestamp())
rc._exceptions = lambda: {}
import pandas_market_calendars as mcal

_open = {d.date() for d in mcal.get_calendar("NYSE").valid_days("2010-01-01", "2028-01-31")}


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


good_fridays = {_easter(y) - 2 * DAY for y in range(2010, 2029)}
special = {date(2012, 10, 29), date(2012, 10, 30), date(2018, 12, 5), date(2025, 1, 9)}
bank_holidays = set()
_d = date(2010, 1, 1)
while _d <= date(2027, 12, 31):
    if _d.weekday() < 5 and _d not in _open and _d not in special and _d not in good_fridays:
        bank_holidays.add(_d)
    _d += DAY


def next_clearing(day):
    day += DAY
    while day.weekday() >= 5 or day in bank_holidays:
        day += DAY
    return day


def stamp(local):
    return int(local.replace(tzinfo=CT).timestamp())


def local(t):
    return datetime.fromtimestamp(t, CT).replace(tzinfo=None)


def ts(text):
    return int(datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp())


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


def silent(group):
    cur = None
    for p in MEMBERS[group]:
        g = []
        for line in open(ACT / f"{p}.jsonl"):
            r = json.loads(line)
            if r["kind"] == "no_record_gap":
                g.append((ts(r["start_utc"]), ts(r["end_exclusive_utc"])))
        if p == "RTY":
            g = [(0, ts("2017-07-10T21:00:00Z"))] + [
                x for x in g if x[0] >= ts("2017-07-09T00:00:00Z")
            ]
        cur = g if cur is None else intersect(cur, g)
    return cur


docs = collections.defaultdict(list)
for path in sorted(glob.glob(str(BASE / "collected/cme-holidays/sessions-*.csv"))):
    for r in csv.DictReader(open(path)):
        if r["group"] in REP:
            docs[(r["group"], r["document"], r["year"], r["holiday"])].append(r)

observed = collections.defaultdict(list)
for r in csv.DictReader(open(BASE / "exceptions-observed.csv")):
    observed[(r["scope"], r["trade_date"])].append(r)

rows_out, report = [], []
for group, rep in REP.items():
    segs = rc.segments(rep, date(2010, 6, 7), date(2027, 12, 31))
    template = collections.defaultdict(list)
    for s in segs:
        template[s.trade_date].append((int(s.open.timestamp()), int(s.close.timestamp())))
    topen = sorted((int(s.open.timestamp()), int(s.close.timestamp()), s.trade_date) for s in segs)
    quiet = silent(group)
    windows = []
    for (g, document, _year, _holiday), items in docs.items():
        if g != group:
            continue
        timed = []
        for r in items:
            if r["action"] in ("closed", "regular") or not r["local_time"]:
                continue
            t = datetime.fromisoformat(f"{r['local_date']}T{r['local_time']}")
            if r["zone"] == "America/New_York":
                t = t.replace(tzinfo=NY).astimezone(CT).replace(tzinfo=None)
            timed.append((stamp(t), r["action"], r["trade_date"]))
        timed.sort()
        if len(timed) < 2:
            continue
        outage = stamp(datetime(2025, 11, 28, 7, 30))
        timed = [
            (
                stamp(datetime(2025, 11, 27, 17)) if t == outage and action == "open" else t,
                action,
                td,
            )
            for t, action, td in timed
        ]
        timed.sort()
        spans, start = [], None
        for t, action, td in timed:
            if action == "open":
                start = (t, td)
            elif start is not None:
                spans.append((start[0], t, td or start[1]))
                start = None
        if not spans:
            continue
        windows.append((timed[0][0], timed[-1][0], spans, document, timed[-1][1]))
    windows.sort()
    kept, last_end = [], 0
    for w in windows:
        if w[0] < last_end:  # a second document over the same days: keep the first, compare
            a = kept[-1]
            lo, hi = max(a[0], w[0]), min(a[1], w[1])
            first = intersect([(s[0], s[1]) for s in a[2]], [(lo, hi)])
            second = intersect([(s[0], s[1]) for s in w[2]], [(lo, hi)])
            if first != second:
                report.append([group, "documents_disagree", a[3], w[3], local(lo), local(hi)])
            if w[1] <= a[1]:
                continue
            w = (
                a[1],
                w[1],
                [(max(x[0], a[1]), x[1], x[2]) for x in w[2] if x[1] > a[1]],
                w[3],
                w[4],
            )
        kept.append(w)
        last_end = w[1]
    pieces = collections.defaultdict(list)  # trade date -> [(open, close)]
    touched = {}  # trade date -> document
    inside = [(a, b) for a, b, _ in topen]
    banned = []  # template time closed by a document
    for w0, w1, spans, document, last_action in kept:
        for a, b, td in topen:
            if b > w0 and a < w1:
                touched.setdefault(td, document)
        closed = []
        cur = w0
        for o, c, _ in sorted(spans):
            if o > cur:
                closed.append((cur, o))
            cur = max(cur, c)
        if cur < w1:
            closed.append((cur, w1))
        if last_action in ("halt", "close"):  # the rest of that template segment stays closed
            ended = {td for a, b, td in topen if a < w1 <= b}
            closed += [(max(a, w1), b) for a, b, td in topen if td in ended and b > w1]
        banned += closed
        for o, c, td in spans:
            for a, b in intersect([(o, c)], inside):
                if b - a < 60:
                    continue
                day = date.fromisoformat(td) if td else next(t for x, y, t in topen if x <= a < y)
                if day in bank_holidays:  # a traded bank holiday settles on the next clearing date
                    day = next_clearing(day)
                pieces[day].append((a, b))
                touched.setdefault(day, document)
                if b <= SCAN_END:
                    dead = sum(y - x for x, y in intersect([(a, b)], quiet))
                    if dead >= b - a - 120:
                        report.append(
                            [
                                group,
                                "open_in_document_no_bars",
                                document,
                                day.isoformat(),
                                local(a),
                                local(b),
                            ]
                        )
                    elif dead >= 1800:
                        report.append(
                            [
                                group,
                                "open_in_document_partly_silent",
                                document,
                                day.isoformat(),
                                local(a),
                                local(b),
                                dead,
                            ]
                        )
        if w1 <= SCAN_END:
            for a, b in closed:
                live = (b - a) - sum(y - x for x, y in intersect([(a, b)], quiet))
                if live >= 300:
                    report.append(
                        [
                            group,
                            "bars_while_document_closed",
                            document,
                            "",
                            local(a),
                            local(b),
                            live,
                        ]
                    )
    banned.sort()
    covered = sorted([(w[0], w[1]) for w in kept] + banned)
    for a, b, td in topen:  # template time outside every window and not closed by a document
        if td not in touched:
            continue
        cur = a
        for x, y in covered:
            if y <= cur or x >= b:
                continue
            if x > cur:
                pieces[td].append((cur, x))
            cur = max(cur, y)
        if cur < b:
            pieces[td].append((cur, b))
    for day in sorted(touched):
        got = sorted({(a, b) for a, b in pieces.get(day, []) if b - a >= 60})
        merged = []
        for a, b in got:
            if merged and a <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], b))
            else:
                merged.append((a, b))
        if merged == sorted(template.get(day, [])):
            continue
        document = touched[day]
        obs = observed.get((group, day.isoformat()))
        if obs is not None:
            same = [(r["open_local"], r["close_local"]) for r in obs if r["kind"] != "closed"] == [
                (local(a).isoformat(timespec="minutes"), local(b).isoformat(timespec="minutes"))
                for a, b in merged
            ]
        else:
            same = False
        scanned = (bool(merged) and merged[-1][1] <= SCAN_END) or (
            not merged and day <= date(2026, 8, 28)
        )
        evidence = "document+observed" if same else "document"
        if scanned and not same:
            report.append(
                [
                    group,
                    "differs_from_observed",
                    document,
                    day.isoformat(),
                    [(str(local(a)), str(local(b))) for a, b in merged],
                    [(r["open_local"], r["close_local"]) for r in obs]
                    if obs
                    else "regular in the bars",
                ]
            )
        if not merged:
            rows_out.append(
                [
                    group,
                    day.isoformat(),
                    0,
                    "",
                    "",
                    "America/Chicago",
                    "closed",
                    evidence,
                    "cme-holiday-files",
                    document,
                ]
            )
        for i, (a, b) in enumerate(merged):
            rows_out.append(
                [
                    group,
                    day.isoformat(),
                    i,
                    local(a).isoformat(timespec="minutes"),
                    local(b).isoformat(timespec="minutes"),
                    "America/Chicago",
                    "holiday",
                    evidence,
                    "cme-holiday-files",
                    document,
                ]
            )
    for (g, day), items in observed.items():
        if g == group and date.fromisoformat(day) not in touched:
            for r in items:
                rows_out.append(
                    [
                        g,
                        day,
                        r["segment"],
                        r["open_local"],
                        r["close_local"],
                        r["zone"],
                        r["kind"],
                        "observed",
                        "bars",
                        "No schedule document transcribed for this date",
                    ]
                )
    # A document's closed weekday with no open/close pair of its own (a Friday holiday, say)
    # never forms a window above, so record it here.
    written = {r[1] for r in rows_out if r[0] == group}
    for (g, document, _year, _holiday), items in docs.items():
        for r in items:
            day = r["local_date"]
            if g != group or r["action"] != "closed" or day in written:
                continue
            if date.fromisoformat(day).isoweekday() > 5:
                continue
            written.add(day)
            rows_out.append(
                [
                    group,
                    day,
                    0,
                    "",
                    "",
                    "America/Chicago",
                    "closed",
                    "document",
                    "cme-holiday-files",
                    document,
                ]
            )
rows_out.sort(key=lambda r: (r[0], r[1], int(r[2])))
with open(BASE / "exceptions-final.csv", "w", newline="") as f:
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
    w.writerows(rows_out)
with open(BASE / "exceptions-report.csv", "w", newline="") as f:
    csv.writer(f).writerows(report)
c = collections.Counter(r[7] for r in rows_out)
print("rows", len(rows_out), dict(c))
print(collections.Counter((r[0], r[1]) for r in report))
