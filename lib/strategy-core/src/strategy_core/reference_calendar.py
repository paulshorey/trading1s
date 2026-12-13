"""Reference calendar: futures sessions and market events kept in source-local time.

Every time is stored as a local wall-clock time with an IANA zone and resolved to UTC with
the pinned tzdata release. The CSV files in `reference/` are the source of truth:

- `products.csv`, `product_terms.csv`: the products, their session group and tick regimes.
- `session_templates.csv`: regular weekly Globex hours per group and era.
- `session_exceptions.csv`: dated replacements (holidays, early closes, closures).
- `event_types.csv`: every named event with its category, venue, zone and products.
- `event_rules.csv`: recurring events (settlement windows, cash opens, fixes) per era.
- `event_dates/*.csv`: dated occurrences (releases, meetings, expiries, unscheduled events).
- `contracts.csv`: listing, last-trade and notice dates per delivery month.
- `sources.csv`: the documents the rows rest on.

Each event type reaches the model as two numbers: the time since its previous occurrence
and the time until its next scheduled one. Nothing tracks when a schedule became public.
An unscheduled occurrence never supplies a countdown.
"""

import csv
import hashlib
import re
from bisect import bisect_right
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from functools import cache
from importlib.metadata import version
from importlib.resources import files
from itertools import pairwise
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pandas_market_calendars as mcal

DATA = Path(__file__).with_name("reference")
DAY = timedelta(days=1)
NS = 1_000_000_000
GROUPS = ("equity", "fx", "energy", "metals", "rates")
STATUSES = ("scheduled", "unscheduled", "cancelled")
ANCHOR = re.compile(r"^(open|close)(?:([+-])(\d+)m)?$")
GATES = ("weekdays", "mcal", "globex", "clearing")
FIRST, LAST = date(2010, 6, 7), date(2027, 12, 31)  # trade dates the files cover


@dataclass(frozen=True)
class Segment:
    """One continuous scheduled-open interval of a product, assigned to a trade date."""

    product: str
    trade_date: date
    index: int
    open: datetime  # UTC
    close: datetime  # UTC
    open_local: datetime  # naive wall time in `zone`
    close_local: datetime
    zone: str
    kind: str  # regular, or the exception's kind
    evidence: str
    source: str


@dataclass(frozen=True)
class Occurrence:
    event: str
    at: datetime  # UTC
    local: datetime  # naive wall time in `zone`
    zone: str
    status: str  # scheduled or unscheduled
    precision: str  # exact or approx
    source: str


def rows(name: str) -> list[dict]:
    with (DATA / name).open(newline="") as stream:
        return list(csv.DictReader(stream))


@cache
def zone(name: str) -> ZoneInfo:
    # Read the pinned wheel even when the host has its own zoneinfo database.
    with files("tzdata.zoneinfo").joinpath(*name.split("/")).open("rb") as stream:
        return ZoneInfo.from_file(stream, key=name)


def to_utc(local: datetime, name: str) -> datetime:
    """Resolve a naive wall time in a zone, refusing a skipped or repeated local time."""
    tz = zone(name)
    first, second = local.replace(tzinfo=tz, fold=0), local.replace(tzinfo=tz, fold=1)
    if first.utcoffset() != second.utcoffset():
        raise ValueError(f"Ambiguous or nonexistent local time {local} in {name}")
    instant = first.astimezone(UTC)
    if instant.astimezone(tz).replace(tzinfo=None) != local:
        raise ValueError(f"Nonexistent local time {local} in {name}")
    return instant


def midnight_utc(day: date, name: str) -> datetime:
    """The first instant of a local date. Unlike `to_utc` it accepts a skipped midnight."""
    return datetime.combine(day, time(), tzinfo=zone(name)).astimezone(UTC)


def clock(text: str) -> time:
    return time.fromisoformat(text)


@cache
def products() -> dict[str, dict]:
    return {row["product"]: row for row in rows("products.csv")}


