"""Read chart viewports from sealed delivery features and their native price partitions.

A viewport spans any number of trade dates. Each date contributes one delivery: the session's
selected front, or a named outright. Display buckets aggregate native one-second bars and sample
every model input at the bucket's final decision second, with the same as-of join as the
decision view. The buckets are a presentation of the archive and never feed a model.
"""

import json
import threading
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass, fields
from functools import cached_property, lru_cache
from pathlib import Path

import numpy as np
from strategy_core import decision_structure
from strategy_core.delivery_features import CLOCKS, FEATURES
from strategy_core.market import PX, SECOND
from strategy_core.native_pivots import asof
from strategy_core.native_windows import FRAMES

from . import structure_archive
from .feature_archive import fingerprint, schema
from .session_pilot import digest

# Bucket widths in seconds. The last one groups a whole trade date.
LEVELS = (1, 5, 10, 30, 60, 300, 900, 3600, 14400, 86400)
BUCKET_LIMIT = 6000
PIVOT_LIMIT = 1500
OPEN_BEFORE = "2023-01-01"  # Only development dates are open for exploratory review.
COLUMNS = [name for name, _ in FEATURES]
SERIES = ("price_high", "price_low", "rsi_high", "rsi_low")
PRICES = ("o", "h", "l", "c", "v")


@lru_cache(maxsize=16384)
def _digest(path, identity):
    return digest(path)


def identity(path):
    item = path.stat()
    return item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns, item.st_ctime_ns


def checked(path, expected):
    """Hash a sealed file once per on-disk identity. A rewritten file is hashed again."""
    if _digest(path, identity(path)) != expected:
        raise ValueError(f"Chart archive checksum mismatch in {path.name}")
    return path


class Memo:
    """A bounded cache of finished builds. Concurrent readers share one build per key, and a
    build still running is never evicted, so it is not started twice under pressure."""

    def __init__(self, size):
        self.size = size
        self.items = OrderedDict()
        self.pending = {}
        self.lock = threading.Lock()

    def get(self, key, build):
        with self.lock:
            future = self.items.get(key)
            if future is not None:
                self.items.move_to_end(key)
            else:
                future = self.pending.get(key)
            owner = future is None
            if owner:
                future = self.pending[key] = Future()
        if owner:
            try:
                value = build()
            except BaseException as error:
                with self.lock:
                    del self.pending[key]
                future.set_exception(error)
                raise
            with self.lock:
                del self.pending[key]
                self.items[key] = future
                while len(self.items) > self.size:
                    self.items.popitem(last=False)
            future.set_result(value)
        return future.result()


@dataclass
class Table:
    """Display buckets for one delivery. `t` is each bucket's final decision second."""

    t: np.ndarray
    seg: np.ndarray
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray  # noqa: E741
    c: np.ndarray
    v: np.ndarray
    quality: np.ndarray  # 0 printed, 1 known and quiet, 2 includes unknown coverage
    features: np.ndarray  # buckets x frames x features
    age: np.ndarray  # seconds since the sampled emission completed
    atr: np.ndarray  # price units
    levels: np.ndarray  # buckets x frames x (price high, price low, RSI high, RSI low)
    clocks: np.ndarray
    structure: np.ndarray | None
    eligible: np.ndarray | None

    def take(self, rows):
        values = {f.name: getattr(self, f.name) for f in fields(self)}
        return Table(**{k: None if v is None else v[rows] for k, v in values.items()})


def join(tables):
    """Concatenate sessions. A session without decision structure contributes missing rows."""
    merged = {}
    for f in fields(Table):
        parts = [getattr(t, f.name) for t in tables]
        shape = next((p.shape[1:] for p in parts if p is not None), None)
        if shape is None:
            merged[f.name] = None
            continue
        for i, table in enumerate(tables):
            if parts[i] is None:
                parts[i] = np.full((len(table.t), *shape), np.nan, dtype=np.float32)
        merged[f.name] = np.concatenate(parts)
    return Table(**merged)


