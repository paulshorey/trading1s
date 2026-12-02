"""Dated GC source editions for independent, cold-start development years."""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from strategy_core import reference_calendar as rc
from strategy_core.market import PX


def annual_edition(year):
    if not 2011 <= year <= 2022:
        raise ValueError("Expected a complete GC development year from 2011 through 2022")
    start, end = date(year, 1, 1), date(year, 12, 31)
    segments = rc.segments("GC", start, end)
    first, last = segments[0].trade_date, segments[-1].trade_date
    terms = [
        row
        for row in rc.rows("product_terms.csv")
        if row["product"] == "GC"
        and row["valid_from"] <= str(first)
        and row["valid_through"] >= str(last)
    ]
    if len(terms) != 1:
        raise ValueError("Need one verified GC tick and multiplier regime for the year")
    term = terms[0]
    sessions = defaultdict(list)
    for segment in segments:
        sessions[str(segment.trade_date)].append(
            [segment.open.isoformat(), segment.close.isoformat()]
        )
    prior = rc.segments("GC", rc.FIRST, start - timedelta(days=1))
    ordinal = 1 + sum(int((seg.close - seg.open).total_seconds()) for seg in prior)
    deliveries = {}
    identities = {}
    for row in rc.contracts():
        if (
            row["product"] != "GC"
            or not row["first_observed"]
            or row["first_observed"] > str(last)
            or row["last_trade"] < str(first)
        ):
            continue
        symbol = row["symbol"]
        month = date.fromisoformat(row["delivery_month"] + "-01")
        if symbol in identities:
            raise ValueError(f"Ambiguous GC delivery in year {year}: {symbol}")
        identities[symbol] = str(month)
        if month.month % 2 or month > date(year + 1, 2, 1) or month.year < year:
            continue
        # The previous session must actually trade before a candidate can win.
        # First observed is a conservative bound on listing, in UTC.
        cutoff = month - timedelta(days=7)
        if cutoff <= first:
            continue
        deliveries[symbol] = dict(
            delivery_month=str(month),
            listed=row["first_observed"],
            exclude_from=str(cutoff),
            first_notice=row["first_notice"],
            last_trade=row["last_trade"],
            source=row["source"],
        )
    if len(deliveries) != 7:
        raise ValueError(f"Expected seven evidenced standard GC delivery months for {year}")
    return dict(
        product="GC",
        tick_size_fixed=int(Decimal(term["tick_size"]) * PX),
        multiplier=float(term["multiplier"]),
        settlement="physical",
        source=term["source"],
        calendar_source="reference_calendar:GC",
        calendar_edition=rc.edition(),
        # Legacy v5 edition clock availability anchor. No schedule publication time
        # is inferred; this experiment uses the retrospective calendar from its start.
        known_at=segments[0].open.isoformat(),
        first_ordinal=ordinal,
        sessions=sessions,
        deliveries=deliveries,
        observed_delivery_months=identities,
    )
