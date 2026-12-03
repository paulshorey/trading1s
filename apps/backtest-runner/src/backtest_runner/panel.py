"""Build and read the minute-level research panel (the exploration path).

One pass over a product's parent archive chooses the front contract for each clearing date
from the previous date's volume, aggregates that contract's one-second bars into minutes,
and lays them on the reference calendar's scheduled minutes. Features and labels are then
computed in memory and saved as one array per column, so a study loads only what it reads.

The panel explores. It skips the verified engine's reconciliation and replay, so a result
found here ranks an idea and is not evidence of an executable edge.
"""

import hashlib
import itertools
import json
import re
import shutil
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from strategy_core import reference_calendar as rc
from strategy_core import research_panel as kernels
from strategy_core.features import Unit
from strategy_core.market import MONTH_CODES

from . import periods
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
PEERS = {
    "ES": ("NQ", "ZN"),
    "NQ": ("ES", "ZN"),
    "CL": ("ES", "6E"),
    "GC": ("ZN", "6E"),
    "ZN": ("ES", "GC"),
    "6E": ("GC", "ZN"),
}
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
    for window in (60, 240, 1380):
        top, bottom = kernels.rolling_extremes(
            frame["high"] - offset, frame["low"] - offset, window
        )
        whole = same_era(window - 1)
        top, bottom = np.where(whole, top, np.nan), np.where(whole, bottom, np.nan)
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
    digest = hashlib.sha256()
    for path in (Path(__file__), Path(kernels.__file__)):
        digest.update(path.read_bytes())
    return digest.hexdigest()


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
    # Written beside its final place and renamed whole, so a stopped build leaves the
    # previous panel of this identity intact and never a half-written one.
    partial = folder.with_name(f".partial-{folder.name}")
    shutil.rmtree(partial, ignore_errors=True)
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
        **counts,
    )
    (partial / "manifest.json").write_text(json.dumps(manifest, indent=1))
    shutil.rmtree(folder, ignore_errors=True)
    partial.rename(folder)
    return manifest | dict(folder=str(folder))


def add_peers(folders):
    """Add each panel's related products' recent moves, matched on the same UTC minute.
    The manifest records which panel each peer came from."""
    loaded = {}
    for folder in map(Path, folders):
        manifest = json.loads((folder / "manifest.json").read_text())
        loaded[manifest["product"]] = (folder, manifest)
    added = {}
    for product, (folder, manifest) in loaded.items():
        ends = np.load(folder / "base/end_ns.npy")
        names, sources = [], {}
        for peer in PEERS.get(product, ()):
            if peer not in loaded:
                continue
            other = loaded[peer][0]
            sources[peer] = loaded[peer][1]["panel_id"]
            theirs = np.load(other / "base/end_ns.npy")
            place = np.minimum(np.searchsorted(theirs, ends), len(theirs) - 1)
            match = theirs[place] == ends
            for h in (5, 15, 60):
                values = np.load(other / f"features/mom_{h}.npy")[place]
                name = f"peer_{peer.lower()}_mom_{h}"
                np.save(
                    folder / f"features/{name}.npy",
                    np.where(match, values, np.nan).astype(np.float32),
                )
                names.append(name)
        known = {f["name"] for f in manifest["features"]}
        for name in names:
            if name not in known:
                peer, h = name.split("_")[1].upper(), name.rsplit("_", 1)[1]
                manifest["features"].append(
                    dict(
                        name=name,
                        unit=str(Unit.ATR),
                        description=f"{peer} change over {h} minutes in its own volatility units",
                    )
                )
        manifest["peers"] = sources
        fresh = folder / "manifest.json.partial"
        fresh.write_text(json.dumps(manifest, indent=1))
        fresh.replace(folder / "manifest.json")
        added[product] = names
    return added


class Panel:
    """A stored panel. Columns load on first use and stay memory-mapped."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.manifest = json.loads((self.folder / "manifest.json").read_text())
        self.product = self.manifest["product"]
        self.feature_names = [f["name"] for f in self.manifest["features"]]
        self.label_names = [f["name"] for f in self.manifest["labels"]]

    def base(self, name):
        return np.load(self.folder / "base" / f"{name}.npy", mmap_mode="r")

    def feature(self, name):
        return np.load(self.folder / "features" / f"{name}.npy", mmap_mode="r")

    def label(self, name):
        return np.load(self.folder / "labels" / f"{name}.npy", mmap_mode="r")


def latest(product, period="development", root=PANELS):
    """The most recently built panel of a product and period."""
    found = sorted(
        Path(root).glob(f"{product}-{period}-*/manifest.json"), key=lambda p: p.stat().st_mtime
    )
    if not found:
        raise ValueError(f"No {period} panel for {product} under {root}; build it first")
    return Panel(found[-1].parent)