def groups(t, seg, step):
    """First row of each bucket: UTC-aligned within a segment, or one whole trade date."""
    if not len(t):
        return np.empty(0, dtype=np.int64)
    if step >= 86400:
        return np.zeros(1, dtype=np.int64)
    key = (t - 1) // step
    return np.flatnonzero(np.r_[True, (np.diff(key) != 0) | (np.diff(seg) != 0)])


def edge_finite(values, starts, last=False):
    """The first (or last) finite value in each group, NaN for a group without one."""
    n = len(values)
    order = np.arange(n)
    good = np.isfinite(values)
    if last:
        pick = np.maximum.reduceat(np.where(good, order, -1), starts)
        found = pick >= 0
    else:
        pick = np.minimum.reduceat(np.where(good, order, n), starts)
        found = pick < n
    out = np.full(len(starts), np.nan)
    out[found] = values[pick[found]]
    return out


def coarsen(table, step):
    """Merge buckets into wider ones. Inputs keep the value at the wider bucket's last second."""
    starts = groups(table.t, table.seg, step)
    if not len(starts):
        return table
    last = np.r_[starts[1:], len(table.t)] - 1
    merged = table.take(last)
    unknown = np.maximum.reduceat(table.quality == 2, starts)
    # A print under degraded coverage is still an observation; coverage is kept separately.
    printed = np.maximum.reduceat(np.isfinite(table.c), starts)
    merged.o = edge_finite(table.o, starts)
    merged.c = edge_finite(table.c, starts, last=True)
    merged.h = np.fmax.reduceat(table.h, starts)
    merged.l = np.fmin.reduceat(table.l, starts)
    merged.v = np.where(printed, np.add.reduceat(np.nan_to_num(table.v), starts), np.nan)
    merged.quality = np.where(unknown, 2, np.where(printed, 0, 1)).astype(np.int8)
    return merged


