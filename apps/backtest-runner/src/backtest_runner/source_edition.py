"""A bounded, explicitly dated reference edition for native partition building."""

import json
import re
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
from strategy_core.market import MINUTE, MONTH_CODES, Product, SessionCalendar

from .calendars import Session
from .databento_common import to_ns


def read_edition(path: Path):
    edition = json.loads(path.read_text())
    if "reference_edition" in edition:
        from .reference_source import source_editions

        dates = sorted(map(date.fromisoformat, edition["sessions"]))
        if not dates or list(source_editions(edition["product"], dates[0], dates[-1])) != [edition]:
            raise ValueError("Supplied source differs from the pinned reference calendar")
    return validate_edition(edition)


def validate_edition(edition):
    root = edition["product"]
    if (
        not re.fullmatch("[A-Z0-9]+", root)
        or not edition["source"]
        or not edition["calendar_source"]
    ):
        raise ValueError("Missing dated product/calendar evidence")
    tick = edition["tick_size_fixed"]
    multiplier = edition["multiplier"]
    if not isinstance(tick, int) or tick <= 0 or not np.isfinite(multiplier) or multiplier <= 0:
        raise ValueError("Invalid tick or multiplier")
    product = Product(
        root, root, "GLBX.MDP3", tick, tick * multiplier / 1e9, edition["calendar_source"]
    )
    first = edition["first_ordinal"]
    if type(first) is not int or first < 1 or (first - 1) % 60:
        raise ValueError("Invalid calendar origin")
    sessions = []
    opens = []
    closes = []
    reference = edition.get("reference_edition")
    known = None if reference else to_ns(edition["known_at"])
    for day, intervals in sorted(edition["sessions"].items()):
        d = date.fromisoformat(day)
        if (
            not date(2010, 6, 6) <= d <= (date(2027, 12, 31) if reference else date(2022, 12, 31))
            or not intervals
        ):
            raise ValueError("Scheduled date outside source edition coverage or empty intervals")
        previous = closes[-1] if closes else None
        for start, end in intervals:
            o, c = to_ns(start), to_ns(end)
            if (
                o % MINUTE
                or c % MINUTE
                or o >= c
                or (closes and o < closes[-1])
                or (known is not None and known > o)
            ):
                raise ValueError("Invalid or unpublished scheduled interval")
            opens.append(o)
            closes.append(c)
        if datetime.fromtimestamp(closes[-1] // 1_000_000_000, UTC).date() != d:
            raise ValueError("Final close disagrees with venue trade date")
        sessions.append(Session(d, to_ns(intervals[0][0]), closes[-1], previous or opens[0]))
    if not sessions:
        raise ValueError("Empty calendar edition")
    previous = edition.get("previous_trade_date")
    if bool(previous) != bool(edition.get("previous_close")):
        raise ValueError("Supply both the previous trade date and close")
    if previous and (
        date.fromisoformat(previous) >= sessions[0].trade_date
        or to_ns(edition["previous_close"]) > sessions[0].open
        or datetime.fromtimestamp(to_ns(edition["previous_close"]) // 1_000_000_000, UTC).date()
        != date.fromisoformat(previous)
    ):
        raise ValueError("Invalid preceding trade date")
    identities = dict(edition["observed_delivery_months"])
    for symbol, ref in edition["deliveries"].items():
        if not product.is_outright(symbol) or not ref["source"]:
            raise ValueError("Invalid delivery evidence")
        listed, exclude = (date.fromisoformat(ref[k]) for k in ("listed", "exclude_from"))
        if symbol in identities and identities[symbol] != ref["delivery_month"]:
            raise ValueError("Conflicting delivery identity")
        identities[symbol] = ref["delivery_month"]
        if (
            not reference
            and edition.get("settlement") != "cash"
            and not (ref.get("first_notice") or ref.get("first_intent"))
        ):
            raise ValueError("Physical delivery needs dated delivery deadline evidence")
        if listed >= exclude or date.fromisoformat(ref["last_trade"]) < exclude:
            raise ValueError("Eligibility cutoff must precede expiry")
        for k in ("first_notice", "first_intent"):
            if ref.get(k) and date.fromisoformat(ref[k]) < exclude:
                raise ValueError("Eligibility cutoff after delivery deadline")
    for symbol, month in identities.items():
        d = date.fromisoformat(month)
        suffix = symbol[len(root) + 1 :]
        if (
            not product.is_outright(symbol)
            or d.day != 1
            or symbol[len(root)] != MONTH_CODES[d.month - 1]
            or not str(d.year).endswith(suffix)
        ):
            raise ValueError(f"Delivery identity disagrees with symbol: {symbol}")
    if len(set(identities.values())) != len(identities):
        raise ValueError("Delivery alias needs a dated identity transition")
    return (
        edition,
        product,
        SessionCalendar(edition["calendar_source"], np.array(opens), np.array(closes)),
        sessions,
    )
