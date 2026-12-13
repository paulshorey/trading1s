"""Chart viewports of the research panel.

A viewport buckets one product's development panel: candles from its minute bars, and each
chosen input sampled at the bucket's last minute, the value a study would read then. Labels
are outcomes measured after the decision. They are returned only when named, and apart from
the inputs. The buckets are a display of the panel and never feed a model.
"""

import threading
from collections import OrderedDict
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import numpy as np
from strategy_core import conditions
from strategy_core.market import SECOND

from . import panel as research
from .periods import DEVELOPMENT
from .signal_chart import numbers

MINUTE = 60
DAY = 86400
# Bucket widths in seconds. The last one groups a whole clearing date.
LEVELS = (60, 300, 900, 3600, 14400, DAY)
BUCKET_LIMIT = 6000
COLUMN_LIMIT = 24
# A range outside these UTC seconds (1970 to 2100) is refused before any arithmetic on it.
FAR = 4_102_444_800

# The sign of each lookback, stacked so timeframes can be compared at one glance. A rung is
# (label, columns, centre): one column reads above or below its centre. Two columns are a
# window's high and low steps, +1 when both rose and -1 when both fell.
LADDERS = (
    (
        "momentum",
        "Momentum",
        (
            ("5m", ("mom_5",), 0.0),
            ("15m", ("mom_15",), 0.0),
            ("1h", ("mom_60",), 0.0),
            ("4h", ("mom_240",), 0.0),
            ("23h", ("mom_1380",), 0.0),
            ("1d", ("mom_d1",), 0.0),
            ("5d", ("mom_d5",), 0.0),
            ("20d", ("mom_d20",), 0.0),
        ),
    ),
    (
        "rsi",
        "RSI against 50",
        (("1m", ("rsi_1",), 50.0), ("15m", ("rsi_15",), 50.0), ("1h", ("rsi_60",), 50.0)),
    ),
    (
        "range",
        "Range half",
        (
            ("1h", ("range_pos_60",), 0.5),
            ("4h", ("range_pos_240",), 0.5),
            ("23h", ("range_pos_1380",), 0.5),
        ),
    ),
    (
        "pivot",
        "Price pivot trend",
        (
            ("15m", ("pivot_trend_15",), 0.0),
            ("1h", ("pivot_trend_60",), 0.0),
            ("4h", ("pivot_trend_240",), 0.0),
        ),
    ),
    (
        "rsi_pivot",
        "RSI pivot trend",
        (
            ("15m", ("rsi_pivot_trend_15",), 0.0),
            ("1h", ("rsi_pivot_trend_60",), 0.0),
            ("4h", ("rsi_pivot_trend_240",), 0.0),
        ),
    ),
    (
        "structure",
        "High and low steps",
        (
            ("1h", ("high_step_60", "low_step_60"), 0.0),
            ("4h", ("high_step_240", "low_step_240"), 0.0),
        ),
    ),
)

FAMILIES = (
    ("Volatility", ("vol_",)),
    ("Momentum", ("mom_",)),
    ("Pivot structure", ("pivot_", "rsi_pivot_")),
    ("Levels", ("prev_high", "prev_low", "from_open")),
    ("Oscillator", ("rsi_",)),
    ("Range structure", ("range_", "high_step", "low_step")),
    ("One-second detail", ("flow_", "activity_", "second_vol")),
    ("Volume", ("rel_volume",)),
    ("Clock and own session", ("clock_", "weekday", "session_")),
    ("Event categories", ("any_",)),
    ("Related products", ("peer_",)),
)


# How the chart draws an input: a sign of -1, 0 or +1 or a 0/1 flag as a strip row, an index
# from 0 to 100 with RSI guides, a share from 0 to 1, a clock as a duration, else a line.
SIGNS = ("pivot_trend_", "rsi_pivot_trend_", "pivot_agree_", "pivot_leg_")
SHARES = ("range_pos_", "weekday", "activity_")
PIVOT_LIMIT = 600  # pivots of one frame in a window beyond this are counted, not sent
MASKS = 8  # evaluated conditions kept per server


def display(name, unit):
    """The chart form of an input, declared here so the page does not guess from a unit."""
    if unit == "flag":
        return "flag"
    if name.startswith(SIGNS):
        return "sign"
    if unit == "index_0_100":
        return "index"
    if unit == "seconds":
        return "clock"
    if name.startswith(SHARES):
        return "share"
    return "line"


