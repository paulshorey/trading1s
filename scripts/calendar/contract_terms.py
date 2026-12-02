"""Compute last-trade and notice dates by rule and compare with each contract's last bar."""

import collections
import csv
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas_market_calendars as mcal

BASE = Path.home() / "tmp_trading/calendar-build"
CT = ZoneInfo("America/Chicago")
DAY = timedelta(days=1)
CODES = "FGHJKMNQUVXZ"
nyse = mcal.get_calendar("NYSE")
OPEN = {d.date() for d in nyse.valid_days("2009-01-01", "2040-12-31")}
SPECIAL = {date(2012, 10, 29), date(2012, 10, 30), date(2018, 12, 5), date(2025, 1, 9)}
bmf = mcal.get_calendar("BMF")
BR_OPEN = {d.date() for d in bmf.valid_days("2009-01-01", "2040-12-31")}


# Days the bars and CME Clearing Advisory 10-475 show were not business days for the NYMEX
# energy contracts: the Friday after Thanksgiving through 2012, and December 31, 2010.
# NGZ0 ended on 2010-11-24, NGF1 on 2010-12-28, CLZ1 on 2011-11-18 and CLZ2 on 2012-11-16,
# each one business day earlier than the plain exchange calendar gives. COMEX gold and
# silver traded their expiring months on those days, so the metals keep the plain calendar.
ENERGY_CLOSED = {date(2010, 11, 26), date(2010, 12, 31), date(2011, 11, 25), date(2012, 11, 23)}
ENERGY_ROOTS = ("CL", "NG")
FX_ROOTS = ("6B", "6E", "6J", "6S")


def columbus(year):
    first = date(year, 10, 1)
    return first + timedelta(days=(7 - first.weekday()) % 7 + 7)


def us(day, root=None):
    """A business day for a product's expiry rules. Columbus Day is a bank holiday, which
    the currency contracts skip: the October serials of 2019, 2024 and 2025 ended on the
    Friday before it."""
    if day.year > 2040:
        raise ValueError(f"{day} is beyond the business-day calendar")
    if root in ENERGY_ROOTS and day in ENERGY_CLOSED:
        return False
    if root in FX_ROOTS and day == columbus(day.year):
        return False
    return day.weekday() < 5 and (day in OPEN or day in SPECIAL)


def br(day):
    if day.year > 2040:
        raise ValueError(f"{day} is beyond the business-day calendar")
    return day in BR_OPEN


def back(day, n, ok=us):
    """The n-th business day strictly before `day`."""
    while n:
        day -= DAY
        if ok(day):
            n -= 1
    return day


