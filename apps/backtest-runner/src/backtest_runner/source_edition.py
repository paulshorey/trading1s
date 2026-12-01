"""A bounded, explicitly dated reference edition for native partition building."""

import json
import re
from datetime import date
from pathlib import Path

import numpy as np
from strategy_core.market import MINUTE, Product, SessionCalendar

from .calendars import Session
from .databento_common import to_ns


def read_edition(path: Path):
    edition = json.loads(path.read_text())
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
    if first < 1 or (first - 1) % 60:
        raise ValueError("Invalid calendar origin")
    sessions = []
    opens = []
    closes = []
    known = to_ns(edition["known_at"])
    for day, intervals in sorted(edition["sessions"].items()):
        d = date.fromisoformat(day)
        if d > date(2022, 12, 31) or not intervals:
            raise ValueError("Expected development sessions through 2022")
        previous = closes[-1] if closes else None
        for start, end in intervals:
            o, c = to_ns(start), to_ns(end)
            if o % MINUTE or c % MINUTE or o >= c or (closes and o < closes[-1]) or known > o:
                raise ValueError("Invalid or unpublished scheduled interval")
            opens.append(o)
            closes.append(c)
        sessions.append(Session(d, to_ns(intervals[0][0]), closes[-1], previous or opens[0]))
    if not sessions:
        raise ValueError("Empty calendar edition")
    for symbol, ref in edition["deliveries"].items():
        if not product.is_outright(symbol) or not ref["source"]:
            raise ValueError("Invalid delivery evidence")
        listed, exclude = (date.fromisoformat(ref[k]) for k in ("listed", "exclude_from"))
        if ref["delivery_month"] != str(product.contract_month(symbol, listed)):
            raise ValueError("Delivery identity disagrees with symbol")
        if listed >= exclude or date.fromisoformat(ref["last_trade"]) < exclude:
            raise ValueError("Eligibility cutoff must precede expiry")
        for k in ("first_notice", "first_intent"):
            if ref.get(k) and date.fromisoformat(ref[k]) < exclude:
                raise ValueError("Eligibility cutoff after delivery deadline")
    return (
        edition,
        product,
        SessionCalendar(edition["calendar_source"], np.array(opens), np.array(closes)),
        sessions,
    )