@cache
def product_term(product: str, day: date):
    """Effective term row and native DBN fixed-point tick for one clearing date."""
    matches = [
        row
        for row in rows("product_terms.csv")
        if row["product"] == product
        and row["valid_from"] <= day.isoformat() <= row["valid_through"]
    ]
    if len(matches) != 1:
        raise ValueError(f"Expected one tick regime for {product} on {day}")
    term = matches[0]
    return term, int(Decimal(term["tick_size"]) * NS)


def scopes(product: str) -> tuple[str, str]:
    """A product's own rows take precedence over its group's."""
    return product, products()[product]["session_group"]


@cache
def _templates() -> tuple[dict, ...]:
    return tuple(rows("session_templates.csv"))


@cache
def _exceptions() -> dict[tuple[str, date], tuple[dict, ...]]:
    found: dict[tuple[str, date], list[dict]] = {}
    for row in rows("session_exceptions.csv"):
        found.setdefault((row["scope"], date.fromisoformat(row["trade_date"])), []).append(row)
    return {
        key: tuple(sorted(value, key=lambda r: int(r["segment"]))) for key, value in found.items()
    }


def _template_rows(scope: str, day: date) -> list[dict]:
    weekday = str(day.isoweekday())
    return sorted(
        (
            row
            for row in _templates()
            if row["scope"] == scope
            and row["valid_from"] <= day.isoformat() <= row["valid_through"]
            and weekday in row["weekdays"]
        ),
        key=lambda r: int(r["segment"]),
    )


def _day_segments(product: str, day: date) -> list[Segment]:
    listing = products()[product]
    if not listing["sessions_from"] <= day.isoformat() <= (listing["sessions_through"] or "9999"):
        return []
    for scope in scopes(product):
        dated = _exceptions().get((scope, day))
        if dated is not None:
            return [
                Segment(
                    product,
                    day,
                    int(row["segment"]),
                    to_utc(datetime.fromisoformat(row["open_local"]), row["zone"]),
                    to_utc(datetime.fromisoformat(row["close_local"]), row["zone"]),
                    datetime.fromisoformat(row["open_local"]),
                    datetime.fromisoformat(row["close_local"]),
                    row["zone"],
                    row["kind"],
                    row["evidence"],
                    row["source"],
                )
                for row in dated
                if row["kind"] != "closed"
            ]
    for scope in scopes(product):
        regular = _template_rows(scope, day)
        if regular:
            found = []
            for row in regular:
                opened = datetime.combine(
                    day + int(row["open_offset"]) * DAY, clock(row["open_time"])
                )
                closed = datetime.combine(
                    day + int(row["close_offset"]) * DAY, clock(row["close_time"])
                )
                found.append(
                    Segment(
                        product,
                        day,
                        int(row["segment"]),
                        to_utc(opened, row["zone"]),
                        to_utc(closed, row["zone"]),
                        opened,
                        closed,
                        row["zone"],
                        "regular",
                        "document",
                        row["source"],
                    )
                )
            return found
    return []


@cache
def _year_segments(product: str, year: int) -> tuple[Segment, ...]:
    found = []
    day = date(year, 1, 1)
    while day.year == year:
        if day.isoweekday() <= 5:
            found += _day_segments(product, day)
        day += DAY
    return tuple(found)


def segments(product: str, start: date, end: date) -> tuple[Segment, ...]:
    """Scheduled segments of the trade dates `start..end`, in time order."""
    found = [
        segment
        for year in range(start.year, end.year + 1)
        for segment in _year_segments(product, year)
        if start <= segment.trade_date <= end
    ]
    for earlier, later in pairwise(found):
        if later.open < earlier.close:
            raise ValueError(
                f"Overlapping {product} segments on {earlier.trade_date} and {later.trade_date}"
            )
    for segment in found:
        if segment.open >= segment.close or segment.open.second or segment.close.second:
            raise ValueError(f"Invalid {product} segment on {segment.trade_date}")
    return tuple(found)


@cache
def event_types() -> dict[str, dict]:
    return {row["event"]: row for row in rows("event_types.csv")}


def applies(event: str, product: str) -> bool:
    scope = event_types()[event]["scope"].split()
    return "all" in scope or product in scope or products()[product]["session_group"] in scope


