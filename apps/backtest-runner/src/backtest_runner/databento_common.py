"""Timestamp and dated symbol resolution shared by Databento archive readers."""

import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
DAY_NS = 86_400 * 1_000_000_000
ISO = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,9}))?)?)?"
    r"(Z|[+-]\d{2}:?\d{2})?"
)


def to_ns(value: int | str) -> int:
    """A job's `start` or `end` in UTC nanoseconds. Downloaded `metadata.json` files hold
    integer nanoseconds; the batch API reports ISO 8601 strings such as
    `2022-06-06T12:00:00.000000000Z`. Both are accepted, at full nanosecond precision."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    text = str(value).strip()
    if text.lstrip("-").isdigit():
        return int(text)
    m = ISO.fullmatch(text)
    if not m:
        raise ValueError(f"Unrecognized job timestamp {value!r}")
    y, mo, d, h, mi, sec, frac, zone = m.groups()
    moment = datetime(int(y), int(mo), int(d), int(h or 0), int(mi or 0), int(sec or 0), tzinfo=UTC)
    if zone and zone != "Z":
        sign = 1 if zone[0] == "+" else -1
        hours, minutes = int(zone[1:3]), int(zone[-2:])
        moment -= sign * timedelta(hours=hours, minutes=minutes)
    return int(moment.timestamp()) * 1_000_000_000 + int((frac or "").ljust(9, "0") or 0)


def instrument_id(mappings: dict, symbol: str, day: date) -> int | None:
    """Instrument IDs are unique only within a day; resolve the raw symbol for this date."""
    for interval in mappings.get(symbol, []):
        if interval["start_date"] <= day < interval["end_date"]:
            return int(interval["symbol"])
    return None