def family(name):
    """The input family a panel column belongs to."""
    for title, prefixes in FAMILIES:
        if name.startswith(prefixes):
            return title
    if name.endswith(("_since_s", "_until_s")):
        return "Named events"
    return "Other"


def label_unit(name):
    """The unit an outcome is measured in, from its name."""
    if name.startswith("same_date"):
        return "flag"
    if name.endswith(tuple(f"_hit_{h}" for h in research.HORIZONS)):
        return "bracket_result"
    if name.startswith("lvol"):
        return "log_ratio"
    return "atr"


# Every served minute must end before the UTC day after the development period.
CUTOFF_NS = int(datetime.combine(DEVELOPMENT[1] + timedelta(days=1), time(), UTC).timestamp())
CUTOFF_NS *= SECOND


def products(root):
    """Products with a published development panel. A builder's staging folder
    (.partial-...) is not one."""
    found = {
        p.parent.name.split("-development-")[0]
        for p in Path(root).glob("*-development-*/manifest.json")
    }
    return sorted(p for p in found if p.isalnum())


def reviewable(panel):
    """Refuse a panel that is not wholly inside the development period, whatever its
    folder is called."""
    manifest = panel.manifest
    first, last = (date.fromisoformat(manifest[k]) for k in ("start", "end"))
    dates = panel.base("date")
    ends = panel.base("end_ns")
    lower, upper = (d.year * 10000 + d.month * 100 + d.day for d in DEVELOPMENT)
    if (
        manifest["period"] != "development"
        or first < DEVELOPMENT[0]
        or last > DEVELOPMENT[1]
        # Every stored row, in whatever order the rows are.
        or (len(dates) and not lower <= int(dates.min()) <= int(dates.max()) <= upper)
        or (len(ends) and int(ends.max()) >= CUTOFF_NS)
        or any(date.fromisoformat(r["date"]) > DEVELOPMENT[1] for r in manifest["rolls"])
    ):
        raise ValueError("Only a development panel is open for review")


def _range(start, end):
    if not 0 <= start < end <= FAR:
        raise ValueError("Range end must follow its start, in UTC seconds")


def _iso(day):
    return f"{day // 10000:04d}-{day // 100 % 100:02d}-{day % 100:02d}"


def _first(valid, starts):
    """The index of each bucket's first valid row, or -1."""
    far = len(valid)
    found = np.minimum.reduceat(np.where(valid, np.arange(far), far), starts)
    return np.where(found == far, -1, found)


def _last(valid, starts):
    """The index of each bucket's last valid row, or -1."""
    return np.maximum.reduceat(np.where(valid, np.arange(len(valid)), -1), starts)


def _sign(panel, rung, rows):
    """One ladder rung at the given rows: -1, 0 or +1, and missing where an input is."""
    _, columns, centre = rung
    values = [np.asarray(panel.feature(name)[rows], dtype=np.float64) - centre for name in columns]
    if len(values) == 1:
        return np.sign(values[0])
    high, low = values
    both = np.where((high > 0) & (low > 0), 1.0, np.where((high < 0) & (low < 0), -1.0, 0.0))
    return np.where(np.isnan(high) | np.isnan(low), np.nan, both)


class Loaded:
    """One product's panel with its scheduled segments laid out for a chart axis."""

    def __init__(self, panel, revision):
        reviewable(panel)
        if not len(panel.base("end_ns")):
            raise ValueError(f"The {panel.product} panel has no rows to draw")
        self.panel = panel
        # Changes when the panel is rebuilt or its manifest is rewritten in place.
        self.revision = revision
        self.end_ns = panel.base("end_ns")
        segment = np.asarray(panel.base("segment"))
        dates = np.asarray(panel.base("date"))
        first = np.r_[0, np.flatnonzero(np.diff(segment)) + 1]
        last = np.r_[first[1:] - 1, len(segment) - 1]
        opens = np.asarray(self.end_ns[first]) // SECOND - MINUTE
        closes = np.asarray(self.end_ns[last]) // SECOND
        self.sessions = []
        for day, lo, hi in zip(dates[first].tolist(), opens.tolist(), closes.tolist(), strict=True):
            if self.sessions and self.sessions[-1]["day"] == _iso(day):
                self.sessions[-1]["segments"].append([lo, hi])
            else:
                self.sessions.append(dict(day=_iso(day), segments=[[lo, hi]]))
        self.features = {f["name"]: f for f in panel.manifest["features"]}
        self.labels = {f["name"]: f for f in panel.manifest["labels"]}
        self.pivot_frames = [p["frame_minutes"] for p in panel.manifest.get("pivots", [])]
        self.pivots = {}

    def pivot_records(self, frame):
        if frame not in self.pivots:
            self.pivots[frame] = self.panel.pivots(f"price_{frame}")
        return self.pivots[frame]


