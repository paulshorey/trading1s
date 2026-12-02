"""Check, print and materialize the reference calendar."""

from datetime import date, datetime
from importlib.metadata import version

from strategy_core import reference_calendar as rc


def summary(start: date, end: date) -> dict:
    """Validation problems and row counts for the packaged reference files."""
    products = {}
    for product in rc.products():
        found = rc.segments(product, start, end)
        products[product] = {
            "segments": len(found),
            "trade_dates": len({s.trade_date for s in found}),
            "exception_segments": sum(s.kind != "regular" for s in found),
        }
    events = {}
    for event in rc.event_types():
        span = rc.coverage(event)
        if span is None:
            continue  # reported by problems()
        found = rc.occurrences(event, max(span[0], start), min(span[1], end))
        events[event] = {
            "occurrences": len(found),
            "covered_from": span[0].isoformat(),
            "covered_through": span[1].isoformat(),
        }
    return {
        "edition": rc.edition(),
        "problems": rc.problems(start, end),
        "products": products,
        "events": events,
        "contracts": len(rc.contracts()),
    }


def session_rows(product: str, start: date, end: date):
    for s in rc.segments(product, start, end):
        yield {
            "product": s.product,
            "trade_date": s.trade_date.isoformat(),
            "segment": s.index,
            "open_utc": s.open.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "close_utc": s.close.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "open_local": s.open_local.isoformat(timespec="minutes"),
            "close_local": s.close_local.isoformat(timespec="minutes"),
            "zone": s.zone,
            "kind": s.kind,
            "evidence": s.evidence,
            "source": s.source,
        }


def event_rows(start: date, end: date, product: str | None = None, events=()):
    """Occurrences by local date, in time order, optionally limited to one product's events."""
    found = []
    for event, kind in rc.event_types().items():
        if (events and event not in events) or (product and not rc.applies(event, product)):
            continue
        span = rc.coverage(event)
        for item in rc.occurrences(event, max(span[0], start), min(span[1], end)):
            found.append(
                {
                    "event": event,
                    "category": kind["category"],
                    "at_utc": item.at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "local": item.local.isoformat(timespec="seconds"),
                    "zone": item.zone,
                    "status": item.status,
                    "precision": item.precision,
                    "source": item.source,
                }
            )
    return sorted(found, key=lambda row: (row["at_utc"], row["event"]))


def load(conn, start: date, end: date) -> dict:
    """Store one immutable edition. Loading the same edition again changes nothing."""
    found = rc.problems(start, end)
    if found:
        raise ValueError(f"Reference calendar has {len(found)} problems, first: {found[0]}")
    edition = rc.edition()
    tables = (
        "listing",
        "session",
        "occurrence",
        "contract",
        "event",
        "product_term",
        "product",
        "source",
    )
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(
            "INSERT INTO market.calendar_edition (edition, tzdata_version, library_version, "
            "first_date, last_date) VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (edition, version("tzdata"), version("pandas-market-calendars"), start, end),
        )
        if cur.rowcount:
            _copy(cur, edition, start, end)
        else:
            cur.execute(
                "SELECT first_date, last_date FROM market.calendar_edition WHERE edition=%s",
                (edition,),
            )
            if cur.fetchone() != (start, end):
                raise ValueError("This edition is already stored for a different date range")
        counts = {}
        for table in tables:
            cur.execute(
                f"SELECT count(*) FROM market.calendar_{table} WHERE edition=%s",
                (edition,),
            )
            counts[table] = cur.fetchone()[0]
    return {"edition": edition, "first_date": str(start), "last_date": str(end), "stored": counts}


def _copy(cur, edition, start, end):
    def copy(table, columns, records):
        with cur.copy(f"COPY market.calendar_{table} ({columns}) FROM STDIN") as out:
            for record in records:
                out.write_row((edition, *record))

    def day(text):
        return date.fromisoformat(text) if text else None

    copy(
        "source",
        "edition, source, url, archive_url, retrieved, sha256, note",
        (
            (r["source"], r["url"], r["archive_url"], day(r["retrieved"]), r["sha256"], r["note"])
            for r in rc.rows("sources.csv")
        ),
    )
    copy(
        "product",
        "edition, product, name, exchange, session_group, sessions_from, settlement",
        (
            (
                p,
                r["name"],
                r["exchange"],
                r["session_group"],
                day(r["sessions_from"]),
                r["settlement"],
            )
            for p, r in rc.products().items()
        ),
    )
    copy(
        "product_term",
        "edition, product, valid_from, valid_through, tick_size, multiplier, currency, source",
        (
            (
                r["product"],
                day(r["valid_from"]),
                day(r["valid_through"]),
                r["tick_size"],
                r["multiplier"],
                r["currency"],
                r["source"],
            )
            for r in rc.rows("product_terms.csv")
        ),
    )
    copy(
        "session",
        "edition, product, trade_date, segment, opens_at, closes_at, zone, open_local, "
        "close_local, kind, evidence, source",
        (
            (
                s.product,
                s.trade_date,
                s.index,
                s.open,
                s.close,
                s.zone,
                s.open_local,
                s.close_local,
                s.kind,
                s.evidence,
                s.source,
            )
            for product in rc.products()
            for s in rc.segments(product, start, end)
        ),
    )
    spans = {event: rc.coverage(event) for event in rc.event_types()}
    copy(
        "event",
        "edition, event, category, venue, zone, scope, scheduled, covered_from, "
        "covered_through, description",
        (
            (
                e,
                k["category"],
                k["venue"],
                k["zone"],
                k["scope"].split(),
                k["scheduled"] == "1",
                spans[e][0],
                spans[e][1],
                k["description"],
            )
            for e, k in rc.event_types().items()
        ),
    )

    def occurrences():
        # Every occurrence in each event's covered range, whatever the session range, so a
        # decision near either end still finds its previous and next occurrence.
        for event, span in spans.items():
            seen = set()
            for item in rc.occurrences(event, *span):
                if item.at not in seen:  # two auctions can close at the same instant
                    seen.add(item.at)
                    yield (
                        event,
                        item.at,
                        item.zone,
                        item.local,
                        item.status,
                        item.precision,
                        item.source,
                    )

    copy(
        "occurrence",
        "edition, event, occurs_at, zone, local_at, status, time_precision, source",
        occurrences(),
    )

    def contracts():
        for r in rc.contracts():
            local = datetime.fromisoformat(f"{r['last_trade']}T{r['last_trade_time']}")
            yield (
                r["product"],
                day(r["delivery_month"] + "-01"),
                r["symbol"],
                day(r["first_observed"]),
                day(r["last_observed"]),
                rc.to_utc(local, r["zone"]),
                local,
                r["zone"],
                day(r["first_notice"]),
                r["basis"],
                r["source"],
                r["note"],
            )

    copy(
        "contract",
        "edition, product, delivery_month, symbol, first_observed, last_observed, last_trade_at, "
        "last_trade_local, zone, first_notice, basis, source, note",
        contracts(),
    )

    copy(
        "listing",
        "edition, product, delivery_month, listed, source",
        (
            (r["product"], day(r["delivery_month"] + "-01"), day(r["listed"]), r["source"])
            for r in rc.rows("listings.csv")
        ),
    )
