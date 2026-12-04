"""Build and read the minute-level research panel (the exploration path).

One pass over a product's parent archive chooses the front contract for each clearing date
from the previous date's volume, aggregates that contract's one-second bars into minutes,
and lays them on the reference calendar's scheduled minutes. Features and labels are then
computed in memory and saved as one array per column, so a study loads only what it reads.

The panel explores. It skips the verified engine's reconciliation and replay, so a result
found here ranks an idea and is not evidence of an executable edge.
"""

import fcntl
import hashlib
import itertools
import json
import os
import re
import shutil
import uuid
from collections import defaultdict
from contextlib import contextmanager, suppress
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from strategy_core import native_indicators, native_pivots, swings
from strategy_core import reference_calendar as rc
from strategy_core import research_panel as kernels
from strategy_core.features import Unit
from strategy_core.market import MONTH_CODES, PX

from . import periods, reference_source
from .bar_archive import jobs, open_job, read_job, scan
from .databento_common import ROOT
from .reference_source import lead_cutoff

PANELS = ROOT / "data/research/panel"
NS = 1_000_000_000
MINUTE = kernels.MINUTE_NS
WARMUP_DATES = 45  # clearing dates read before the period so its first features are warm
HORIZONS = (5, 15, 60, 240)  # scheduled minutes
STOP, TARGET = 1.0, 2.0  # bracket distances in units of volatility over the horizon
VOL_HALFLIFE = 1380  # scheduled minutes, about one session
VOL_FLOOR_TICKS = 0.1  # floor of the one-minute volatility scale
DAY_HALFLIFE = 20  # clearing dates
MOMENTUM = (5, 15, 60, 240, 1380)
# Pivot frames in scheduled minutes. Each frame's candle covers that many minutes and steps
# by one, as the engine's one-hour frame does; its Wilder ATR sets the reversal threshold.
PIVOT_FRAMES = (15, 60, 240)
PIVOT_PERIOD = 14
RSI_PIVOT_FLOOR = 0.25  # RSI points, the engine's floor of the RSI pivot threshold
RSI_PRECISION = native_pivots.RSI_PRECISION  # each RSI is rounded to this before averaging
PEERS = {
    "ES": ("NQ", "ZN"),
    "NQ": ("ES", "ZN"),
    "CL": ("ES", "6E"),
    "GC": ("ZN", "6E"),
    "ZN": ("ES", "GC"),
    "6E": ("GC", "ZN"),
}
PEER_MINUTES = (5, 15, 60)  # each peer's recent moves, in minutes
NAMED_EVENTS = (
    "fomc_statement",
    "us_employment",
    "us_cpi",
    "nyse_open",
    "nyse_close",
    "london_open",
    "london_close",
    "tokyo_open",
    "eia_petroleum",
    "treasury_coupon_auction",
)
CATEGORIES = (
    "macro_release",
    "central_bank",
    "settlement",
    "energy_report",
    "contract_expiry",
    "first_notice",
)


def _deliveries(product):
    """Raw symbol to its delivery rows, earliest last trade first."""
    found = defaultdict(list)
    for row in rc.contracts():
        if row["product"] == product:
            found[row["symbol"]].append(row)
    return {symbol: sorted(rows, key=lambda r: r["last_trade"]) for symbol, rows in found.items()}


def _schedule(product, first, last):
    """Scheduled segments by clearing date as UTC nanosecond bounds."""
    days = defaultdict(list)
    for s in rc.segments(product, first, last):
        days[s.trade_date].append((int(s.open.timestamp()) * NS, int(s.close.timestamp()) * NS))
    return dict(sorted(days.items()))


def _by_clearing_date(store, job, days):
    """Yield each clearing date with the native rows inside its scheduled bounds."""
    order = list(days)
    lo, hi = days[order[0]][0][0], days[order[-1]][-1][1]
    held, index = [], 0
    for batch in scan(store, job, lo, hi):
        stamps = batch["ts_event"].astype(np.int64)
        position = 0
        while index < len(order):
            first, last = days[order[index]][0][0], days[order[index]][-1][1]
            cut = int(np.searchsorted(stamps, last, side="left"))
            if cut >= len(stamps):
                break
            start = max(int(np.searchsorted(stamps, first, side="left")), position)
            held.append(batch[start:cut])
            yield order[index], np.concatenate(held)
            held, position, index = [], cut, index + 1
        if index >= len(order):
            return
        start = max(int(np.searchsorted(stamps, days[order[index]][0][0], side="left")), position)
        held.append(batch[start:])
    while index < len(order):  # the archive ended before these dates closed
        yield order[index], np.concatenate(held) if held else np.empty(0, batch.dtype)
        held, index = [], index + 1