class PanelCharts:
    """Serves the latest development panel of each product under one folder."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.loaded = {}
        self.lock = threading.Lock()
        self.masks = OrderedDict()
        self.runs_cache = OrderedDict()

    def catalog(self):
        """Products with a development panel that has rows, and the latest panel of each."""
        result = {}
        for product in products(self.root):
            panel = research.latest(product, "development", self.root)
            reviewable(panel)
            if not len(panel.base("end_ns")):
                continue
            manifest = panel.manifest
            result[product] = dict(
                panel=manifest["panel_id"],
                start=manifest["start"],
                end=manifest["end"],
                rows=manifest["rows"],
            )
        return result

    def _load(self, product):
        if not product.isalnum():
            raise ValueError("Choose a product with a development panel")
        # Resolved under the lock, so a slow request cannot put an older panel back.
        with self.lock:
            for _ in range(5):
                path = research.latest(product, "development", self.root).folder / "manifest.json"
                stamp = path.stat().st_mtime_ns
                panel = research.Panel(path.parent)
                # A builder can rewrite the manifest between the stat and the read. The
                # revision must name the bytes that were read.
                if path.stat().st_mtime_ns == stamp:
                    break
            else:
                raise ValueError(f"The {product} panel is being rebuilt. Try again shortly")
            revision = f"{panel.manifest['panel_id']}.{stamp}"
            held = self.loaded.get(product)
            if held is None or held.revision != revision:
                held = self.loaded[product] = Loaded(panel, revision)
        return held

    def timeline(self, product):
        """Every scheduled segment of the panel on UTC seconds, and what can be drawn."""
        held = self._load(product)
        manifest = held.panel.manifest
        return dict(
            product=product,
            panel=manifest["panel_id"],
            revision=held.revision,
            start=manifest["start"],
            end=manifest["end"],
            calendar_edition=manifest["calendar_edition"],
            tick=float(held.panel.base("tick")[-1]),
            levels=list(LEVELS),
            bucket_limit=BUCKET_LIMIT,
            column_limit=COLUMN_LIMIT,
            sessions=held.sessions,
            features=[
                [
                    f["name"],
                    f["unit"],
                    f["description"],
                    family(f["name"]),
                    display(f["name"], f["unit"]),
                ]
                for f in manifest["features"]
            ],
            pivot_frames=held.pivot_frames,
            labels=[
                [f["name"], f["description"], label_unit(f["name"])] for f in manifest["labels"]
            ],
            rolls=[[r["date"], r["front"]] for r in manifest["rolls"]],
            ladders=[
                dict(
                    id=key,
                    title=title,
                    rungs=[label for label, columns, _ in rungs if self._has(held, columns)],
                )
                for key, title, rungs in LADDERS
            ],
        )

    @staticmethod
    def _has(held, columns):
        return all(name in held.features for name in columns)

    def condition(self, held, where):
        """Where a condition over this panel's inputs holds and where it is defined, on
        every row, with its clauses. Outcomes are not inputs and cannot be named."""
        clauses = conditions.parse(where)
        if not conditions.is_numeric_only(clauses):
            raise ValueError(
                "Feature-to-feature and temporal condition operators "
                "require one-second decision data"
            )
        for name in conditions.names(clauses):
            if name in held.labels:
                raise ValueError(f"{name} is an outcome, known only afterwards, not an input")
            if name not in held.features:
                raise ValueError(f"The {held.panel.product} panel has no input {name}")
        key = (held.revision, tuple(clauses))
        with self.lock:
            if key in self.masks:
                self.masks.move_to_end(key)
                return self.masks[key]
        match, defined = conditions.evaluate(clauses, held.panel.feature)
        found = match, defined, clauses
        with self.lock:
            self.masks[key] = found
            while len(self.masks) > MASKS:
                self.masks.popitem(last=False)
        return found

    def find(self, product, where, after=None, before=None, revision=None):
        """The minute ending each run of the condition that starts first after `after`,
        or last before `before`, in UTC seconds, and how often it holds overall. A run is
        consecutive scheduled minutes, so it continues across a scheduled closure, and its
        `length` counts scheduled minutes. Searching reads inputs only."""
        held = self._load(product)
        result = dict(revision=held.revision, at=None, until=None)
        if revision is not None and revision != held.revision:
            return result
        if (after is None) == (before is None):
            raise ValueError("Give a time to search after or before")
        match, defined, clauses = self.condition(held, where)
        key = (held.revision, tuple(clauses))
        with self.lock:
            cached = self.runs_cache.get(key)
            if cached is not None:
                self.runs_cache.move_to_end(key)
        if cached is None:
            first, last = conditions.runs(match)
            starts = np.asarray(held.end_ns[first]) // SECOND
            cached = (first, last, starts, int(match.sum()), int(defined.sum()))
            with self.lock:
                self.runs_cache[key] = cached
                while len(self.runs_cache) > MASKS:
                    self.runs_cache.popitem(last=False)
        first, last, starts, minutes, defined_count = cached
        if after is not None:
            k = int(np.searchsorted(starts, after, side="right"))
        else:
            k = int(np.searchsorted(starts, before, side="left")) - 1
        if 0 <= k < len(starts):
            result.update(
                at=int(starts[k]),
                until=int(held.end_ns[last[k]]) // SECOND,
                length=int(last[k] - first[k] + 1),
            )
        result.update(
            condition=conditions.text(clauses),
            runs=len(starts),
            minutes=minutes,
            defined=defined_count,
        )
        return result

    def window(self, product, start, end, step, columns=(), labels=(), revision=None, where=None):
        """Buckets whose last minute ends in (start, end], after both are widened to the
        bucket grid. Below a day, a bucket never joins two segments. A day bucket is one
        whole clearing date with every segment it holds, and the range widens to the
        clearing dates it touches: the returned start and end are the bounds of what came
        back. Candles use printed minutes only, so a bucket without a print has no candle.
        The revision names the panel the buckets were read from. A caller that names
        the revision it expects gets no buckets from any other, before its columns are
        looked up: a rebuilt panel may no longer hold them. With a condition, `match` is
        the share of each bucket's minutes where it is defined that it holds, and
        `match_start` the start of each bucket's first minute. A condition refuses
        labels: outcomes where it held are a look, which only the outcome card logs."""
        if step not in LEVELS:
            raise ValueError(f"Choose a resolution from {list(LEVELS)} seconds")
        _range(start, end)
        held = self._load(product)
        panel = held.panel
        result = dict(start=start, end=end, step=step, product=product)
        result.update(panel=panel.manifest["panel_id"], revision=held.revision)
        empty = dict(t=[], columns={}, labels={}, ladders={})
        if revision is not None and revision != held.revision:
            return result | empty
        columns, labels = list(dict.fromkeys(columns)), list(dict.fromkeys(labels))
        if where and labels:
            # Outcomes where a condition held are a look, logged only by the outcome card.
            raise ValueError(
                "Outcomes are not drawn beside a condition: read them from What followed"
            )
        if len(columns) + len(labels) > COLUMN_LIMIT:
            raise ValueError(f"Choose at most {COLUMN_LIMIT} columns")
        for name, known in [(n, held.features) for n in columns] + [
            (n, held.labels) for n in labels
        ]:
            if name not in known:
                raise ValueError(f"The {product} panel has no column {name}")
        if step == DAY:
            # A clearing date has no place on a UTC grid. Every date with a scheduled
            # minute that overlaps the range is touched, even by part of that minute.
            lo = int(np.searchsorted(held.end_ns, start * SECOND, side="right"))
            hi = int(np.searchsorted(held.end_ns, (end + MINUTE) * SECOND, side="left"))
        else:
            start, end = start // step * step, -(-end // step) * step
            lo = int(np.searchsorted(held.end_ns, start * SECOND, side="right"))
            hi = int(np.searchsorted(held.end_ns, end * SECOND, side="right"))
            result.update(start=start, end=end)
        found = self.condition(held, where) if where else None
        if lo >= hi:
            return result | empty
        dates = panel.base("date")
        if step == DAY:  # whole clearing dates at both edges
            lo = int(np.searchsorted(dates, dates[lo], side="left"))
            hi = int(np.searchsorted(dates, dates[hi - 1], side="right"))
            result["start"] = int(held.end_ns[lo]) // SECOND - MINUTE
            result["end"] = int(held.end_ns[hi - 1]) // SECOND
        rows = hi - lo
        if rows * MINUTE / step > BUCKET_LIMIT * 1.2:
            raise ValueError("Zoom in or choose a coarser resolution for this range")
        ends = np.asarray(held.end_ns[lo:hi]) // SECOND
        if step == DAY:
            key = np.asarray(dates[lo:hi]).astype(np.int64)
        else:
            # A bucket never joins two segments, so a closure cannot hide inside a candle.
            segment = np.asarray(panel.base("segment")[lo:hi]).astype(np.int64)
            key = segment * (1 << 40) + -(-ends // step)
        starts = np.r_[0, np.flatnonzero(np.diff(key)) + 1]
        if len(starts) > BUCKET_LIMIT:
            raise ValueError("Zoom in or choose a coarser resolution for this range")
        lasts = np.r_[starts[1:] - 1, rows - 1]
        state = np.asarray(panel.base("state")[lo:hi])
        printed = state == 1

        def price(name):
            return np.where(printed, np.asarray(panel.base(name)[lo:hi]), np.nan)

        def pick(values, at):
            return np.where(at < 0, np.nan, values[np.maximum(at, 0)])

        volume = np.where(printed, np.asarray(panel.base("volume")[lo:hi]), 0.0)
        any_print = np.maximum.reduceat(printed, starts)
        any_unknown = np.minimum.reduceat(state, starts) < 0
        # A bucket with no known minute has no measured volume. Zero would say it was quiet.
        total = np.where(
            np.maximum.reduceat(state, starts) < 0, np.nan, np.add.reduceat(volume, starts)
        )
        at = lo + lasts
        result.update(
            t=ends[lasts].tolist(),
            quality=np.where(any_unknown, 2, np.where(any_print, 0, 1)).tolist(),
            o=numbers(pick(price("open"), _first(printed, starts))),
            h=numbers(np.fmax.reduceat(price("high"), starts)),
            l=numbers(np.fmin.reduceat(price("low"), starts)),
            c=numbers(pick(price("close"), _last(printed, starts))),
            v=numbers(total),
            columns={name: numbers(panel.feature(name)[at], 5) for name in columns},
            labels={name: numbers(panel.label(name)[at], 5) for name in labels},
            ladders={
                key: {
                    rung[0]: numbers(_sign(panel, rung, at))
                    for rung in rungs
                    if self._has(held, rung[1])
                }
                for key, _, rungs in LADDERS
            },
        )
        if found is not None:
            match, defined = found[0][lo:hi], found[1][lo:hi]
            counted = np.add.reduceat(defined.astype(np.int64), starts)
            held_in = np.add.reduceat(match.astype(np.int64), starts)
            share = np.where(counted > 0, held_in / np.maximum(counted, 1), np.nan)
            # Six places keep one matching minute of a whole clearing date above zero, and
            # the start of each bucket's first minute bounds its shading exactly.
            result.update(
                match=numbers(share, 6),
                match_start=(ends[starts] - MINUTE).tolist(),
                condition=conditions.text(found[2]),
            )
        return result

    def pivots(self, product, start, end, frame, limit, revision=None):
        """Confirmed price pivots of one frame known by `end`, whose extreme falls in
        (start, end] and whose confirmation is no later than `end`, as
        [confirmed, extreme, side, price, classification]: side +1 for a high, the price
        the extreme close in its own contract, the classification +1 higher, -1 lower, 0
        equal and 2 first of its segment. Above `limit` only their count is returned."""
        _range(start, end)
        if limit < 1:
            raise ValueError("Ask for at least one pivot")
        held = self._load(product)
        result = dict(frame=frame, revision=held.revision, count=0, pivots=[])
        if revision is not None and revision != held.revision:
            return result
        if frame not in held.pivot_frames:
            raise ValueError(f"The {product} panel has no {frame}-minute pivots")
        records = held.pivot_records(frame)
        chosen = records[
            (records["extreme_ns"] > start * SECOND) & (records["confirmed_ns"] <= end * SECOND)
        ]
        result["count"] = len(chosen)
        if len(chosen) > min(limit, PIVOT_LIMIT):
            result["pivots"] = None
            return result
        result["pivots"] = [
            [c // SECOND, e // SECOND, s, round(p, 8), k]
            for c, e, s, p, k in zip(
                chosen["confirmed_ns"].tolist(),
                chosen["extreme_ns"].tolist(),
                chosen["side"].tolist(),
                chosen["price"].tolist(),
                chosen["classification"].tolist(),
                strict=True,
            )
        ]
        return result

    def events(self, product, start, end, limit):
        """Calendar occurrences that apply to a product with a panel. The overlay reader
        stops at the end of the dates open for review."""
        from .chart_overlays import EVENT_LIMIT, events

        _range(start, end)
        if limit < 1:
            raise ValueError("Ask for at least one event")
        self._load(product)
        return events(product, start, end, min(EVENT_LIMIT, limit))