@cache
def _rules() -> dict[str, tuple[dict, ...]]:
    found: dict[str, list[dict]] = {}
    for row in rows("event_rules.csv"):
        found.setdefault(row["event"], []).append(row)
    return {event: tuple(value) for event, value in found.items()}


@cache
def _dated() -> dict[str, dict[date, tuple[dict, ...]]]:
    found: dict[str, dict[date, list[dict]]] = {}
    for path in sorted((DATA / "event_dates").glob("*.csv")):
        with path.open(newline="") as stream:
            for row in csv.DictReader(stream):
                day = date.fromisoformat(row["local_date"])
                found.setdefault(row["event"], {}).setdefault(day, []).append(row)
    return {
        event: {day: tuple(items) for day, items in days.items()} for event, days in found.items()
    }


@cache
def _venue_days(
    name: str, year: int
) -> tuple[dict[date, tuple[datetime, datetime]], dict[date, datetime]]:
    """Open days of a library calendar with their wall-clock open and close, and the night
    opens by the local date of the evening they start (a session that opens on an earlier
    date than its venue day, as SHFE's does)."""
    calendar = mcal.get_calendar(name)
    schedule = calendar.schedule(f"{year}-01-01", f"{year + 1}-01-15")
    found, nights = {}, {}
    for day, row in schedule.iterrows():
        opened = row["market_open"].tz_convert(calendar.tz).tz_localize(None).to_pydatetime()
        closed = row["market_close"].tz_convert(calendar.tz).tz_localize(None).to_pydatetime()
        found[day.date()] = (opened, closed)
        if opened.date() < day.date():
            nights[opened.date()] = opened
    return found, nights


@cache
def _scope_segments(
    scope: str, year: int
) -> tuple[tuple[int, ...], tuple[int, ...], tuple[date, ...]]:
    """Open and close instants and trade dates of a group's or product's sessions around
    one year."""
    members = [p for p in products() if scope in scopes(p)]
    if not members:
        raise ValueError(f"No product in session scope {scope}")
    found = segments(members[0], date(year - 1, 12, 20), date(year + 1, 1, 10))
    return (
        tuple(int(s.open.timestamp()) for s in found),
        tuple(int(s.close.timestamp()) for s in found),
        tuple(s.trade_date for s in found),
    )


def _session_trade_date(scope: str, instant: datetime) -> date | None:
    """The trade date of the scope's segment holding the instant, or None when closed."""
    opens, closes, days = _scope_segments(scope, instant.year)
    stamp = int(instant.timestamp())
    index = bisect_right(opens, stamp) - 1
    return days[index] if index >= 0 and stamp <= closes[index] else None


def _rule_occurrence(event: str, rule: dict, day: date) -> Occurrence | None:
    gate, _, name = rule["calendar"].partition(":")
    if gate not in GATES or bool(name) == (gate == "weekdays"):
        raise ValueError(f"{event}: unknown gate {rule['calendar']!r}")
    anchor = ANCHOR.match(rule["local_time"])
    if gate == "mcal" and rule["local_time"] == "night":
        local = _venue_days(name, day.year)[1].get(day)
        if local is None:
            return None  # no night session starts this evening
    elif gate == "mcal":
        session = _venue_days(name, day.year)[0].get(day)
        if session is None:
            return None
        if anchor:
            base = session[0] if anchor[1] == "open" else session[1]
            sign = -1 if anchor[2] == "-" else 1
            local = base + sign * timedelta(minutes=int(anchor[3] or 0))
        else:
            local = datetime.combine(day, clock(rule["local_time"]))
            if local > session[1]:
                return None  # after an early close
    elif anchor or rule["local_time"] == "night":
        raise ValueError(f"{event}: an open, close or night anchor needs a venue calendar")
    else:
        local = datetime.combine(day, clock(rule["local_time"]))
    instant = to_utc(local, rule["zone"])
    if gate in ("globex", "clearing"):
        # `clearing` also needs the segment to clear on this date: no settlement or pit
        # session on a bank holiday whose Globex hours belong to the next trade date.
        trade = _session_trade_date(name, instant)
        if trade is None or (gate == "clearing" and trade != day):
            return None
    return Occurrence(event, instant, local, rule["zone"], "scheduled", "exact", rule["source"])


