"""Build monthly native source shards from the pinned clearing calendar and contract terms."""

from collections import defaultdict
from datetime import date, datetime, timedelta
from functools import cache

from strategy_core import reference_calendar as rc

from .session_pilot import build_sessions
from .source_edition import validate_edition

# The first archived GC 2021 decision has this ordinal in the verified v4 manifest.
GC_ANCHOR = date(2021, 1, 4), 235107901


@cache
def schedule(product):
    groups = defaultdict(list)
    for segment in rc.segments(product, rc.FIRST, rc.LAST):
        groups[segment.trade_date].append(segment)
    ordinal = 1
    starts = {}
    for day, segments in groups.items():
        starts[day] = ordinal
        ordinal += sum(int((s.close - s.open).total_seconds()) for s in segments)
    if product == "GC":
        shift = GC_ANCHOR[1] - starts[GC_ANCHOR[0]]
        starts = {d: n + shift for d, n in starts.items()}
    return groups, starts


def lead_cutoff(product, row):
    """The first clearing date on which a delivery may no longer lead its product: a
    declared conservative research cutoff, independent of relative volume. Cash-settled
    deliveries stop on their last trade date. GC stops seven calendar days before its
    delivery month. Other deliverables stop seven days before the earlier of first
    notice and last trade."""
    deadline = date.fromisoformat(row["first_notice"] or row["last_trade"])
    deadline = min(deadline, date.fromisoformat(row["last_trade"]))
    if rc.products()[product]["settlement"] == "cash":
        return deadline
    if product == "GC":
        month = date.fromisoformat(row["delivery_month"] + "-01")
        return min(deadline, month - timedelta(days=7))
    return deadline - timedelta(days=7)


def source_editions(product, start, end):
    if product not in rc.products() or not rc.FIRST <= start <= end <= rc.LAST:
        raise ValueError("Invalid product or dates outside the reference calendar")
    groups, ordinals = schedule(product)
    chunks = defaultdict(list)
    previous = {}
    prior = None
    for day in groups:
        if start <= day <= end:
            term, _ = rc.product_term(product, day)
            chunks[(day.year, day.month, term["valid_from"])].append((day, term))
            previous[day] = prior
        prior = day
    if not chunks:
        raise ValueError("No scheduled sessions in the requested range")
    listing_rows = {(r["product"], r["delivery_month"]): r for r in rc.rows("listings.csv")}
    edition = rc.edition()
    for chunk in chunks.values():
        days = [d for d, _ in chunk]
        term = chunk[0][1]
        low = groups[days[0]][0].open.date()
        high = groups[days[-1]][-1].close.date()
        # Only listed-by evidence is inferred from actual historic prints. A delivery
        # can participate in a front decision only after positive completed prior volume.
        identities = {}
        deliveries = {}
        listing_evidence = {}
        expiries = {}
        for row in rc.contracts():
            listing = listing_rows.get((product, row["delivery_month"]))
            listed = listing["listed"] if listing else row["first_observed"]
            if (
                row["product"] != product
                or not listed
                or listed > str(high)
                or row["last_trade"] < str(low)
            ):
                continue
            month = row["delivery_month"] + "-01"
            symbol = row["symbol"]
            if symbol in identities:
                raise ValueError(f"Overlapping reference identities for {symbol} in {low}..{high}")
            identities[symbol] = month
            listing_evidence[symbol] = dict(
                date=listed,
                basis=listing["source"] if listing else "listed_by_first_observed_utc_date",
            )
            expiries[symbol] = rc.to_utc(
                datetime.fromisoformat(row["last_trade"] + "T" + row["last_trade_time"]),
                row["zone"],
            ).isoformat()
            cutoff = lead_cutoff(product, row)
            if listed >= str(cutoff):
                continue  # still identify and retain every native print
            deliveries[symbol] = dict(
                delivery_month=month,
                listed=listed,
                listing_basis=listing["source"] if listing else "listed_by_first_observed_utc_date",
                last_trade=row["last_trade"],
                first_notice=row["first_notice"],
                exclude_from=str(cutoff),
                source=row["source"],
            )
        ref = dict(
            product=product,
            reference_edition=edition,
            calendar_source=edition,
            source=term["source"],
            settlement=rc.products()[product]["settlement"],
            tick_size_fixed=rc.product_term(product, days[0])[1],
            multiplier=float(term["multiplier"]),
            first_ordinal=ordinals[days[0]],
            sessions={
                str(d): [[s.open.isoformat(), s.close.isoformat()] for s in groups[d]] for d in days
            },
            deliveries=deliveries,
            listing_evidence=listing_evidence,
            observed_delivery_months=identities,
            last_trade_instants=expiries,
            cutoff_policy="cash_last_trade_gc_month_buffer_other_physical_deadline_buffer_v1",
            ordinal_basis="gc_2021_sealed_anchor" if product == "GC" else "first_reference_segment",
        )
        prev = previous[days[0]]
        if prev:
            ref.update(
                previous_trade_date=str(prev), previous_close=groups[prev][-1].close.isoformat()
            )
        yield ref


def build_reference(product, start, end, output, verify_replay=False):
    from .databento_common import to_ns
    from .native_shards import NativeShards

    editions = list(source_editions(product, start, end))
    first, last = editions[0], editions[-1]
    lo = first.get("previous_close") or next(iter(first["sessions"].values()))[0][0]
    hi = list(last["sessions"].values())[-1][-1][1]
    stream = NativeShards(product, to_ns(lo), to_ns(hi))
    # A clearing date can intersect an archive boundary. Do not publish wholly
    # future sessions merely because an earlier month intersects the native data.
    if (
        to_ns(next(iter(first["sessions"].values()))[-1][1]) <= stream.lo
        or to_ns(list(last["sessions"].values())[-1][0][0]) >= stream.hi
    ):
        raise ValueError("Requested clearing dates extend beyond native archive coverage")
    results = []
    for ref in editions:
        _, terms, cal, sessions = validate_edition(ref)
        period = f"{sessions[0].trade_date}_{sessions[-1].trade_date}"
        results.append(
            build_sessions(
                period,
                output,
                terms,
                cal,
                sessions,
                True,
                ref,
                native=stream,
                verify_replay=verify_replay,
            )
        )
    return results