def last_bd(year, month, ok=us):
    day = date(year + month // 12, month % 12 + 1, 1)
    return back(day, 1, ok)


def nth_weekday(year, month, weekday, n):
    day = date(year, month, 1)
    day += timedelta(days=(weekday - day.weekday()) % 7)
    return day + timedelta(weeks=n - 1)


def prev_month(y, m):
    return (y, m - 1) if m > 1 else (y - 1, 12)


# Dates CME's own contract calendar lists that differ from the rule below. The Brazilian
# real page (retrieved 2026-12-02) ends June 2027 on the Friday before US Memorial Day and
# January 2028 on December 31, 2027. CME has moved earlier year-end dates one day forward
# once the central bank announced its last PTAX of the year.
CME_LISTED = {("6L", 2027, 6): date(2027, 5, 28), ("6L", 2028, 1): date(2027, 12, 31)}


def last_trade(root, y, m):
    def ok(day):
        return us(day, root)

    if (root, y, m) in CME_LISTED:
        return CME_LISTED[(root, y, m)], "09:15"

    if root in ("ES", "NQ", "YM", "RTY"):
        d = nth_weekday(y, m, 4, 3)
        return (d if ok(d) else back(d, 1, ok)), "08:30"
    if root in FX_ROOTS:
        return back(nth_weekday(y, m, 2, 3), 2, ok), "09:16"
    if root == "6L":
        py, pm = prev_month(y, m)
        return last_bd(py, pm, br), ("14:00" if (y, m) < (2011, 10) else "09:15")
    if root == "CL":
        py, pm = prev_month(y, m)
        d25 = date(py, pm, 25)
        ref = d25 if ok(d25) else back(d25, 1, ok)
        return back(ref, 3, ok), "13:30"
    if root == "NG":
        py, pm = prev_month(y, m)
        return back(last_bd(py, pm, ok), 2, ok), "13:30"
    if root in ("GC", "SI", "PL"):
        clock = {"GC": "12:30", "SI": "12:25", "PL": "12:05"}[root]
        return back(last_bd(y, m, ok), 2, ok), clock
    if root == "ZN":
        return back(last_bd(y, m, ok), 7, ok), "12:01"
    raise KeyError(root)


def first_notice(root, y, m):
    if root in ("GC", "SI", "PL", "ZN"):
        py, pm = prev_month(y, m)
        return last_bd(py, pm, lambda day: us(day, root))
    return None


HORIZON = date(2027, 12, 31)  # the calendar's last date: every expiry up to it is listed
QUARTERLY = (3, 6, 9, 12)
SERIALS_2017 = {
    "6B": (5, 6, 7, 8, 9, 10, 11, 12),
    "6E": (4, 5, 6, 7, 8, 9, 10, 11, 12),
    "6J": (4, 5, 6, 7, 8, 9, 10, 11, 12),
}


def listed(root, y, m):
    """Whether the exchange listed this delivery month, by each product's month cycle.
    The cycles were checked against every outright in the archive's symbol mappings."""
    if root in ("ES", "NQ", "YM", "ZN", "6S"):
        return m in QUARTERLY
    if root == "RTY":
        return m in QUARTERLY and (y, m) >= (2017, 9)
    if root in SERIALS_2017:
        if m in QUARTERLY or y >= 2018:
            return True
        return y == 2017 and m in SERIALS_2017[root]
    return True  # CL, NG, GC, SI, PL and 6L list every month


def universe(root):
    """Every listed delivery month whose last trade falls inside the calendar."""
    found = []
    for y in range(2010, 2029):
        for m in range(1, 13):
            if listed(root, y, m):
                day, _ = last_trade(root, y, m)
                if date(2010, 6, 7) <= day <= HORIZON:
                    found.append((y, m))
    return found


def clamp(rc, root, day, clock):
    """The rule's time, or the session's earlier close when the last day is shortened."""
    wanted = datetime.combine(day, datetime.strptime(clock, "%H:%M").time())
    segs = [s for s in rc.segments(root, day - 7 * DAY, day + DAY) if s.open_local <= wanted]
    if not segs:
        return clock
    last = segs[-1]
    if wanted <= last.close_local or last.close_local.date() != day:
        return clock
    return last.close_local.strftime("%H:%M")


def delivery(symbol, root, last_bar):
    rest = symbol[len(root) :]
    month = CODES.index(rest[0]) + 1
    digits = rest[1:]
    if len(digits) == 2:
        return 2000 + int(digits), month
    for year in range(last_bar.year - 1, last_bar.year + 11):
        if year % 10 == int(digits) and (year, month) >= (last_bar.year, last_bar.month - 1):
            return year, month
    raise ValueError(symbol)


if __name__ == "__main__":
    from strategy_core import reference_calendar as rc

    summary = {}
    out = []
    for root in [
        "6B",
        "6E",
        "6J",
        "6L",
        "6S",
        "CL",
        "ES",
        "GC",
        "NG",
        "NQ",
        "PL",
        "RTY",
        "SI",
        "YM",
        "ZN",
    ]:
        acc = {}
        for r in csv.DictReader(open(BASE / "contracts" / f"{root}.csv")):
            if not re.fullmatch(re.escape(root) + r"[FGHJKMNQUVXZ]\d{1,2}", r["symbol"]):
                continue
            key = (r["symbol"], r["instrument_id"])
            item = acc.setdefault(key, [r["first_bar_utc"], r["last_bar_utc"], 0, 0])
            item[0] = min(item[0], r["first_bar_utc"])
            item[1] = max(item[1], r["last_bar_utc"])
            item[2] += int(r["rows"])
            item[3] += int(r["volume"])
        # merge instrument ids of the same symbol when their activity is within the same listing (gap < 3 years)
        merged = {}
        for (symbol, iid), item in sorted(acc.items(), key=lambda kv: kv[1][0]):
            lastbar = datetime.fromisoformat(item[1]).replace(tzinfo=UTC)
            y, m = delivery(symbol, root, lastbar.astimezone(CT))
            cur = merged.setdefault((y, m), [symbol, item[0], item[1], 0, 0, set()])
            cur[1] = min(cur[1], item[0])
            cur[2] = max(cur[2], item[1])
            cur[3] += item[2]
            cur[4] += item[3]
            cur[5].add(iid)
        stats = collections.Counter()
        for y, m in universe(root):  # listed months the scan never saw
            if (y, m) not in merged:
                merged[(y, m)] = [f"{root}{CODES[m - 1]}{y % 10}", "", "", 0, 0, set()]
        for (y, m), (symbol, first, last, rows, vol, ids) in sorted(merged.items()):
            lt, tm = last_trade(root, y, m)
            tm = clamp(rc, root, lt, tm) if lt <= HORIZON else tm
            if not last:
                cls = "none_past" if lt < date(2026, 8, 28) else "none_future"
                stats[cls] += 1
                out.append(
                    [root, f"{y}-{m:02d}", symbol, "", "", lt.isoformat(), tm, cls, "", 0, 0, 0]
                )
                continue
            lastbar = datetime.fromisoformat(last).replace(tzinfo=UTC).astimezone(CT)
            expected = datetime.combine(lt, datetime.strptime(tm, "%H:%M").time(), CT)
            delta = (lastbar - expected).total_seconds()
            expired = expected < datetime(2026, 8, 28, tzinfo=CT)
            if not expired:
                cls = "open"
            elif lastbar.date() == lt and -3600 <= delta < 60:
                cls = "match"
            elif lastbar.date() == lt:
                cls = "same_day"
            elif delta < 0:
                cls = "early"
            else:
                cls = "LATE"
            stats[cls] += 1
            out.append(
                [
                    root,
                    f"{y}-{m:02d}",
                    symbol,
                    first,
                    last,
                    lt.isoformat(),
                    tm,
                    cls,
                    round(delta),
                    rows,
                    vol,
                    len(ids),
                ]
            )
        summary[root] = dict(stats)
    with open(BASE / "contract-compare.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "product",
                "delivery",
                "symbol",
                "first_bar_utc",
                "last_bar_utc",
                "rule_last_trade",
                "rule_time_ct",
                "class",
                "delta_s",
                "rows",
                "volume",
                "ids",
            ]
        )
        w.writerows(out)
    for k, v in summary.items():
        print(k, v)