@cache
def _event_year(event: str, year: int) -> tuple[Occurrence, ...]:
    """Occurrences whose local date falls in `year`. A dated row replaces the rule that day."""
    kind = event_types()[event]
    dated = _dated().get(event, {})
    found = []
    for day, items in dated.items():
        if day.year != year:
            continue
        for row in items:
            if row["status"] == "cancelled":
                continue
            local = datetime.combine(day, clock(row["local_time"]))
            name = row["zone"] or kind["zone"]
            found.append(
                Occurrence(
                    event,
                    to_utc(local, name),
                    local,
                    name,
                    row["status"],
                    row["precision"],
                    row["source"],
                )
            )
    for rule in _rules().get(event, ()):
        day = max(date(year, 1, 1), date.fromisoformat(rule["valid_from"]))
        last = min(date(year, 12, 31), date.fromisoformat(rule["valid_through"]))
        while day <= last:
            if str(day.isoweekday()) in rule["weekdays"] and day not in dated:
                item = _rule_occurrence(event, rule, day)
                if item:
                    found.append(item)
            day += DAY
    return tuple(sorted(found, key=lambda item: item.at))


def coverage(event: str) -> tuple[date, date] | None:
    """The local-date range inside which the event's occurrences are believed complete."""
    kind = event_types()[event]
    spans = [(r["valid_from"], r["valid_through"]) for r in _rules().get(event, ())]
    if kind["covered_from"]:
        spans.append((kind["covered_from"], kind["covered_through"]))
    if not spans:
        return None
    return (
        date.fromisoformat(min(s[0] for s in spans)),
        date.fromisoformat(max(s[1] for s in spans)),
    )


def occurrences(event: str, start: date, end: date) -> tuple[Occurrence, ...]:
    """Occurrences with a local date in `start..end`, in time order."""
    return tuple(
        item
        for year in range(start.year, end.year + 1)
        for item in _event_year(event, year)
        if start <= item.local.date() <= end
    )


def _nearest(ends, earlier, later, inside):
    """Seconds since the last instant in `earlier` and until the next one in `later`."""
    since = np.full(len(ends), np.nan)
    until = np.full(len(ends), np.nan)
    if len(earlier):
        index = np.searchsorted(earlier, ends, side="right") - 1
        known = inside & (index >= 0)
        since[known] = (ends[known] - earlier[index[known]]) / NS
    if len(later):
        index = np.searchsorted(later, ends, side="left")
        known = inside & (index < len(later))
        until[known] = (later[index[known]] - ends[known]) / NS
    return since, until


@cache
def _instants(event: str) -> tuple[np.ndarray, np.ndarray, int, int]:
    """Every occurrence and the scheduled ones in the covered range, in UTC nanoseconds,
    and the covered range as [lo, hi) in nanoseconds, from local midnights in the event's
    zone."""
    span = coverage(event)
    items = occurrences(event, *span)
    every = np.array([int(i.at.timestamp()) * NS for i in items], dtype=np.int64)
    planned = np.array(
        [int(i.at.timestamp()) * NS for i in items if i.status == "scheduled"], dtype=np.int64
    )
    name = event_types()[event]["zone"]
    lo = int(midnight_utc(span[0], name).timestamp()) * NS
    hi = int(midnight_utc(span[1] + DAY, name).timestamp()) * NS
    return every, planned, lo, hi


def distances(ends_ns: np.ndarray, event: str) -> tuple[np.ndarray, np.ndarray]:
    """One event type as two model inputs: seconds since its previous occurrence and
    seconds until its next scheduled one.

    Only the nearest occurrence on each side is ever exposed. Both are missing outside the
    event's covered range. The countdown skips unscheduled occurrences, which nobody could
    have counted down to; the elapsed time includes them.
    """
    ends = np.asarray(ends_ns, dtype=np.int64)
    if coverage(event) is None or not len(ends):
        return np.full(len(ends), np.nan), np.full(len(ends), np.nan)
    every, planned, lo, hi = _instants(event)
    return _nearest(ends, every, planned, (ends >= lo) & (ends < hi))


