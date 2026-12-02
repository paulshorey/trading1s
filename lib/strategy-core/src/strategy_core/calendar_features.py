"""Lossless event clocks evaluated at completed UTC decision instants."""

from datetime import timedelta
from functools import cache

import numpy as np

from . import reference_calendar as rc
from .features import Unit

RELEASES = ("fomc_statement", "us_cpi", "us_employment")
VARIANT = "price_rsi_volume_calendar"
BUFFER_SECONDS = 300


def columns(events):
    return {
        **{
            name: Unit.SECONDS
            for name in ("open_since", "open_until", "close_since", "close_until")
        },
        **{
            f"{event}.{field}": unit
            for event in events
            for field, unit in (
                ("since", Unit.SECONDS),
                ("until", Unit.SECONDS),
                ("since_approx", Unit.FLAG),
                ("until_approx", Unit.FLAG),
            )
        },
    }


@cache
def event_table(event):
    """UTC instants, scheduled flag and approximation flag, with local-date coverage."""
    start, end = rc.coverage(event)
    zone = rc.event_types()[event]["zone"]
    bounds = [
        int(rc.midnight_utc(d, zone).timestamp()) * rc.NS for d in (start, end + timedelta(days=1))
    ]
    rows = rc.occurrences(event, start, end)
    table = np.array(
        [
            (int(r.at.timestamp()) * rc.NS, r.status == "scheduled", r.precision == "approx")
            for r in rows
        ],
        dtype=np.int64,
    ).reshape(-1, 3)
    return bounds, table


def evaluate(ends, tables, bounds, events):
    """Evaluate arbitrary chunks, including a single second. Missing flags remain missing."""
    ends = np.asarray(ends, dtype=np.int64)
    result = {}
    session = tables["segments"]
    inside = (ends >= session[0, 0]) & (ends <= session[-1, 1])
    for i, name in enumerate(("open", "close")):
        times = session[:, i]
        result[name + "_since"], result[name + "_until"] = rc._nearest(ends, times, times, inside)
    for event in events:
        low, high = bounds[event]
        inside = (low <= ends) & (ends < high)
        table = tables[event]
        for field, candidates in (("since", table), ("until", table[table[:, 1] != 0])):
            delta = np.full(len(ends), np.nan)
            approx = np.full(len(ends), np.nan)
            if len(candidates):
                stamps = candidates[:, 0]
                if field == "since":
                    idx = stamps.searchsorted(ends, side="right") - 1
                    valid = inside & (idx >= 0)
                    delta[valid] = (ends[valid] - stamps[idx[valid]]) / rc.NS
                else:
                    idx = stamps.searchsorted(ends)
                    valid = inside & (idx < len(stamps))
                    delta[valid] = (stamps[idx[valid]] - ends[valid]) / rc.NS
                approx[valid] = candidates[idx[valid], 2]
            result[f"{event}.{field}"] = delta
            result[f"{event}.{field}_approx"] = approx
    return result


def entry_allowed(clocks):
    """Require a known close. A missing or approximate release clock cannot veto an entry."""
    allowed = clocks["close_until"] > BUFFER_SECONDS
    for event in RELEASES:
        for field in ("since", "until"):
            key = f"{event}.{field}"
            allowed &= ~((clocks[key] <= BUFFER_SECONDS) & (clocks[key + "_approx"] == 0))
    return allowed
