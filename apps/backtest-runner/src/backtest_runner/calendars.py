"""Scheduled-open sessions from exchange calendars (pandas_market_calendars).

Errors here change candle contents, so the session report flags trades during
scheduled closures; Databento's `status` schema can cross-check the calendar later.
"""

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from importlib.metadata import version
from zoneinfo import ZoneInfo

import numpy as np
import pandas_market_calendars as mcal
from strategy_core.market import SECOND, Product, SessionCalendar

# Trading-time ordinals (and so phases) count scheduled-open slots from the first session on
# or after this date, the start of Databento's CME history. Every run, contract, and stored
# row shares it; changing it relabels phases but changes no candle or indicator value.
PHASE_ORIGIN = date(2010, 1, 1)
DAY = timedelta(days=1)
CHICAGO = ZoneInfo("America/Chicago")

# The CME Globex holiday workbooks assign both segments to the Tuesday trade
# date, with a noon halt and 17:00 reopening on Monday in Chicago time.
GC_2021_HOLIDAYS = {
    date(2021, 1, 18),
    date(2021, 2, 15),
    date(2021, 5, 31),
    date(2021, 7, 5),
    date(2021, 9, 6),
}
GC_TRADE_DATE_OVERRIDES = {
    date(2010, 7, 5): date(2010, 7, 6),
    **{day: day + DAY for day in GC_2021_HOLIDAYS},
    date(2021, 11, 25): date(2021, 11, 26),
}


def chicago_hour(day: date, hour: int) -> int:
    return int(datetime(day.year, day.month, day.day, hour, tzinfo=CHICAGO).timestamp()) * SECOND


@dataclass(frozen=True)
class Session:
    trade_date: date
    open: int
    close: int
    after: int  # close of the previous session: the closure before this one starts here
    holiday_segment_date: date | None = None  # original calendar label for an earlier segment


def load_sessions(
    product: Product,
    start: date,
    end: date,
    warmup: int,
    gc_history: bool = False,
) -> tuple[SessionCalendar, list[Session], list[Session]]:
    """The calendar, `warmup` sessions before `start`, and trading sessions `start..end`."""
    if end < start:
        raise ValueError("end is before start")
    if start < PHASE_ORIGIN:
        raise ValueError(f"Sessions before {PHASE_ORIGIN} are not supported")
    if gc_history and product.root != "GC":
        raise ValueError("Historical COMEX corrections apply only to GC")
    cal = mcal.get_calendar(product.calendar)
    schedule = cal.schedule(start_date=PHASE_ORIGIN, end_date=end + timedelta(days=7))
    opens, closes, sessions = [], [], []
    previous_close = None
    for day, row in schedule.iterrows():
        trade_date = day.date()
        o, c = row["market_open"].value, row["market_close"].value
        if gc_history and trade_date < date(2015, 9, 21):
            # COMEX 15-387 moved the regular close from 16:15 to 16:00 CT.
            local = row["market_close"].tz_convert(CHICAGO)
            if (local.hour, local.minute) == (16, 0):
                c += 15 * 60 * SECOND
            # CME Globex Independence Day 2010, COMEX schedule (all times CT).
            if trade_date in (date(2010, 7, 2), date(2010, 7, 5)):
                hour = 15 if trade_date.day == 2 else 12
                c = local.replace(hour=hour, minute=15).value
        if gc_history and trade_date in GC_2021_HOLIDAYS:
            o = chicago_hour(trade_date - DAY, 17)
            c = chicago_hour(trade_date, 12)
        elif gc_history and trade_date - DAY in GC_2021_HOLIDAYS:
            o = chicago_hour(trade_date - DAY, 17)
            c = chicago_hour(trade_date, 16)
        if "break_start" in schedule.columns and row["break_start"] < row["break_end"]:
            opens += [o, row["break_end"].value]
            closes += [row["break_start"].value, c]
        else:
            opens.append(o)
            closes.append(c)
        sessions.append(Session(trade_date, o, c, o if previous_close is None else previous_close))
        previous_close = c
    calendar = SessionCalendar(
        f"{product.calendar} (pandas_market_calendars {version('pandas_market_calendars')})"
        + (" GC historical hours v2" if gc_history else ""),
        np.array(opens, np.int64),
        np.array(closes, np.int64),
    )
    if gc_history:
        by_date = {session.trade_date: session for session in sessions}
        for holiday, trade_date in GC_TRADE_DATE_OVERRIDES.items():
            if holiday > end:
                continue
            if holiday not in by_date or trade_date not in by_date:
                raise ValueError(f"Expected both GC holiday intervals for {trade_date}")
            early = by_date.pop(holiday)
            by_date[trade_date] = replace(
                by_date[trade_date],
                open=early.open,
                after=early.after,
                holiday_segment_date=holiday,
            )
        sessions = list(by_date.values())
    trading = [s for s in sessions if start <= s.trade_date <= end]
    if not trading:
        raise ValueError(f"No {product.root} sessions between {start} and {end}")
    first = sessions.index(trading[0])
    return calendar, sessions[max(first - warmup, 0) : first], trading
