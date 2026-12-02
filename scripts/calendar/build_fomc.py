"""FOMC statements, press conferences and minutes from the Federal Reserve's own pages."""

import csv
import re
import sys
from datetime import date, datetime
from pathlib import Path

SRC = Path.home() / "tmp_trading/calendar-build/collected/us/fed"
HIST = "https://www.federalreserve.gov/monetarypolicy/fomchistorical{}.htm"
CAL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
T2011 = "https://www.federalreserve.gov/newsevents/pressreleases/monetary20110324a.htm"
T2013 = "https://www.federalreserve.gov/newsevents/pressreleases/monetary20130313a.htm"
MONTHS = {
    m: i + 1
    for i, m in enumerate(
        [
            "January",
            "February",
            "March",
            "April",
            "May",
            "June",
            "July",
            "August",
            "September",
            "October",
            "November",
            "December",
        ]
    )
}
UNSCHEDULED = {date(2020, 3, 3): "10:00", date(2020, 3, 15): "17:00", date(2020, 3, 23): "08:00"}


def text(block):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", block))


def released(block):
    m = re.search(r"Released\s+([A-Z][a-z]+)\.?\s+(\d{1,2}),\s+(\d{4})", text(block))
    if not m:
        return None
    month = next(v for k, v in MONTHS.items() if k.startswith(m[1][:3]))
    return date(int(m[3]), month, int(m[2]))


def minutes_released(block):
    """The release date written next to the minutes, not the statement's own."""
    m = re.search(
        r"Minutes[^()]{0,40}\(Released\s+([A-Z][a-z]+)\.?\s+(\d{1,2}),\s+(\d{4})", text(block)
    )
    if not m:
        return None
    month = next(v for k, v in MONTHS.items() if k.startswith(m[1][:3]))
    return date(int(m[3]), month, int(m[2]))


meetings = []  # (statement date, press?, minutes date, label, source, scheduled?)
for year in range(2010, 2021):
    page = (SRC / f"fomchistorical{year}.htm").read_text(errors="replace")
    parts = re.split(r'<(?:div|h5) class="panel-heading[^"]*"[^>]*>', page)[1:]
    for part in parts:
        label = text(re.split(r"</h5>|</div>", part)[0]).strip()
        if str(year) not in label:
            continue
        stmt = re.search(r"monetary/?(\d{8})a\d?\.htm", part)
        if not stmt:
            continue  # conference call or meeting without a statement
        day = datetime.strptime(stmt[1], "%Y%m%d").date()
        press = bool(re.search(r"Press Conference", part))
        scheduled = not re.search(r"unscheduled|Conference Call|notation vote", label, re.I)
        minutes = released(part) if scheduled else minutes_released(part)
        meetings.append((day, press, minutes, label, HIST.format(year), scheduled))
page = (SRC / "fomccalendars.htm").read_text(errors="replace")
for chunk in re.split(r'<div class="panel panel-default">', page)[1:]:
    head = re.search(r"(\d{4}) FOMC Meetings", chunk)
    if not head:
        continue
    year = int(head[1])
    for row in re.split(r'<div class="[^"]*row fomc-meeting"', chunk)[1:]:
        month = re.search(r"fomc-meeting__month[^>]*>\s*<strong>([^<]+)</strong>", row)
        days = re.search(r"fomc-meeting__date[^>]*>([^<]+)<", row)
        if not month or not days or "Strategy Meeting" in text(row):
            continue
        names = month[1].replace("Apr/May", "April/May").split("/")
        nums = re.findall(r"\d+", days[1])
        note = days[1].strip()
        last_month = MONTHS.get(
            names[-1][:3] and next((m for m in MONTHS if m.startswith(names[-1][:3])), None)
        )
        day = date(year, last_month, int(nums[-1]))
        stmt = re.search(r"monetary(\d{8})a\.htm", row)
        if stmt:
            day = datetime.strptime(stmt[1], "%Y%m%d").date()
        scheduled = "unscheduled" not in note.lower() and "notation" not in note.lower()
        if not stmt and (day < date(2026, 12, 2) or "cancel" in text(row).lower()):
            continue  # past meeting without a statement (cancelled, notation vote without release)
        press = "Press Conference" in row or year >= 2019
        meetings.append((day, press, released(row), f"{month[1]} {note} {year}", CAL, scheduled))

rows = []
seen = set()
for day, press, minutes, label, source, scheduled in sorted(set(meetings)):
    if day in seen:
        continue
    seen.add(day)
    if day in UNSCHEDULED or not scheduled:
        if day in UNSCHEDULED:
            rows.append(
                [
                    "fomc_statement",
                    day,
                    UNSCHEDULED[day],
                    "America/New_York",
                    "unscheduled",
                    "exact",
                    source,
                    f"Unscheduled action: {label}",
                ]
            )
        if minutes:  # the minutes of an unscheduled meeting still have a release date
            rows.append(
                [
                    "fomc_minutes",
                    minutes,
                    "14:00",
                    "America/New_York",
                    "scheduled",
                    "exact",
                    source,
                    f"Minutes of {label}",
                ]
            )
        continue
    if day >= date(2013, 3, 1):
        st, pc, precision, src = "14:00", "14:30", "exact", T2013
    elif press and day >= date(2011, 4, 27):
        st, pc, precision, src = "12:30", "14:15", "exact", T2011
    else:
        st, pc, precision, src = "14:15", None, "approx", source
    note = label + (
        ""
        if precision == "exact"
        else ". Time is the customary 14:15 of that period, not stated on the page"
    )
    rows.append(
        [
            "fomc_statement",
            day,
            st,
            "America/New_York",
            "scheduled",
            precision,
            src if precision == "exact" else source,
            note,
        ]
    )
    if press and pc:
        rows.append(["fomc_press", day, pc, "America/New_York", "scheduled", "exact", src, label])
    if minutes == date(2013, 4, 10):  # distributed early, so released at 09:00
        rows.append(
            [
                "fomc_minutes",
                minutes,
                "09:00",
                "America/New_York",
                "scheduled",
                "exact",
                "https://www.federalreserve.gov/newsevents/pressreleases/monetary20130410a.htm",
                f"Minutes of {label}. Released at 09:00 instead of the scheduled 14:00 "
                "after an early distribution",
            ]
        )
    elif minutes:
        rows.append(
            [
                "fomc_minutes",
                minutes,
                "14:00",
                "America/New_York",
                "scheduled",
                "approx" if minutes < date(2013, 3, 1) else "exact",
                source,
                f"Minutes of {label}",
            ]
        )
rows.sort(key=lambda r: (r[1], r[0]))
with open(sys.argv[1], "w", newline="") as f:
    w = csv.writer(f, lineterminator="\n")
    w.writerow(
        ["event", "local_date", "local_time", "zone", "status", "precision", "source", "note"]
    )
    for r in rows:
        w.writerow([r[0], r[1].isoformat(), *r[2:]])
import collections

c = collections.Counter((r[0], r[1].year) for r in rows)
for e in ("fomc_statement", "fomc_press", "fomc_minutes"):
    print(e, [c[(e, y)] for y in range(2010, 2028)])
print(
    [
        (r[1].isoformat(), r[2], r[4])
        for r in rows
        if r[0] == "fomc_statement" and (r[1].year in (2011, 2020) or r[1] > date(2026, 6, 1))
    ]
)