def category_distances(
    ends_ns: np.ndarray, category: str, product: str
) -> tuple[np.ndarray, np.ndarray]:
    """The nearest occurrence on each side among a category's events for one product,
    for example any central-bank decision or any macro release."""
    ends = np.asarray(ends_ns, dtype=np.int64)
    since = np.full(len(ends), np.nan)
    until = np.full(len(ends), np.nan)
    for event, kind in event_types().items():
        if kind["category"] == category and applies(event, product):
            one_since, one_until = distances(ends, event)
            since, until = np.fmin(since, one_since), np.fmin(until, one_until)
    return since, until


def session_distances(product: str, ends_ns: np.ndarray) -> dict[str, np.ndarray]:
    """The product's own session as two event types, open and close: seconds since the
    previous one and until the next one, whether the market is open or closed."""
    ends = np.asarray(ends_ns, dtype=np.int64)
    missing = np.full(len(ends), np.nan)
    names = ("open_since", "open_until", "close_since", "close_until")
    if not len(ends):
        return dict.fromkeys(names, missing)
    first = pd.Timestamp(int(ends.min()), tz="UTC").date() - 10 * DAY
    last = pd.Timestamp(int(ends.max()), tz="UTC").date() + 10 * DAY
    found = segments(product, first, last)
    if not found:
        return dict.fromkeys(names, missing)
    opens = np.array([int(s.open.timestamp()) * NS for s in found], dtype=np.int64)
    closes = np.array([int(s.close.timestamp()) * NS for s in found], dtype=np.int64)
    inside = (ends >= opens[0]) & (ends <= closes[-1])
    open_since, open_until = _nearest(ends, opens, opens, inside)
    close_since, close_until = _nearest(ends, closes, closes, inside)
    return dict(zip(names, (open_since, open_until, close_since, close_until), strict=True))


@cache
def contracts() -> tuple[dict, ...]:
    return tuple(rows("contracts.csv"))


def edition() -> str:
    """Digest of every reference file and the packages that resolve them."""
    digest = hashlib.sha256()
    for path in sorted(p for p in DATA.rglob("*.csv")):
        digest.update(path.relative_to(DATA).as_posix().encode())
        digest.update(path.read_bytes())
    digest.update(Path(__file__).read_bytes())
    for package in ("tzdata", "pandas-market-calendars", "exchange-calendars"):
        digest.update(f"{package}={version(package)}".encode())
    return digest.hexdigest()


def clear_caches() -> None:
    """Drop cached calendar tables after reference CSV files change on disk."""
    for fn in (
        products,
        product_term,
        _templates,
        _exceptions,
        _year_segments,
        event_types,
        _rules,
        _dated,
        _venue_days,
        _scope_segments,
        _event_year,
        _instants,
        contracts,
    ):
        fn.cache_clear()