class Day:
    """Per-second arrays for one delivery on one trade date."""

    def __init__(self, archive, product, day, symbol):
        bars, clock, features = archive.files(product, day, symbol)
        self.bars = np.load(checked(*bars))
        with np.load(checked(*clock)) as clocks:
            self.clock = clocks["end_ns"]
            self.clocks = clocks["features"]
        with np.load(checked(*features)) as values:
            self.known = values["coverage_known"]
            self.observed = values["observed"]
            self.frames = [
                dict(
                    end_ns=values[frame.name + ".end_ns"],
                    features=values[frame.name + ".features"],
                    atr=values[frame.name + ".atr_price"],
                    **{key: values[f"{frame.name}.{key}"] for key in SERIES},
                )
                for frame in FRAMES
            ]
        self.bar_ends = self.bars["ts_event"].astype(np.int64) + SECOND
        if len(self.clocks) != len(self.clock) or not np.array_equal(
            self.bar_ends, self.clock[self.observed]
        ):
            raise ValueError("Price and feature observations differ")
        self.segment = np.cumsum(np.r_[0, np.diff(self.clock) != SECOND])
        self.structure = self.eligible = None
        entry = archive.structure_for(product, day)
        if entry and (entry[1]["selected"] or {}).get("symbol") == symbol:
            stored = structure_archive.read_day(*entry)
            if not np.array_equal(stored["end_ns"], self.clock):
                raise ValueError("Structure and feature clocks differ")
            self.structure = np.column_stack([stored[k] for k in decision_structure.COLUMNS])
            self.eligible = stored["eligible"]

    def sample(self, step, start=None, end=None):
        """Buckets of `step` seconds over decision seconds in (start, end], UTC seconds."""
        clock = self.clock
        lo = 0 if start is None else int(clock.searchsorted(start * SECOND, side="right"))
        hi = len(clock) if end is None else int(clock.searchsorted(end * SECOND, side="right"))
        starts = groups(clock[lo:hi] // SECOND, self.segment[lo:hi], step) + lo
        n = len(starts)
        last = (np.r_[starts[1:], hi] - 1)[:n]
        at = clock[last]
        prices = {key: np.full(n, np.nan) for key in PRICES}
        unknown = np.zeros(n, dtype=bool)
        if n:
            unknown = np.maximum.reduceat(~self.known[lo:hi], starts - lo)
            first = self.bar_ends.searchsorted(clock[lo])
            stop = self.bar_ends.searchsorted(at[-1], side="right")
            bars = self.bars[first:stop]
        if n and len(bars):
            second = clock.searchsorted(self.bar_ends[first:stop])
            bucket = starts.searchsorted(second, side="right") - 1
            head = np.flatnonzero(np.r_[True, np.diff(bucket) != 0])
            rows = bucket[head]
            prices["o"][rows] = bars["open"][head] / PX
            prices["c"][rows] = bars["close"][np.r_[head[1:], len(bars)] - 1] / PX
            prices["h"][rows] = np.maximum.reduceat(bars["high"], head) / PX
            prices["l"][rows] = np.minimum.reduceat(bars["low"], head) / PX
            prices["v"][rows] = np.add.reduceat(bars["volume"].astype(np.int64), head)
        known = self.known[last]
        features = np.full((n, len(FRAMES), len(COLUMNS)), np.nan, dtype=np.float32)
        age = np.full((n, len(FRAMES)), np.nan, dtype=np.float32)
        atr = np.full((n, len(FRAMES)), np.nan)
        levels = np.full((n, len(FRAMES), len(SERIES)), np.nan)
        for i, frame in enumerate(self.frames):
            # Same join as the decision view, including the previous session's seed.
            rows = frame["end_ns"].searchsorted(at, side="right") - 1
            if (rows < 0).any():
                raise ValueError("Missing as-of seed for the viewport")
            emitted = frame["end_ns"][rows]
            usable = known & (emitted >= 0)
            features[usable, i] = frame["features"][rows[usable]]
            atr[usable, i] = frame["atr"][rows[usable]]
            age[usable, i] = (at[usable] - emitted[usable]) // SECOND
            for j, key in enumerate(SERIES):
                level = asof(frame[key], at)["level"]
                levels[:, i, j] = np.where(known, level / (PX if j < 2 else 1), np.nan)
        return Table(
            t=at // SECOND,
            seg=self.segment[last],
            **prices,
            quality=np.where(unknown, 2, np.where(np.isfinite(prices["c"]), 0, 1)).astype(np.int8),
            features=features,
            age=age,
            atr=atr,
            levels=levels,
            clocks=self.clocks[last].astype(np.float32),
            structure=None if self.structure is None else self.structure[last].astype(np.float32),
            eligible=None if self.eligible is None else self.eligible[last],
        )

    def confirmations(self):
        """Pivots confirmed in this session, without the opening seed and reset records."""
        found = {}
        for frame, values in zip(FRAMES, self.frames, strict=True):
            for key in SERIES:
                records = values[key][1:]
                keep = (records["confirmed_ns"] >= 0) & np.isfinite(records["level"])
                found[frame.name, key] = records[keep]
        return found


def numbers(values, digits=None):
    """A JSON column. NaN becomes null."""
    values = np.asarray(values, dtype=np.float64)
    if digits is not None:
        values = np.round(values, digits)
    return [None if v != v else v for v in values.tolist()]


class ChartArchive:
    def __init__(self, root: Path, warm=False):
        self.root = root
        self.days = Memo(4)
        self.minutes = Memo(600)
        self.pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="chart")
        self.sessions = {}
        self.warm = warm
        self.warmed = set()

    @cached_property
    def datasets(self):
        current = fingerprint(schema())
        candidates = {}
        for path in sorted(self.root.glob("delivery-features-*/*/datasets/*.json")):
            bundle = json.loads(path.read_text())
            if (
                bundle["format"] != "ohlcv-1s.feature-dataset.v1"
                or path.stem != fingerprint(bundle)
                or fingerprint(bundle["contract"]) != bundle["schema"]
            ):
                raise ValueError("Unsupported or modified chart dataset seal")
            if bundle["contract"]["features"] != [list(item) for item in FEATURES] or bundle[
                "contract"
            ]["frames"] != [f.name for f in FRAMES]:
                continue
            product = bundle["product"]
            for day, sha in bundle["days"].items():
                if day >= OPEN_BEFORE:
                    continue
                folder = path.parent.parent / day
                candidates.setdefault((product, day), []).append(
                    (folder, sha, bundle["schema"], path.stem)
                )
        result = {}
        for (product, day), choices in candidates.items():
            # Prefer the current builder's seal. Older compatible days stay readable.
            preferred = [entry for entry in choices if entry[2] == current] or choices
            hashes = {entry[1] for entry in preferred}
            if len(hashes) > 1:
                raise ValueError(
                    f"Conflicting dataset seals for {product} {day}: {', '.join(sorted(hashes))}"
                )
            folder, sha, edition, _ = preferred[0]
            # Every dataset seal that published this exact session, for matching derived data.
            seals = frozenset(entry[3] for entry in choices if entry[1] == sha)
            result.setdefault(product, {})[day] = (folder, sha, edition, seals)
        return result

    @cached_property
    def sources(self):
        paths = [self.root / "gc-history-v4/GC-2021/manifest.json"]
        paths.extend(self.root.glob("dated-sessions-v5/*/manifest.json"))
        return {digest(path): path for path in paths if path.is_file()}

    @cached_property
    def structure_days(self):
        """Sealed decision structure by native source and trade date."""
        current = structure_archive.contract()
        found = {}
        for path in sorted(self.root.glob("gc-structure/*/*.json")):
            if path.stem != path.parent.name:
                continue
            try:
                bundle = structure_archive.open_dataset(path)
            except (ValueError, KeyError, TypeError):
                continue
            for day, entry in bundle["days"].items():
                key = (bundle["source"], day)
                if key not in found or bundle["contract"] == current:
                    found[key] = (path.parent, entry, bundle["contract"]["feature_dataset"])
        return found

    def structure_for(self, product, day, meta=None):
        """The sealed structure day built from the feature session this chart serves, if any."""
        seals = self.datasets[product][day][3]
        if meta is None:
            _, meta, *_ = self.session(product, day)
        found = self.structure_days.get((meta["source_manifest"], day))
        if found is None or found[2] not in seals:
            return None
        return found[0], found[1]

    @lru_cache(maxsize=64)  # noqa: B019 - one archive lives as long as the server
    def _source(self, sha):
        path = self.sources.get(sha)
        if path is None:
            raise ValueError("The native session archive for this feature edition is unavailable")
        return json.loads(checked(path, sha).read_text()), path.parent

    @lru_cache(maxsize=64)  # noqa: B019
    def _partitions(self, sha):
        source, _ = self._source(sha)
        return {(p["trade_date"], p["symbol"]): p for p in source["partitions"]}

    def files(self, product, day, symbol):
        """The sealed files behind one delivery's session, each with its expected digest."""
        session, meta, folder, _, source_dir = self.session(product, day)
        if symbol not in session["contracts"]:
            raise ValueError("Choose a published outright for this session")
        part = self._partitions(meta["source_manifest"]).get((day, symbol))
        if part is None:
            raise ValueError("Missing native price partition for this delivery")
        if meta["deliveries"][symbol] != part["delivery_month"]:
            raise ValueError("Price and indicator delivery identities differ")
        name = symbol + ".npz"
        return (
            (source_dir / part["path"], part["sha256"]),
            (folder / "clock.npz", meta["hashes"]["clock.npz"]),
            (folder / name, meta["hashes"][name]),
        )

    def _key(self, product, day, symbol):
        # A file replaced on disk is read and verified again instead of served from memory.
        paths = [path for path, _ in self.files(product, day, symbol)]
        structure = self.structure_for(product, day)
        if structure:
            paths.append(structure[0] / structure[1]["file"])
        return (product, day, symbol, *(identity(path) for path in paths))

    def catalog(self):
        return {key: sorted(days) for key, days in self.datasets.items() if days}

    def session(self, product, day):
        entry = self.datasets.get(product, {}).get(day)
        if not entry:
            raise ValueError("Choose a published product and trade date")
        folder, sha, schema, _ = entry
        manifest = checked(folder / "manifest.json", sha)
        cached = self.sessions.get((product, day))
        if cached and cached[0] == sha:
            return cached[1]
        meta = json.loads(manifest.read_text())
        if (meta["product"], meta["day"], meta["schema"]) != (product, day, schema):
            raise ValueError("Incompatible delivery feature session")
        source, source_dir = self._source(meta["source_manifest"])
        info = source["sessions"][day]
        if fingerprint(info) != meta["calendar"]:
            raise ValueError("Incompatible feature session clock")
        selection = meta["selection"]
        session = dict(
            day=day,
            segments=[[lo // SECOND, hi // SECOND] for lo, hi in info["intervals"]],
            contracts=sorted(meta["deliveries"]),
            front=(selection["selected"] or {}).get("symbol"),
            reason=selection.get("reason"),
            structure=self.structure_for(product, day, meta) is not None,
        )
        result = session, meta, folder, source, source_dir
        self.sessions[product, day] = sha, result
        return result

    def timeline(self, product):
        """Every published session of a product, in order, on UTC seconds."""
        days = sorted(self.datasets.get(product, {}))
        if not days:
            raise ValueError("Choose a published product")
        sessions = [self.session(product, day) for day in days]
        if self.warm and product not in self.warmed:
            self.warmed.add(product)
            fronts = [(s["day"], s["front"]) for s, *_ in reversed(sessions) if s["front"]]
            threading.Thread(target=self._warm, args=(product, fronts), daemon=True).start()
        return dict(
            product=product,
            tick=min(meta["tick_size_fixed"] for _, meta, *_ in sessions) / PX,
            frames=[dict(name=f.name, step=f.seconds) for f in FRAMES],
            features=[[name, unit.value] for name, unit in FEATURES],
            structure=[[name, unit.value] for name, unit in decision_structure.COLUMNS.items()],
            clocks=[[name, unit.value] for name, unit in CLOCKS],
            levels=list(LEVELS),
            bucket_limit=BUCKET_LIMIT,
            sessions=[s for s, *_ in sessions],
        )

    def _warm(self, product, fronts):
        """Read each front session once in the background, newest first, so a wide range
        opens without waiting on a year of compressed files. A request reports any error."""
        for day, symbol in fronts:
            with suppress(Exception):
                self._minutes(product, day, symbol)

    def selection(self, product, day):
        """Why this session's front was chosen, with each candidate's evidence."""
        session, meta, *_ = self.session(product, day)
        parts = self._partitions(meta["source_manifest"])
        return dict(
            **session,
            deliveries=meta["deliveries"],
            # This session's own native volume: known only afterwards, for orientation.
            volumes={
                symbol: parts[day, symbol].get("volume")
                for symbol in session["contracts"]
                if (day, symbol) in parts
            },
            selection=meta["selection"],
            tick=meta["tick_size_fixed"] / PX,
            source_manifest=meta["source_manifest"],
            feature_schema=meta["schema"],
        )

    def _minutes(self, product, day, symbol):
        def build():
            loaded = Day(self, product, day, symbol)
            return loaded.sample(60), loaded.confirmations()

        return self.minutes.get(self._key(product, day, symbol), build)

    def window(self, product, symbol, start, end, step):
        """Buckets with a decision second in (start, end]. `symbol` may be "front"."""
        if step not in LEVELS:
            raise ValueError(f"Choose a resolution from {list(LEVELS)} seconds")
        if start >= end:
            raise ValueError("Range end must follow its start")
        start, end = start // step * step, -(-end // step) * step
        chosen = []
        scheduled = 0
        for session in self.timeline(product)["sessions"]:
            spans = session["segments"]
            if spans[-1][1] <= start - step or spans[0][0] >= end + step:
                continue
            scheduled += sum(max(0, min(hi, end) - max(lo, start)) for lo, hi in spans)
            name = session["front"] if symbol == "front" else symbol
            if name in session["contracts"]:
                chosen.append((session["day"], name))
        if scheduled / step > BUCKET_LIMIT:
            raise ValueError("Zoom in or choose a coarser resolution for this range")

        def read(item):
            day, name = item
            if step < 60:
                loaded = self.days.get(
                    self._key(product, day, name), lambda: Day(self, product, day, name)
                )
                return loaded.sample(step, start, end), loaded.confirmations()
            table, pivots = self._minutes(product, day, name)
            if step > 60:
                table = coarsen(table, step)
            # The same interval as finer buckets: each bucket's final decision second.
            return table.take((table.t > start) & (table.t <= end)), pivots

        tables, pivots, used = [], [], []
        for (day, name), (table, found) in zip(chosen, self.pool.map(read, chosen), strict=True):
            tables.append(table)
            pivots.append(found)
            used.append(dict(day=day, symbol=name, rows=len(table.t)))
        result = dict(start=start, end=end, step=step, symbol=symbol, sessions=used)
        if not tables:
            return result | dict(t=[], frames={}, pivots={})
        table = join(tables)
        result.update(
            t=table.t.tolist(),
            quality=table.quality.tolist(),
            **{key: numbers(getattr(table, key)) for key in PRICES},
            clocks={name: numbers(table.clocks[:, i]) for i, (name, _) in enumerate(CLOCKS)},
            frames={},
            pivots={},
        )
        for i, frame in enumerate(FRAMES):
            columns = {name: numbers(table.features[:, i, j], 4) for j, name in enumerate(COLUMNS)}
            for series in ("price", "rsi"):
                columns[series + "_trend"] = numbers(
                    decision_structure.trend(
                        table.features[:, i, COLUMNS.index(series + "_high_class")],
                        table.features[:, i, COLUMNS.index(series + "_low_class")],
                    )
                )
            for j, key in enumerate(SERIES):
                columns[key + "_level"] = numbers(table.levels[:, i, j], 6)
            columns["age"] = numbers(table.age[:, i])
            columns["atr"] = numbers(table.atr[:, i], 6)
            result["frames"][frame.name] = columns
            result["pivots"][frame.name] = {
                series: confirmed_events(pivots, frame.name, series, start, end)
                for series in ("price", "rsi")
            }
        if table.structure is not None:
            result["structure"] = {
                name: numbers(table.structure[:, i], 4)
                for i, name in enumerate(decision_structure.COLUMNS)
            }
            result["eligible"] = numbers(table.eligible)
        return result


def confirmed_events(days, frame, series, start, end):
    """Pivots confirmed in (start, end], or only their count when too many to draw."""
    scale = PX if series == "price" else 1
    lo, hi = start * SECOND, end * SECOND
    events = []
    count = 0
    for side, sign in (("high", 1), ("low", -1)):
        for found in days:
            records = found[frame, f"{series}_{side}"]
            at = records["confirmed_ns"]
            inside = records[(at > lo) & (at <= hi)]
            count += len(inside)
            if count <= PIVOT_LIMIT:
                events.extend(
                    [
                        int(row["confirmed_ns"] // SECOND),
                        int(row["extreme_ns"] // SECOND),
                        sign,
                        round(float(row["level"]) / scale, 6),
                        int(row["classification"]),
                        round(float(row["threshold"]) / scale, 6),
                    ]
                    for row in inside
                )
    return dict(count=count, events=sorted(events) if count <= PIVOT_LIMIT else None)
