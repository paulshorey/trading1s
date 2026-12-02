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


def us(day):  # CME business day
    if day.year > 2040:
        raise ValueError(f"{day} is beyond the business-day calendar")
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


def last_trade(root, y, m):
    if root in ("ES", "NQ", "YM", "RTY"):
        d = nth_weekday(y, m, 4, 3)
        return (d if us(d) else back(d, 1)), "08:30"
    if root in ("6B", "6E", "6J", "6S"):
        return back(nth_weekday(y, m, 2, 3), 2), "09:16"
    if root == "6L":
        py, pm = prev_month(y, m)
        d = last_bd(py, pm, lambda x: br(x))
        return d, "09:15"
    if root == "CL":
        py, pm = prev_month(y, m)
        d25 = date(py, pm, 25)
        ref = d25 if us(d25) else back(d25, 1)
        return back(ref, 3), "13:30"
    if root == "NG":
        py, pm = prev_month(y, m)
        return back(last_bd(py, pm), 2), "13:30"
    if root in ("GC", "SI", "PL"):
        return back(last_bd(y, m), 2), {"GC": "12:30", "SI": "12:25", "PL": "12:05"}[root]
    if root == "ZN":
        return back(last_bd(y, m), 7), "12:01"
    raise KeyError(root)


def first_notice(root, y, m):
    if root in ("GC", "SI", "PL", "ZN"):
        py, pm = prev_month(y, m)
        return last_bd(py, pm)
    return None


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
        for (y, m), (symbol, first, last, rows, vol, ids) in sorted(merged.items()):
            lt, tm = last_trade(root, y, m)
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