def problems(start: date = FIRST, end: date = LAST) -> list[str]:
    """Check every file against the others and resolve every row. An empty list passes."""
    if start > end:
        raise ValueError(f"The range {start}..{end} is reversed")
    found: list[str] = []
    known = {row["source"] for row in rows("sources.csv")}

    def source(value: str, where: str) -> None:
        if not value or not (value.startswith("http") or value in known):
            found.append(f"{where}: unknown source {value!r}")

    for product, row in products().items():
        if row["session_group"] not in GROUPS:
            found.append(f"products: {product} has no session group")
        source(row["source"], f"products {product}")
    for row in rows("product_terms.csv"):
        if row["product"] not in products() or row["valid_through"] < row["valid_from"]:
            found.append(f"product_terms: invalid row for {row['product']}")
        source(row["source"], f"product_terms {row['product']}")
    valid_scopes = set(products()) | set(GROUPS)
    for row in _templates():
        if row["scope"] not in valid_scopes or not set(row["weekdays"]) <= set("12345"):
            found.append(f"session_templates: invalid scope or weekdays in {row}")
        source(row["source"], f"session_templates {row['scope']}")
    for (scope, day), items in _exceptions().items():
        if scope not in valid_scopes or day.isoweekday() > 5:
            found.append(f"session_exceptions: invalid scope or weekend trade date {scope} {day}")
        if any(r["kind"] == "closed" for r in items) and len(items) != 1:
            found.append(f"session_exceptions: closed {scope} {day} has other segments")
        for row in items:
            source(row["source"], f"session_exceptions {scope} {day}")
    for product in products():
        try:
            segments(product, start, end)
        except (OSError, ValueError) as error:
            found.append(f"sessions {product}: {error}")
    for event, kind in event_types().items():
        if kind["scheduled"] not in ("0", "1"):
            found.append(f"event_types: {event} needs scheduled 0 or 1")
        for name in kind["scope"].split():
            if name != "all" and name not in valid_scopes:
                found.append(f"event_types: {event} has unknown scope {name}")
        if coverage(event) is None:
            found.append(f"event_types: {event} has no rule and no covered range")
        try:
            zone(kind["zone"])
        except (OSError, ValueError):
            found.append(f"event_types: {event} has unknown zone {kind['zone']}")
    for event, rules in _rules().items():
        if event not in event_types():
            found.append(f"event_rules: unknown event {event}")
            continue
        ordered = sorted(rules, key=lambda r: r["valid_from"])
        for earlier, later in pairwise(ordered):
            if (
                later["valid_from"] <= earlier["valid_through"]
                and set(earlier["weekdays"]) & set(later["weekdays"])
                and earlier["local_time"] == later["local_time"]
            ):
                found.append(f"event_rules: overlapping {event} rules from {later['valid_from']}")
        for rule in rules:
            source(rule["source"], f"event_rules {event}")
            gate, _, name = rule["calendar"].partition(":")
            if gate not in GATES or bool(name) == (gate == "weekdays"):
                found.append(f"event_rules: {event} has unknown gate {rule['calendar']!r}")
            text = rule["local_time"]
            if not (ANCHOR.match(text) or text == "night" or re.fullmatch(r"\d\d:\d\d", text)):
                found.append(f"event_rules: {event} has invalid local time {text!r}")
    for event, days in _dated().items():
        if event not in event_types():
            found.append(f"event_dates: unknown event {event}")
            continue
        for day, items in days.items():
            for row in items:
                if row["status"] not in STATUSES or row["precision"] not in ("exact", "approx"):
                    found.append(f"event_dates: invalid status or precision {event} {day}")
                source(row["source"], f"event_dates {event} {day}")
    for event in event_types():
        if event in _rules() or event in _dated():
            try:
                span = coverage(event)
                if span:
                    occurrences(event, max(span[0], start), min(span[1], end))
            except (OSError, ValueError, KeyError, RuntimeError) as error:
                found.append(f"occurrences {event}: {error}")
    seen = set()
    for row in contracts():
        key = (row["product"], row["delivery_month"])
        if row["product"] not in products() or key in seen:
            found.append(f"contracts: unknown product or duplicate {key}")
        seen.add(key)
        if row["last_observed"] and row["last_observed"] > row["last_trade"]:
            found.append(f"contracts: {key} traded after its last-trade date")
        source(row["source"], f"contracts {key}")
    contract_by_month = {(r["product"], r["delivery_month"]): r for r in contracts()}
    listings = set()
    for row in rows("listings.csv"):
        key = (row["product"], row["delivery_month"])
        if key in listings or key not in contract_by_month:
            found.append(f"listings: duplicate or unknown delivery {key}")
        listings.add(key)
        source(row["source"], f"listings {key}")
        try:
            listed = date.fromisoformat(row["listed"])
            if listed.isoformat() != row["listed"] or (
                key in contract_by_month and row["listed"] > contract_by_month[key]["last_trade"]
            ):
                raise ValueError
        except ValueError:
            found.append(f"listings: invalid listed date for {key}")
    return found
