"""Read one historical viewport from sealed delivery features and its native price partition."""

import json
from functools import cached_property
from pathlib import Path

import numpy as np
from strategy_core.delivery_features import FEATURES
from strategy_core.market import SECOND
from strategy_core.native_windows import FRAMES

from .feature_archive import fingerprint, schema
from .session_pilot import digest

# Split holiday sessions need more minute emissions than a regular 23-hour session.
POINT_LIMIT = 1600
OVERVIEW_POINT_LIMIT = 3200
COLUMNS = [name for name, _ in FEATURES]


def checked(path, expected):
    if digest(path) != expected:
        raise ValueError(f"Chart archive checksum mismatch in {path.name}")
    return path


def trend_classes(matrix, series):
    hi = matrix[:, COLUMNS.index(series + "_high_class")]
    lo = matrix[:, COLUMNS.index(series + "_low_class")]
    return np.where(np.isfinite(hi + lo), np.where(hi == lo, hi, 0), np.nan)


def number(value):
    return float(value) if np.isfinite(value) else None


def pivot_events(values, prefix, start, stop, normalize):
    events = []
    for side in ("high", "low"):
        # First record is the opening carry, including when confirmed in a previous session.
        records = values[prefix + "_" + side][1:]
        at = records["confirmed_ns"]
        for row in records[(at >= start) & (at < stop)]:
            events.append(
                [
                    int(row["confirmed_ns"] // SECOND),
                    int(row["extreme_ns"] // SECOND),
                    side,
                    number(normalize(row["level"])),
                ]
            )
    return sorted(events)


def price_samples(bars, clock, known, observed, idx, tick):
    times = bars["ts_event"].astype(np.int64) + SECOND
    if not np.array_equal(times, clock[observed]):
        raise ValueError("Price and feature observations differ")
    good = known[observed]
    anchor = int(bars["close"][np.argmax(good)]) if good.any() else None

    def normalize(close):
        return (close - anchor) / tick if anchor is not None else np.nan

    samples = np.full(len(idx), np.nan)
    age = np.full(len(idx), -1, dtype=int)
    if anchor is not None:
        # Invalidate carried prices at unknown coverage and at a segment boundary.
        ordinal = np.arange(len(clock))
        restart = ~known | np.r_[False, np.diff(clock) != SECOND]
        last_reset = np.maximum.accumulate(np.where(restart, ordinal, -1))
        last = np.maximum.accumulate(np.where(observed & known, ordinal, -1))[idx]
        usable = (last >= 0) & (last >= last_reset[idx]) & known[idx]
        pos = times.searchsorted(clock[last[usable]])
        samples[usable] = normalize(bars["close"][pos])
        age[usable] = (clock[idx[usable]] - times[pos]) // SECOND
    return samples, age, normalize


class ChartArchive:
    def __init__(self, root: Path):
        self.root = root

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
                if day >= "2023-01-01":
                    continue  # Only development dates are open for exploratory review.
                folder = path.parent.parent / day
                candidates.setdefault((product, day), []).append((folder, sha, bundle["schema"]))
        result = {}
        for (product, day), choices in candidates.items():
            # Prefer the current builder's seal. Older compatible days stay readable.
            preferred = [entry for entry in choices if entry[2] == current] or choices
            hashes = {sha for _, sha, _ in preferred}
            if len(hashes) > 1:
                raise ValueError(
                    f"Conflicting dataset seals for {product} {day}: {', '.join(sorted(hashes))}"
                )
            result.setdefault(product, {})[day] = preferred[0]
        return result

    @cached_property
    def sources(self):
        paths = [self.root / "gc-history-v4/GC-2021/manifest.json"]
        paths.extend(self.root.glob("dated-sessions-v5/*/manifest.json"))
        return {digest(path): path for path in paths if path.is_file()}

    def catalog(self):
        return {key: sorted(days) for key, days in self.datasets.items() if days}

    def session(self, product, day):
        entry = self.datasets.get(product, {}).get(day)
        if not entry:
            raise ValueError("Choose a published product and trade date")
        folder, sha, schema = entry
        meta = json.loads(checked(folder / "manifest.json", sha).read_text())
        if (meta["product"], meta["day"], meta["schema"]) != (product, day, schema):
            raise ValueError("Incompatible delivery feature session")
        path = self.sources.get(meta["source_manifest"])
        if path is None:
            raise ValueError("The native session archive for this feature edition is unavailable")
        source = json.loads(checked(path, meta["source_manifest"]).read_text())
        info = source["sessions"][day]
        if fingerprint(info) != meta["calendar"]:
            raise ValueError("Incompatible feature session clock")
        intervals = info["intervals"]
        session = dict(
            start=intervals[0][0] // SECOND + 1,
            end=intervals[-1][1] // SECOND + 1,
            contracts=sorted(meta["deliveries"]),
            front=(meta["selection"]["selected"] or {}).get("symbol"),
        )
        return session, meta, folder, source, path.parent

    def viewport(self, product, day, symbol, start, end):
        session, meta, folder, source, source_dir = self.session(product, day)
        if symbol not in session["contracts"]:
            raise ValueError("Choose a published outright for this session")
        if not session["start"] <= start < end <= session["end"]:
            raise ValueError("Range must be inside the selected session, end exclusive")
        part = next(
            (p for p in source["partitions"] if p["trade_date"] == day and p["symbol"] == symbol),
            None,
        )
        if part is None:
            raise ValueError("Missing native price partition for this delivery")
        if meta["deliveries"][symbol] != part["delivery_month"]:
            raise ValueError("Price and indicator delivery identities differ")
        bars = np.load(checked(source_dir / part["path"], part["sha256"]), mmap_mode="r")
        with np.load(checked(folder / "clock.npz", meta["hashes"]["clock.npz"])) as clocks:
            clock = clocks["end_ns"]
        name = symbol + ".npz"
        panes = []
        with np.load(checked(folder / name, meta["hashes"][name])) as values:
            known = values["coverage_known"]
            observed = values["observed"]
            bounds = [start * SECOND, end * SECOND]
            for i, cadence in enumerate(FRAMES):
                native = values[cadence.name + ".end_ns"]
                lo, hi = native[1:].searchsorted(bounds)
                limit = OVERVIEW_POINT_LIMIT if i == len(FRAMES) - 1 else POINT_LIMIT
                if hi - lo <= limit:
                    at = native[1 + lo : 1 + hi]
                    break
            else:
                raise ValueError("Narrow the date range to fit the native chart resolution")
            idx = clock.searchsorted(at)
            if (idx == len(clock)).any() or not np.array_equal(clock[idx], at):
                raise ValueError("Invalid chart emission clock")
            seconds = (at // SECOND).tolist()
            for frame in FRAMES[i:]:
                prefix = frame.name + "."
                times = native if frame == cadence else values[prefix + "end_ns"]
                # Same join as the decision view, including the previous session's seed.
                rows = times.searchsorted(at, side="right") - 1
                if (rows < 0).any():
                    raise ValueError("Missing as-of seed for the viewport")
                matrix = values[prefix + "features"][rows]
                matrix[~known[idx]] = np.nan
                if frame == cadence:
                    prices, ages, normalize = price_samples(
                        bars, clock, known, observed, idx, meta["tick_size_fixed"]
                    )
                    trend = trend_classes(matrix, "price")
                    panes.append(
                        dict(
                            kind="price",
                            frame=frame.name,
                            step=cadence.seconds,
                            points=[
                                [t, number(p), number(d), int(a) if a >= 0 else None]
                                for t, p, d, a in zip(seconds, prices, trend, ages, strict=True)
                            ],
                            pivots=pivot_events(
                                values, prefix + "price", start * SECOND, end * SECOND, normalize
                            ),
                        )
                    )
                trend = trend_classes(matrix, "rsi")
                panes.append(
                    dict(
                        kind="rsi",
                        frame=frame.name,
                        step=cadence.seconds,
                        points=[
                            [t, number(v), number(d), t - int(asof) if asof >= 0 else None]
                            for t, v, d, asof in zip(
                                seconds, matrix[:, 0], trend, times[rows] // SECOND, strict=True
                            )
                        ],
                        pivots=pivot_events(
                            values, prefix + "rsi", start * SECOND, end * SECOND, float
                        ),
                    )
                )
        return dict(start=start, end=end, resolution=cadence.name, panes=panes)
