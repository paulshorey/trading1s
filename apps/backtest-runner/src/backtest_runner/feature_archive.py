"""Restartable per-delivery native feature days with a separately recorded front choice."""

import fcntl
import hashlib
import json
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

import numpy as np
from strategy_core import (
    delivery_features,
    kernels,
    market,
    native_indicators,
    native_pivots,
    native_windows,
    state,
    swings,
    timeframes,
)
from strategy_core.delivery_features import CLOCKS, FEATURES, DeliveryFrame, clock_rows
from strategy_core.market import PRODUCTS
from strategy_core.native_windows import FRAMES
from strategy_core.state import export_state, import_state

from . import decision_view
from .databento_common import to_ns
from .decision_view import native_seconds, session_clock, verified_source
from .gc_roll import front_table
from .session_pilot import digest


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


FOMC = dict(
    known_at="2020-07-02T14:00Z",
    date_source="https://www.federalreserve.gov/newsevents/pressreleases/monetary20200702a.htm",
    time_source="https://www.federalreserve.gov/newsevents/pressreleases/monetary20130313a.htm",
    dates=[
        "2021-01-27T19:00Z",
        "2021-03-17T18:00Z",
        "2021-04-28T18:00Z",
        "2021-06-16T18:00Z",
        "2021-07-28T18:00Z",
        "2021-09-22T18:00Z",
        "2021-11-03T18:00Z",
        "2021-12-15T19:00Z",
    ],
)


def schema():
    modules = (
        sys.modules[__name__],
        decision_view,
        market,
        state,
        timeframes,
        delivery_features,
        native_indicators,
        native_pivots,
        native_windows,
        kernels,
        swings,
    )
    return dict(
        format="ohlcv-1s.delivery-features.v1",
        frames=[f.name for f in FRAMES],
        features=list(FEATURES),
        clocks=list(CLOCKS),
        releases=FOMC,
        execution_costs="unmodeled",
        builders={m.__name__: digest(Path(m.__file__)) for m in modules},
    )


def read_day(path, expected_previous, identity):
    meta = json.loads((path / "manifest.json").read_text())
    if (
        meta["identity"] != identity
        or meta["previous"] != expected_previous
        or meta["schema"] != fingerprint(schema())
    ):
        raise ValueError(f"Incompatible feature day: {path}")
    expected_files = {
        "clock.npz",
        "checkpoint.npz",
        *(symbol + ".npz" for symbol in meta["deliveries"]),
    }
    if set(meta["hashes"]) != expected_files or fingerprint(meta["contract"]) != meta["schema"]:
        raise ValueError("Incomplete feature manifest")
    for name, sha in meta["hashes"].items():
        if digest(path / name) != sha:
            raise ValueError(f"Feature checksum mismatch: {path / name}")
    return meta