def scan_front(product, first, last):
    """Front choice and its minute bars for each clearing date from `first` to `last`."""
    days = _schedule(product, first, last)
    if not days:
        raise ValueError(f"No scheduled {product} sessions between {first} and {last}")
    matches = [j for j in jobs() if j["product"] == product]
    if len(matches) != 1:
        raise ValueError(f"Expected one parent archive for {product}, found {len(matches)}")
    job = read_job(Path(matches[0]["file"]).parent, verify=True)
    store = open_job(job)
    names = defaultdict(list)
    for symbol, intervals in store.mappings.items():
        for item in intervals:
            names[int(item["symbol"])].append((item["start_date"], item["end_date"], symbol))
    outright = re.compile(re.escape(product) + rf"[{MONTH_CODES}]\d{{1,2}}")
    deliveries = _deliveries(product)
    cutoffs = {}
    conditions = {
        r["date"]: r["condition"]
        for r in json.loads((Path(job["file"]).parent / "condition.json").read_text())
    }
    previous_volume, previous_close = {}, {}
    incumbent = None
    out = []
    for day, rows in _by_clearing_date(store, job, days):
        # Choose before reading the day: the previous clearing date's volume decides.
        eligible = []
        for month, volume in previous_volume.items():
            if volume > 0 and day < cutoffs[month] and (incumbent is None or month >= incumbent):
                eligible.append((-volume, month != incumbent, month))
        if eligible:
            front = min(eligible)[2]
        elif incumbent is not None and day < cutoffs[incumbent]:
            front = incumbent  # no evidence from the previous date: keep the contract
        else:
            front = None
        gap = 0.0
        if front is not None and incumbent is not None and front != incumbent:
            old, new = previous_close.get(incumbent), previous_close.get(front)
            gap = new - old if old is not None and new is not None else np.nan
        incumbent = front if front is not None else incumbent
        volume, close, bars, active = {}, {}, None, np.empty(0, np.int64)
        if len(rows):
            utc = datetime.fromtimestamp(int(rows["ts_event"][0]) // NS, UTC).date()
            ids, inverse = np.unique(rows["instrument_id"], return_inverse=True)
            keep = np.zeros(len(rows), bool)
            for position, iid in enumerate(ids):
                found = {s for a, b, s in names.get(int(iid), ()) if a <= utc < b}
                if len(found) != 1 or not outright.fullmatch(next(iter(found))):
                    continue
                listed = [
                    r for r in deliveries.get(next(iter(found)), ()) if r["last_trade"] >= str(day)
                ]
                if not listed:
                    continue
                month = listed[0]["delivery_month"]
                cutoffs.setdefault(month, lead_cutoff(product, listed[0]))
                member = inverse == position
                keep |= member
                volume[month] = volume.get(month, 0) + int(rows["volume"][member].sum())
                close[month] = float(rows["close"][member][-1]) / NS
                if month == front:
                    part = rows[member]
                    bars = kernels.minute_bars(
                        part["ts_event"].astype(np.int64),
                        part["open"].astype(np.float64) / NS,
                        part["high"].astype(np.float64) / NS,
                        part["low"].astype(np.float64) / NS,
                        part["close"].astype(np.float64) / NS,
                        part["volume"].astype(np.float64),
                    )
            active = np.unique(rows["ts_event"][keep].astype(np.int64) // MINUTE) * MINUTE
        out.append(
            dict(day=day, segments=days[day], front=front, gap=gap, bars=bars, active=active)
        )
        if volume:
            previous_volume, previous_close = volume, close
    source = {f["filename"]: f["hash"] for f in _manifest(job)["files"]}
    return out, conditions, source


def _manifest(job):
    return json.loads((Path(job["file"]).parent / "manifest.json").read_text())


def base_frame(product, scanned, conditions):
    """Lay the front contract's minute bars on every scheduled minute."""
    starts, dates, segments, fronts, _gaps = [], [], [], [], []
    number = 0
    for item in scanned:
        for opened, closed in item["segments"]:
            minutes = np.arange(opened, closed, MINUTE, dtype=np.int64)
            starts.append(minutes)
            dates.append(np.full(len(minutes), int(item["day"].strftime("%Y%m%d")), np.int32))
            segments.append(np.full(len(minutes), number, np.int32))
            month = int(item["front"].replace("-", "")) if item["front"] else 0
            fronts.append(np.full(len(minutes), month, np.int32))
            number += 1
    start = np.concatenate(starts)
    n = len(start)
    frame = {
        "end_ns": start + MINUTE,
        "date": np.concatenate(dates),
        "segment": np.concatenate(segments),
        "delivery": np.concatenate(fronts),
    }
    for name in ("open", "high", "low", "close", "rv"):
        frame[name] = np.full(n, np.nan)
    for name in ("volume", "seconds", "up_volume", "down_volume"):
        frame[name] = np.zeros(n)
    observed = np.zeros(n, bool)
    traded = np.zeros(n, bool)  # any outright of the product printed in this minute
    off_grid = 0
    roll_gap = np.zeros(n)
    cursor = 0
    for item in scanned:
        size = sum((c - o) // MINUTE for o, c in item["segments"])
        if item["gap"] != 0.0:
            roll_gap[cursor] = item["gap"]
        if item["bars"] is not None:
            bars = item["bars"]
            place = np.searchsorted(start, bars["start_ns"])
            good = (place < n) & (start[np.minimum(place, n - 1)] == bars["start_ns"])
            off_grid += int((~good).sum())
            where = place[good]
            observed[where] = True
            for name in ("open", "high", "low", "close", "rv", "volume", "seconds"):
                frame[name][where] = bars[name][good]
            frame["up_volume"][where] = bars["up_volume"][good]
            frame["down_volume"][where] = bars["down_volume"][good]
        if len(item["active"]):
            place = np.searchsorted(start, item["active"])
            good = (place < n) & (start[np.minimum(place, n - 1)] == item["active"])
            traded[place[good]] = True
        cursor += size
    # Unknown: no front, a vendor-degraded UTC day, or a segment with no product print.
    # The last two are data-quality masks applied in hindsight to a whole day or segment.
    # They read whether data exists, never a price, but an early minute of a segment is
    # known only because the segment printed at some point.
    utc_days, which = np.unique(start // (86_400 * NS), return_inverse=True)
    degraded = np.array(
        [
            conditions.get(str(np.datetime64(int(d), "D")), "unknown") != "available"
            for d in utc_days
        ]
    )[which]
    silent = ~np.bincount(frame["segment"], weights=traded, minlength=number).astype(bool)
    unknown = (frame["delivery"] == 0) | degraded | silent[frame["segment"]]
    # A group is one contract over one unbroken stretch of known coverage. Prices carry
    # forward inside a group only, and no feature window or label crosses a group.
    change = np.r_[True, (frame["delivery"][1:] != frame["delivery"][:-1])]
    change |= np.r_[True, unknown[1:] != unknown[:-1]]
    group = np.cumsum(change)
    close = pd.Series(np.where(observed & ~unknown, frame["close"], np.nan))
    carried = close.groupby(group).ffill().to_numpy()
    quiet = ~observed & ~unknown & ~np.isnan(carried)
    for name in ("open", "high", "low", "close"):
        frame[name] = np.where(quiet, carried, np.where(observed & ~unknown, frame[name], np.nan))
    frame["rv"] = np.where(quiet, 0.0, np.where(observed & ~unknown, frame["rv"], np.nan))
    for name in ("volume", "seconds", "up_volume", "down_volume"):
        frame[name] = np.where(unknown | np.isnan(frame["close"]), np.nan, frame[name])
    frame["state"] = np.where(np.isnan(frame["close"]), -1, observed.astype(np.int8)).astype(
        np.int8
    )
    frame["group"] = np.where(frame["state"] < 0, 0, group).astype(np.int64)
    # A continuous series for multi-day changes: remove each roll's price gap.
    known_gap = np.nan_to_num(roll_gap)
    frame["continuous"] = frame["close"] - np.cumsum(known_gap)
    frame["roll_gap_unknown"] = np.isnan(roll_gap)
    frame["era"] = np.cumsum(frame["roll_gap_unknown"])  # the series is continuous inside one
    values, which = np.unique(frame["date"], return_inverse=True)
    ticks = [
        float(rc.product_term(product, date(v // 10000, v // 100 % 100, v % 100))[0]["tick_size"])
        for v in values.tolist()
    ]
    frame["tick"] = np.array(ticks)[which]
    counts = dict(
        off_grid_minutes=off_grid,
        groups=int(group[-1]),
        unknown_roll_gaps=int(frame["roll_gap_unknown"].sum()),
    )
    return frame, counts


def _per_date(frame):
    """Per clearing date on the continuous series: the first known open, the high, the
    low, the final close, and the era, which is constant inside a date."""
    offset = frame["close"] - frame["continuous"]
    table = pd.DataFrame(
        {
            "date": frame["date"],
            "open": frame["open"] - offset,
            "high": frame["high"] - offset,
            "low": frame["low"] - offset,
            "close": frame["continuous"],
            "era": frame["era"],
        }
    )
    grouped = table.groupby("date", sort=True)
    return pd.DataFrame(
        {
            "open": grouped["open"].first(),
            "high": grouped["high"].max(),
            "low": grouped["low"].min(),
            "close": grouped["close"].last(),
            "era": grouped["era"].last(),
        }
    )


def features(product, frame):
    """Decision-time inputs at each minute close, with their units."""
    with np.errstate(invalid="ignore", divide="ignore"):
        return _features(product, frame)


def _features(product, frame):
    out, specs = {}, []

    def add(name, unit, description, values):
        out[name] = np.asarray(values, np.float32)
        specs.append(dict(name=name, unit=str(unit), description=description))

    close, cont, era = frame["close"], frame["continuous"], frame["era"]

    def same_era(back):
        """Rows whose value `back` rows earlier lies on the same continuous series. The
        era only counts upward, so equal ends mean no unmeasured roll gap between."""
        ok = np.zeros(len(era), bool)
        ok[back:] = era[back:] == era[:-back]
        return ok

    change = np.r_[np.nan, np.diff(cont)]  # missing next to any unknown minute
    change[frame["roll_gap_unknown"]] = np.nan
    sigma = kernels.ew_rms(change, VOL_HALFLIFE, VOL_FLOOR_TICKS * frame["tick"])
    frame["sigma"] = sigma
    add(
        "vol_ticks",
        Unit.RATIO,
        "One-minute volatility scale in ticks",
        sigma / frame["tick"],
    )
    fast = kernels.ew_rms(change, 60, VOL_FLOOR_TICKS * frame["tick"])
    add(
        "vol_ratio",
        Unit.LOG_RATIO,
        "log(60-minute volatility / session volatility)",
        np.log(fast / sigma),
    )
    for h in MOMENTUM:
        back = np.full(len(cont), np.nan)
        back[h:] = cont[:-h]
        back[~same_era(h)] = np.nan
        add(
            f"mom_{h}",
            Unit.ATR,
            f"Change over {h} scheduled minutes in volatility units",
            (cont - back) / (sigma * np.sqrt(h)),
        )
    daily = _per_date(frame)
    day_era = daily["era"]
    step = daily["close"].diff().where(day_era == day_era.shift(1)).to_numpy()
    floor = np.full(len(daily), VOL_FLOOR_TICKS * float(frame["tick"][0]))
    daily["sigma"] = kernels.ew_rms(step, DAY_HALFLIFE, floor)
    index = np.searchsorted(daily.index.to_numpy(), frame["date"])
    day_sigma = daily["sigma"].shift(1).to_numpy()[index]
    for k in (1, 5, 20):
        prior = daily["close"].shift(k).where(day_era == day_era.shift(k)).to_numpy()[index]
        add(
            f"mom_d{k}",
            Unit.ATR,
            f"Change since the close {k} clearing dates earlier in daily volatility units",
            (cont - prior) / (day_sigma * np.sqrt(k)),
        )
    for name, column in (("high", "high"), ("low", "low")):
        prior = daily[column].shift(1).where(day_era == day_era.shift(1)).to_numpy()[index]
        add(
            f"prev_{name}",
            Unit.ATR,
            f"Distance above the previous clearing date's {name} in daily volatility units",
            (cont - prior) / day_sigma,
        )
    opened = daily["open"].to_numpy()[index]
    add(
        "from_open",
        Unit.ATR,
        "Change since this clearing date's first known open in daily volatility units",
        (cont - opened) / day_sigma,
    )
    for step_minutes in (1, 15, 60):
        rsi = kernels.phase_rsi(cont, era, step_minutes, 14)
        add(
            f"rsi_{step_minutes}",
            Unit.INDEX,
            f"Same-phase Wilder RSI of {step_minutes}-minute closes",
            rsi,
        )
        earlier = np.full(len(rsi), np.nan)
        earlier[step_minutes:] = rsi[:-step_minutes]
        add(
            f"rsi_{step_minutes}_change",
            Unit.RSI_POINTS,
            f"Change of that RSI over its last {step_minutes}-minute step",
            rsi - earlier,
        )
    offset = close - cont
    extremes = {}
    for window in (60, 240, 1380):
        top, bottom = kernels.rolling_extremes(
            frame["high"] - offset, frame["low"] - offset, window
        )
        whole = same_era(window - 1)
        top, bottom = np.where(whole, top, np.nan), np.where(whole, bottom, np.nan)
        extremes[window] = top, bottom
        width = top - bottom
        add(
            f"range_pos_{window}",
            Unit.RATIO,
            f"Close location in the {window}-minute range: 0 at the low, 1 at the high",
            np.where(width > 0, (cont - bottom) / width, np.nan),
        )
        add(
            f"range_width_{window}",
            Unit.ATR,
            f"The {window}-minute range in volatility units",
            width / (sigma * np.sqrt(window)),
        )
        if window < 1380:
            # Structure: the latest window's extremes against the window before it.
            for side, level in (("high", top), ("low", bottom)):
                earlier = np.full(len(level), np.nan)
                earlier[window:] = level[:-window]
                earlier[~same_era(window)] = np.nan
                add(
                    f"{side}_step_{window}",
                    Unit.ATR,
                    f"The {window}-minute {side} minus the previous window's, in volatility units",
                    (level - earlier) / (sigma * np.sqrt(window)),
                )
    _pivot_features(frame, add, same_era, extremes)
    volume = frame["volume"]
    for window in (5, 15, 60):
        up = kernels.rolling_sum(frame["up_volume"], window)
        down = kernels.rolling_sum(frame["down_volume"], window)
        total = up + down
        add(
            f"flow_{window}",
            Unit.RATIO,
            f"(up-second volume - down-second volume) / both over {window} minutes: a proxy",
            np.where(total > 0, (up - down) / total, np.nan),
        )
    add(
        "activity_5",
        Unit.RATIO,
        "Share of the last 300 seconds that had a trade",
        kernels.rolling_sum(frame["seconds"], 5) / 300.0,
    )
    inside = np.sqrt(kernels.rolling_sum(frame["rv"], 5) / 5.0)
    add(
        "second_vol_5",
        Unit.LOG_RATIO,
        "log(one-second realized volatility over 5 minutes / volatility scale)",
        np.log(np.where(inside > 0, inside, np.nan) / sigma),
    )
    slots = _clock_slots(frame["end_ns"] - MINUTE)
    expected = _expected_volume(frame["date"], slots, volume)
    recent, usual = kernels.rolling_sum(volume, 15), kernels.rolling_sum(expected, 15)
    add(
        "rel_volume_15",
        Unit.LOG_RATIO,
        "log(15-minute volume / the same clock minutes' mean over the previous 20 dates)",
        np.log(np.where((recent > 0) & (usual > 0), recent / usual, np.nan)),
    )
    angle = 2 * np.pi * slots / 1440.0
    add("clock_sin", Unit.RATIO, "Sine of the Chicago time of day", np.sin(angle))
    add("clock_cos", Unit.RATIO, "Cosine of the Chicago time of day", np.cos(angle))
    values, which = np.unique(frame["date"], return_inverse=True)
    weekday = np.array(
        [date(v // 10000, v // 100 % 100, v % 100).weekday() for v in values.tolist()]
    )[which]
    add("weekday", Unit.RATIO, "Clearing date's weekday, Monday 0 to Friday 1", weekday / 4.0)
    ends = frame["end_ns"]
    for name, values in rc.session_distances(product, ends).items():
        add(f"session_{name}_s", Unit.SECONDS, f"Own session: {name.replace('_', ' ')}", values)
    for event in NAMED_EVENTS:
        if event in rc.event_types() and rc.applies(event, product):
            since, until = rc.distances(ends, event)
            add(f"{event}_since_s", Unit.SECONDS, f"Seconds since the previous {event}", since)
            add(
                f"{event}_until_s", Unit.SECONDS, f"Seconds until the next scheduled {event}", until
            )
    for category in CATEGORIES:
        if any(
            k["category"] == category and rc.applies(e, product)
            for e, k in rc.event_types().items()
        ):
            since, until = rc.category_distances(ends, category, product)
            add(f"any_{category}_since_s", Unit.SECONDS, f"Seconds since any {category}", since)
            add(
                f"any_{category}_until_s",
                Unit.SECONDS,
                f"Seconds until any scheduled {category}",
                until,
            )
    for name in out:  # nothing is published where the price itself is unknown
        out[name][frame["state"] < 0] = np.nan
    return out, specs


def _pivot_features(frame, add, same_era, extremes):
    """Close-confirmed pivots of price and of RSI on each frame, with the structure they
    make: an exploration-grade copy of the engine's slow-frame structure at one-minute
    steps (docs/project/research-loop.md#pivot-structure).

    A frame's window counts only when every minute in it is known and it lies inside one
    era. A gap makes every window that holds it invalid, so all of the frame's ATR and RSI
    phases restart together and nothing after the gap remembers a price before it. Unlike
    the engine, a window in which nothing printed is a flat candle at the carried close
    rather than a reset: resetting one phase leaves its threshold missing every `w`
    minutes for `14 * w` minutes, and each missing threshold would end the pivot segment,
    so a quiet stretch in a thin market would erase the frame's structure for hours.
    Price pivots are confirmed only by printed closes, and the fields that compare a close
    with a level are published only on a printed minute.

    Prices, candle extremes and the tick go on the engine's fixed-point grid before any
    difference is taken, and each RSI on its own grid, so a reversal or a retest of
    exactly one threshold or level is decided the same way in any price unit."""
    cont, era, ends, state = frame["continuous"], frame["era"], frame["end_ns"], frame["state"]
    printed = state == 1
    # A new era starts after a roll whose gap could not be measured: the series breaks there.
    value = np.where(np.r_[False, era[1:] != era[:-1]], np.nan, cont)
    known = np.where(state >= 0, 1.0, np.nan)
    records = {}
    for w in PIVOT_FRAMES:
        valid = same_era(w - 1) & np.isfinite(kernels.rolling_sum(known, w))
        if w in extremes:
            top, bottom = extremes[w]
        else:
            offset = frame["close"] - cont
            top, bottom = kernels.rolling_extremes(frame["high"] - offset, frame["low"] - offset, w)
        top, bottom = np.where(valid, top, np.nan), np.where(valid, bottom, np.nan)
        fixed, scale, high, low = price_pivots(
            value, cont, top, bottom, frame["tick"], era, printed, ends, w
        )
        last_high, last_low, trend, leg = kernels.pivot_state(high, low, ends)
        # The engine's RSI pivots read the mean of the frame's RSI over its last window,
        # which holds every phase once, each RSI rounded first. The RSI here samples only
        # valid windows' closes, so a gap restarts every phase it touches. The window's sum
        # of rounded RSIs is that mean on an integer grid.
        rsi = kernels.phase_rsi(np.where(valid, cont, np.nan), era, w, 14)
        total = kernels.rolling_sum(np.rint(rsi * RSI_PRECISION), w)
        upper, lower = kernels.rolling_extremes(total, total, w)
        floor = np.full(len(total), RSI_PIVOT_FLOOR * w * RSI_PRECISION)
        rsi_scale = kernels.phase_atr(upper, lower, total, era, w, PIVOT_PERIOD, floor)
        rsi_high, rsi_low = kernels.close_pivots(
            total, np.ones(len(total), bool), rsi_scale, ends, 1.0
        )
        _, _, rsi_trend, _ = kernels.pivot_state(rsi_high, rsi_low, ends)
        seen = np.where(printed, 1.0, np.nan)  # a level is compared with a printed close only
        above = (fixed - last_high["level"]) * seen
        below = (fixed - last_low["level"]) * seen
        add(
            f"pivot_trend_{w}",
            Unit.RATIO,
            f"{w}-minute price pivots: +1 higher high and low, -1 lower high and low, 0 mixed",
            trend,
        )
        add(
            f"rsi_pivot_trend_{w}",
            Unit.RATIO,
            f"{w}-minute RSI pivots: +1 higher high and low, -1 lower high and low, 0 mixed",
            rsi_trend,
        )
        add(
            f"pivot_agree_{w}",
            Unit.RATIO,
            f"{w}-minute price trend times RSI trend: +1 when they agree, -1 when they oppose",
            trend * rsi_trend + 0.0,  # no negative zero
        )
        add(
            f"pivot_leg_{w}",
            Unit.RATIO,
            f"{w}-minute price leg: +1 rising since a confirmed low, -1 falling since a high",
            leg,
        )
        add(
            f"pivot_high_{w}",
            Unit.ATR,
            f"Printed close minus the latest confirmed {w}-minute pivot high, in that frame's ATR",
            above / scale,
        )
        add(
            f"pivot_low_{w}",
            Unit.ATR,
            f"Printed close minus the latest confirmed {w}-minute pivot low, in that frame's ATR",
            below / scale,
        )
        add(
            f"pivot_breach_{w}",
            Unit.FLAG,
            f"1 when a printed close is beyond the {w}-minute level that supports the trend "
            "(below the low in an uptrend, above the high in a downtrend)",
            np.where(
                (trend == 1) & np.isfinite(below),
                (below < 0).astype(float),
                np.where((trend == -1) & np.isfinite(above), (above > 0).astype(float), np.nan),
            ),
        )
        records[f"price_{w}"] = _drawn(high, low, ends, frame["close"])
    frame["pivot_records"] = records


def price_pivots(value, cont, top, bottom, tick, era, observed, ends, w):
    """One frame's confirmed price pivots on the fixed-point grid (`market.PX` units).

    `value` is the close the detector reads (missing where the series breaks), `cont` the
    close each candle ends at, `top` and `bottom` the frame's window extremes (missing for
    an invalid window), all in one adjusted price unit. Every price and the tick are put on
    the grid first, so each true range is a difference of integers. Returns the detector's
    values, the frozen-from ATR threshold, and the high and low records, all in grid
    units."""

    def grid(x):
        return np.rint(np.asarray(x, np.float64) * PX)

    fixed = grid(value)
    scale = kernels.phase_atr(grid(top), grid(bottom), grid(cont), era, w, PIVOT_PERIOD, grid(tick))
    high, low = kernels.close_pivots(fixed, observed, scale, ends, 1.0)
    return fixed, scale, high, low


PIVOT = np.dtype(
    [
        ("side", "i1"),  # 1 high, -1 low
        ("extreme_ns", "i8"),  # end of the minute that made the extreme
        ("confirmed_ns", "i8"),  # end of the minute whose close confirmed it
        ("price", "f8"),  # the extreme close in that minute's own contract prices
        ("classification", "i1"),  # +1 higher, -1 lower, 0 equal, 2 first of its segment
    ]
)


def _drawn(high, low, ends, close):
    """Confirmed pivots of both sides in time order, for a chart, in contract prices: the
    close of the extreme minute itself."""
    parts = []
    for side, records in ((1, high), (-1, low)):
        known = records[records["extreme_ns"] >= 0]
        rows = np.searchsorted(ends, known["extreme_ns"])
        part = np.empty(len(known), PIVOT)
        part["side"] = side
        part["extreme_ns"] = known["extreme_ns"]
        part["confirmed_ns"] = known["confirmed_ns"]
        part["price"] = close[rows]
        part["classification"] = known["classification"]
        parts.append(part)
    joined = np.concatenate(parts)
    return joined[np.argsort(joined["confirmed_ns"], kind="stable")]


def _clock_slots(start_ns):
    """Chicago minute of the day of each minute's start."""
    local = pd.to_datetime(start_ns, utc=True).tz_convert(rc.zone("America/Chicago"))
    return (local.hour * 60 + local.minute).to_numpy()


def _expected_volume(dates, slots, volume, window=20):
    """Mean volume of the same clock minute over the previous `window` clearing dates."""
    order, row = np.unique(dates, return_inverse=True)
    table = np.full((len(order), 1440), np.nan)
    table[row, slots] = volume
    filled = np.nan_to_num(table)
    counted = (~np.isnan(table)).astype(float)
    total = np.cumsum(filled, axis=0)
    count = np.cumsum(counted, axis=0)
    total = np.vstack([np.zeros((1, 1440)), total])
    count = np.vstack([np.zeros((1, 1440)), count])
    start = np.maximum(np.arange(len(order)) - window, 0)
    sums = total[np.arange(len(order))] - total[start]
    counts = count[np.arange(len(order))] - count[start]
    mean = np.where(counts >= 5, sums / np.maximum(counts, 1), np.nan)
    return mean[row, slots]


def labels(frame):
    """Outcomes after each minute close. Kept apart from the features."""
    out, specs, both = {}, [], {}

    def add(name, description, values):
        out[name] = np.asarray(values, np.float32)
        specs.append(dict(name=name, description=description))

    cont, offset = frame["continuous"], frame["close"] - frame["continuous"]
    high, low = frame["high"] - offset, frame["low"] - offset
    change = np.nan_to_num(np.r_[0.0, np.diff(cont)])
    for h in HORIZONS:
        unit = frame["sigma"] * np.sqrt(h)
        result = kernels.forward_labels(
            cont, high, low, change, unit, frame["group"], h, STOP, TARGET
        )
        names = (
            "fwd",
            "mfe",
            "mae",
            "range",
            "lvol",
            "long_hit",
            "short_hit",
            "long_move",
            "short_move",
        )
        notes = (
            "Close change over the horizon in volatility units",
            "Largest rise above the decision close in volatility units",
            "Largest fall below the decision close in volatility units",
            "High minus low over the horizon in volatility units",
            "log(realized volatility over the horizon / the decision's volatility scale)",
            f"Long bracket ({STOP:g} stop, {TARGET:g} target): +1 target, -1 stop, 0 neither",
            f"Short bracket ({STOP:g} stop, {TARGET:g} target): +1 target, -1 stop, 0 neither",
            "Long bracket result in volatility units",
            "Short bracket result in volatility units",
        )
        for name, note, values in zip(names, notes, result[:9], strict=True):
            add(f"{name}_{h}", f"{note}, {h} scheduled minutes", values)
        both[str(h)] = int(result[9])
        same = np.zeros(len(cont), np.float32)
        same[:-h] = frame["date"][h:] == frame["date"][:-h]
        add(f"same_date_{h}", f"1 when the {h}-minute horizon ends on the same clearing date", same)
    nxt = np.r_[frame["open"][1:], np.nan]
    ok = np.r_[frame["group"][1:] == frame["group"][:-1], False] & (frame["group"] > 0)
    add(
        "next_open",
        "Next minute's first price minus the decision close, in one-minute volatility units",
        np.where(ok, (nxt - frame["close"]) / frame["sigma"], np.nan),
    )
    return out, specs, both


def _code_digest():
    """Every module whose code decides a panel's rows: the front-contract cutoff, the
    kernels and the swing detector the pivots reuse."""
    digest = hashlib.sha256()
    for module in (None, kernels, native_indicators, native_pivots, swings, reference_source):
        path = Path(__file__) if module is None else Path(module.__file__)
        digest.update(path.read_bytes())
    return digest.hexdigest()


@contextmanager
def _publishing(out):
    """Serialize every change to published panels under one folder, across processes."""
    Path(out).mkdir(parents=True, exist_ok=True)
    with open(Path(out) / ".publish.lock", "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _clear_stale(folder):
    """Remove staging folders of this panel left by builds that are no longer running."""
    for stale in folder.parent.glob(f".partial-{folder.name}-*"):
        pid = stale.name.rsplit("-", 2)[-2]
        if pid.isdigit() and not _alive(int(pid)):
            shutil.rmtree(stale, ignore_errors=True)


def _published(folder, panel_id):
    """The manifest of a published panel of this identity, None if the folder is absent.
    A folder of this name holding anything else is an error, never a published panel."""
    if not folder.exists():
        return None
    try:
        manifest = json.loads((folder / "manifest.json").read_text())
    except (OSError, ValueError):
        manifest = {}
    if manifest.get("panel_id") != panel_id:
        raise RuntimeError(
            f"{folder} exists but holds no complete panel of this identity; "
            "remove it and build again"
        )
    return manifest | dict(folder=str(folder))


def _publish(partial, folder, panel_id):
    """Put a fully written panel in place with one rename, and return the published
    manifest. A panel's folder is named by its identity, which fixes its content, so a
    published panel of the same identity is kept and the new copy discarded: a published
    panel is never moved or rewritten, and a reader never finds its folder missing. To
    rebuild one, delete its folder first."""
    with _publishing(folder.parent):
        published = _published(folder, panel_id)
        if published is not None:
            shutil.rmtree(partial, ignore_errors=True)
            return published
        partial.rename(folder)
        return _published(folder, panel_id)


def build(product, period="development", start=None, end=None, out=PANELS, purpose=""):
    """Build and store one product's panel for a research period. Returns its manifest."""
    start, end = periods.research_dates(period, start, end)
    code = _code_digest()  # read before the long scan, so a later edit cannot be recorded
    if period == "confirmation":
        periods.record_confirmation_read(
            purpose, dict(product=product, start=str(start), end=str(end))
        )
    warm = max(rc.FIRST, start - timedelta(days=int(WARMUP_DATES * 1.6)))
    scanned, conditions, source = scan_front(product, warm, end)
    frame, counts = base_frame(product, scanned, conditions)
    inputs, input_specs = features(product, frame)
    outcomes, outcome_specs, both = labels(frame)
    keep = frame["date"] >= int(start.strftime("%Y%m%d"))
    identity = dict(
        product=product,
        period=period,
        start=str(start),
        end=str(end),
        calendar_edition=rc.edition(),
        source=source,
        code=code,
        horizons=HORIZONS,
        stop=STOP,
        target=TARGET,
    )
    panel_id = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    folder = Path(out) / f"{product}-{period}-{panel_id[:12]}"
    published = _published(folder, panel_id)
    if published is not None:  # this identity is published and unchanged
        return published
    # Written beside its final place and renamed whole, so a stopped build leaves the
    # previous panel of this identity intact and never a half-written one. Each build
    # stages under its own name, so two builds of one identity do not write into each other.
    folder.parent.mkdir(parents=True, exist_ok=True)
    _clear_stale(folder)
    partial = folder.with_name(f".partial-{folder.name}-{os.getpid()}-{uuid.uuid4().hex[:8]}")
    pivots = frame.pop("pivot_records")
    for part, columns in (
        ("base", {k: v for k, v in frame.items() if k not in ("roll_gap_unknown",)}),
        ("features", inputs),
        ("labels", outcomes),
    ):
        (partial / part).mkdir(parents=True, exist_ok=True)
        for name, values in columns.items():
            np.save(partial / part / f"{name}.npy", values[keep])
    rolls = [
        dict(
            date=str(item["day"]),
            front=item["front"],
            gap=None if np.isnan(item["gap"]) else item["gap"],
        )
        for previous, item in itertools.pairwise(scanned)
        if item["front"] != previous["front"]
    ]
    (partial / "pivots").mkdir()
    first_end = int(frame["end_ns"][keep][0]) if keep.any() else np.iinfo(np.int64).max
    for name, records in pivots.items():
        # A pivot confirmed during the warm-up dates is not part of the period.
        np.save(partial / "pivots" / f"{name}.npy", records[records["confirmed_ns"] >= first_end])
    state = frame["state"][keep]
    manifest = dict(
        panel_id=panel_id,
        **identity,
        rows=int(keep.sum()),
        clearing_dates=len(np.unique(frame["date"][keep])),
        observed_minutes=int((state == 1).sum()),
        quiet_minutes=int((state == 0).sum()),
        unknown_minutes=int((state < 0).sum()),
        both_barriers_in_one_minute=both,
        rolls=[r for r in rolls if r["date"] >= str(start)],
        features=input_specs,
        labels=outcome_specs,
        pivots=[
            dict(
                name=f"price_{w}", frame_minutes=w, description=f"Confirmed {w}-minute price pivots"
            )
            for w in PIVOT_FRAMES
        ],
        **counts,
    )
    (partial / "manifest.json").write_text(json.dumps(manifest, indent=1))
    # Another build of this identity may have published first, perhaps with peers added.
    return _publish(partial, folder, panel_id)


def add_peers(folders):
    """Add each panel's related products' recent moves, matched on the same UTC minute.

    A panel's peer columns are written as one new generation folder, then a new manifest
    naming those files and the panels they came from replaces the old one in one rename.
    A reader therefore sees the old peers or the new ones, never a mixture, and a failure
    before the rename leaves the panel as it was. A peer whose panel is not given keeps
    its columns and its recorded source, and one whose recorded panel is unchanged is not
    rewritten. A published generation is never removed, since a reader that opened an
    older manifest may still read it; it goes with its panel's folder. What a writer that
    stopped left unpublished is removed by the next one."""
    folders = [Path(folder) for folder in folders]
    if not folders:
        return {}
    if len({folder.parent for folder in folders}) > 1:
        raise ValueError("Add peers to panels under one folder at a time")
    with _publishing(folders[0].parent):
        loaded = {}
        for folder in folders:
            manifest = json.loads((folder / "manifest.json").read_text())
            loaded[manifest["product"]] = (folder, manifest)
        return {
            product: _add_peers(product, folder, manifest, loaded)
            for product, (folder, manifest) in loaded.items()
        }


def _add_peers(product, folder, manifest, loaded):
    _clear_abandoned(folder, manifest)
    # A peer whose recorded panel and generation columns are already in place is left
    # alone, so a rerun or a retry rewrites only what changed and publishes nothing when
    # nothing did. A column outside a generation was overwritten in place by an older
    # writer, which may have stopped half way, so it is rewritten once.
    paths = {f["name"]: f.get("path", "") for f in manifest["features"]}
    recorded = manifest.get("peers", {})
    changed = [
        peer
        for peer in PEERS.get(product, ())
        if peer in loaded
        and (
            recorded.get(peer) != loaded[peer][1]["panel_id"]
            or not all(
                paths.get(f"peer_{peer.lower()}_mom_{h}", "").startswith("peers-")
                for h in PEER_MINUTES
            )
        )
    ]
    if not changed:
        return []
    generation = f"peers-{uuid.uuid4().hex[:12]}"
    staging = folder / f".{generation}"
    staging.mkdir()
    try:
        return _write_peers(folder, manifest, loaded, changed, generation, staging)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _clear_abandoned(folder, manifest):
    """Remove what a peer writer that stopped left behind. Writers hold the publishing
    lock, so a staged generation is abandoned, and so is a staged manifest: a published
    one was consumed by its rename. The generation a staged manifest names was never
    published unless the current manifest reads from it."""
    for abandoned in folder.glob(".peers-*"):
        _remove(abandoned)
    used = {f.get("path", "").split("/")[0] for f in manifest["features"]}
    for staged in folder.glob(".manifest.peers-*.json"):
        generation = staged.name.removeprefix(".manifest.").removesuffix(".json")
        if generation not in used:
            _remove(folder / generation)  # an error keeps the marker for the next writer
        staged.unlink(missing_ok=True)


def _remove(path):
    """Remove a folder; one already gone is removed. Any other error is raised."""
    with suppress(FileNotFoundError):
        shutil.rmtree(path)


def _write_peers(folder, manifest, loaded, changed, generation, staging):
    ends = np.load(folder / "base/end_ns.npy")
    names, sources = [], dict(manifest.get("peers", {}))
    for peer in changed:
        other = loaded[peer][0]
        sources[peer] = loaded[peer][1]["panel_id"]
        theirs = np.load(other / "base/end_ns.npy")
        place = np.minimum(np.searchsorted(theirs, ends), len(theirs) - 1)
        match = theirs[place] == ends
        for h in PEER_MINUTES:
            values = Panel(other).feature(f"mom_{h}")[place]
            name = f"peer_{peer.lower()}_mom_{h}"
            np.save(
                staging / f"{name}.npy",
                np.where(match, values, np.nan).astype(np.float32),
            )
            names.append(name)
    features = [f for f in manifest["features"] if f["name"] not in names]
    for name in names:
        peer, h = name.split("_")[1].upper(), name.rsplit("_", 1)[1]
        features.append(
            dict(
                name=name,
                unit=str(Unit.ATR),
                description=f"{peer} change over {h} minutes in its own volatility units",
                path=f"{generation}/{name}.npy",
            )
        )
    fresh = manifest | dict(features=features, peers=sources)
    staged = folder / f".manifest.{generation}.json"
    staged.write_text(json.dumps(fresh, indent=1))
    staging.rename(folder / generation)
    os.replace(staged, folder / "manifest.json")
    return names


class Panel:
    """A stored panel. Columns load on first use and stay memory-mapped."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.manifest = json.loads((self.folder / "manifest.json").read_text())
        self.product = self.manifest["product"]
        self.feature_names = [f["name"] for f in self.manifest["features"]]
        self.label_names = [f["name"] for f in self.manifest["labels"]]
        # A column's file, fixed by the manifest this reader opened: peers live in their
        # own generation folder.
        self.paths = {
            f["name"]: f.get("path", f"features/{f['name']}.npy") for f in self.manifest["features"]
        }

    def base(self, name):
        return np.load(self.folder / "base" / f"{name}.npy", mmap_mode="r")

    def feature(self, name):
        path = self.paths.get(name, f"features/{name}.npy")
        return np.load(self.folder / path, mmap_mode="r")

    def label(self, name):
        return np.load(self.folder / "labels" / f"{name}.npy", mmap_mode="r")

    def pivots(self, name):
        """Confirmed pivots of one frame (`PIVOT` records), or none for an older panel."""
        path = self.folder / "pivots" / f"{name}.npy"
        return np.load(path) if path.exists() else np.empty(0, PIVOT)


def latest(product, period="development", root=PANELS):
    """The most recently built panel of a product and period."""
    found = sorted(
        Path(root).glob(f"{product}-{period}-*/manifest.json"), key=lambda p: p.stat().st_mtime
    )
    if not found:
        raise ValueError(f"No {period} panel for {product} under {root}; build it first")
    return Panel(found[-1].parent)