def build_features(sources, destination, through=None):
    destination.mkdir(parents=True, exist_ok=True)
    with (destination / ".writer.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _build(sources, destination, through)


def _build(sources, destination, through):
    spec = schema()
    spec_id = fingerprint(spec)
    previous = None
    previous_info = None
    previous_day = None
    prior_parts = []
    incumbent = None
    states = {}
    paths = []
    days = {}
    for source in sources:
        m, table, parts, mappings = verified_source(source)
        product = table["product"]
        edition = m.get("reference")
        tick = edition["tick_size_fixed"] if edition else PRODUCTS[product].tick_size
        if paths and paths[-1].parent.name != product:
            raise ValueError("Supply adjacent sources for one product")
        by_day = defaultdict(list)
        for part in parts.values():
            by_day[part["trade_date"]].append(part)
        source_id = digest(source / "manifest.json")
        for row in table["sessions"]:
            day = row["trade_date"]
            if through and day > through:
                break
            info = m["sessions"][day]
            first = info["first_ordinal"]
            ends = session_clock(info)
            if previous_info and (
                day <= previous_day
                or first != previous_info["first_ordinal"] + previous_info["scheduled_seconds"]
                or ends[0] <= previous_info["intervals"][-1][-1]
            ):
                raise ValueError("Overlapping or nonconsecutive source shards")
            if edition and previous_info:
                # Re-rank at shard openings with the previous completed session and incumbent.
                pair = {previous_day: previous_info, day: info}
                row = front_table(
                    pair, prior_parts, mappings, edition=edition, incumbent=incumbent
                )["sessions"][-1]
            chosen = row["selected"]
            if chosen:
                incumbent = chosen["delivery"]
            identity = fingerprint([source_id, product, day, tick, spec_id, row])
            folder = destination / product
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / day
            if path.exists():
                for part in by_day[day]:
                    if digest(source / part["path"]) != part["sha256"]:
                        raise ValueError("Input partition checksum mismatch")
                meta = read_day(path, previous, identity)
                states = None  # restore only at the first unpublished day
            else:
                if not paths and any(folder.glob("*/manifest.json")):
                    raise ValueError("Existing history starts on a different date")
                if states is None:
                    states = {}
                    with np.load(paths[-1] / "checkpoint.npz", allow_pickle=False) as archive:
                        ck = dict(archive)
                        for symbol, delivery in meta["deliveries"].items():
                            streams = [DeliveryFrame(f, meta["tick_size_fixed"]) for f in FRAMES]
                            for f, stream in zip(FRAMES, streams, strict=True):
                                import_state(stream, ck, symbol + "." + f.name + ".")
                            states[(symbol, delivery)] = streams
                with tempfile.TemporaryDirectory(dir=folder) as tmp:
                    staged = Path(tmp) / "day"
                    staged.mkdir()
                    ck = {}
                    prior_keys = set(states)
                    active = {}
                    deliveries = {}
                    for part in by_day[day]:
                        symbol = part["symbol"]
                        key = (symbol, part["delivery_month"])
                        rows, _ = native_seconds(
                            source, part, symbol, ends, info["utc_conditions"], mappings
                        )
                        streams = states.get(key)
                        if streams is None:
                            streams = [DeliveryFrame(f, tick) for f in FRAMES]
                        if any(s.pivots.indicators.tick_size != tick for s in streams):
                            raise ValueError(
                                "Continuity across a tick regime change needs a declared reset"
                            )
                        data = {"coverage_known": rows[:, 5] == 0, "observed": rows[:, 4] > 0}
                        for frame, stream in zip(FRAMES, streams, strict=True):
                            out = stream.session(rows, ends, first)
                            data.update({frame.name + "." + k: v for k, v in out.items()})
                            ck.update(export_state(stream, symbol + "." + frame.name + "."))
                        np.savez_compressed(staged / f"{symbol}.npz", **data)
                        active[key] = streams
                        deliveries[symbol] = key[1]
                    states = active
                    np.savez_compressed(staged / "checkpoint.npz", **ck)
                    intervals = info["intervals"]
                    releases = [
                        (to_ns(FOMC["known_at"]), to_ns(at))
                        for at in FOMC["dates"]
                        if intervals[0][0] <= to_ns(at) <= intervals[-1][1]
                    ]
                    clocks = clock_rows(
                        ends, intervals, to_ns(edition["known_at"]) if edition else None, releases
                    )
                    np.savez_compressed(staged / "clock.npz", end_ns=ends, features=clocks)
                    meta = dict(
                        identity=identity,
                        previous=previous,
                        schema=spec_id,
                        contract=spec,
                        source_manifest=source_id,
                        product=product,
                        day=day,
                        tick_size_fixed=tick,
                        calendar=fingerprint(info),
                        selection=row,
                        deliveries=deliveries,
                        discontinued=sorted(
                            symbol
                            for symbol, delivery in prior_keys
                            if (symbol, delivery) not in active
                        ),
                        absence_policy="reset_missing_partition_classify_scanned_slots",
                        hashes={p.name: digest(p) for p in staged.glob("*.npz")},
                    )
                    (staged / "manifest.json").write_text(
                        json.dumps(meta, sort_keys=True, indent=2) + "\n"
                    )
                    try:
                        staged.rename(path)
                    except OSError:
                        if (
                            not path.is_dir()
                            or (path / "manifest.json").read_bytes()
                            != (staged / "manifest.json").read_bytes()
                        ):
                            raise
                        read_day(path, previous, identity)
            paths.append(path)
            previous = digest(path / "manifest.json")
            days[day] = previous
            previous_day, previous_info, prior_parts = day, info, by_day[day]
    if not paths:
        raise ValueError("No sessions in requested range")
    bundle = dict(
        format="ohlcv-1s.feature-dataset.v1",
        product=product,
        days=days,
        schema=spec_id,
        contract=spec,
        feature_order=feature_order(),
        costs=fingerprint(spec["execution_costs"]),
        head=previous,
    )
    sealed = folder / "datasets" / (fingerprint(bundle) + ".json")
    sealed.parent.mkdir(exist_ok=True)
    payload = json.dumps(bundle, sort_keys=True, indent=2) + "\n"
    if sealed.exists():
        if sealed.read_text() != payload:
            raise ValueError("Dataset manifest checksum mismatch")
    else:
        with tempfile.NamedTemporaryFile("w", dir=sealed.parent, delete=False) as tmp:
            tmp.write(payload)
        Path(tmp.name).replace(sealed)
    return dict(
        path=str(folder),
        dataset=str(sealed),
        sessions=len(paths),
        last_day=previous_day,
        head=previous,
    )


def feature_order():
    return [
        *(name for name, _ in CLOCKS),
        *(f.name + "." + name for f in FRAMES for name, _ in FEATURES),
    ]


def dataset_day(manifest_path, day):
    bundle = json.loads(manifest_path.read_text())
    if (
        bundle.get("format") != "ohlcv-1s.feature-dataset.v1"
        or fingerprint(bundle) != manifest_path.stem
        or bundle["schema"] != fingerprint(schema())
        or fingerprint(bundle["contract"]) != bundle["schema"]
        or bundle["feature_order"] != feature_order()
        or bundle["costs"] != fingerprint(schema()["execution_costs"])
    ):
        raise ValueError("Unsupported or modified native dataset manifest")
    folder = manifest_path.parent.parent / day
    expected = bundle["days"][day]
    if digest(folder / "manifest.json") != expected:
        raise ValueError("Feature day differs from sealed dataset")
    return decision_features(folder)


def decision_features(day_path):
    """Read only normalized columns on the selected decision clock. Abstentions yield NaNs."""
    meta = json.loads((day_path / "manifest.json").read_text())
    if (
        meta.get("schema") != fingerprint(schema())
        or fingerprint(meta["contract"]) != meta["schema"]
    ):
        raise ValueError("Unsupported native feature schema")

    def load(name):
        path = day_path / name
        if digest(path) != meta["hashes"][name]:
            raise ValueError("Feature checksum mismatch")
        return np.load(path, allow_pickle=False)

    with load("clock.npz") as clocks:
        ends = clocks["end_ns"]
        matrix = clocks["features"]
    result = {name: matrix[:, i] for i, (name, _) in enumerate(CLOCKS)}
    chosen = meta["selection"]["selected"]
    if chosen and meta["deliveries"].get(chosen["symbol"]) != chosen["delivery"]:
        raise ValueError("Selected delivery missing from feature archive")
    with load(chosen["symbol"] + ".npz" if chosen else "clock.npz") as values:
        for f in FRAMES:
            if chosen:
                times = values[f.name + ".end_ns"]
                idx = times.searchsorted(ends, side="right") - 1
                if (idx < 0).any():
                    raise ValueError("Missing as-of seed")
                matrix = values[f.name + ".features"][idx]
                matrix[~values["coverage_known"]] = np.nan
            else:
                matrix = np.full((len(ends), len(FEATURES)), np.nan)
            result.update(
                {f.name + "." + name: matrix[:, i] for i, (name, _) in enumerate(FEATURES)}
            )
    return ends, result
