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
    reference_calendar,
    state,
    swings,
    timeframes,
)
from strategy_core.delivery_features import CLOCKS, FEATURES, DeliveryFrame
from strategy_core.market import PRODUCTS
from strategy_core.native_windows import FRAMES
from strategy_core.state import export_state, import_state

from . import databento_common, decision_view, gc_roll, session_pilot, source_edition
from .databento_common import to_ns
from .decision_view import native_seconds, session_clock, verified_source
from .gc_roll import front_table
from .periods import check_bar_dates
from .session_pilot import digest


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


# Read the previously published v1 archive with its exact original schema and checksums.
LEGACY_SCHEMA = "3838d25c12cfcf65d32eccb912f07afae40f9fc019776aeeaf0074b448ff9fef"


def schema():
    modules = (
        sys.modules[__name__],
        decision_view,
        databento_common,
        source_edition,
        session_pilot,
        gc_roll,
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
        features=[list(item) for item in FEATURES],
        clocks=[list(item) for item in CLOCKS],
        reference_edition=reference_calendar.edition(),
        execution_costs="unmodeled",
        builders={m.__name__: digest(Path(m.__file__)) for m in modules},
    )


def read_day(path, header):
    meta = json.loads((path / "manifest.json").read_text())
    if any(meta.get(key) != value for key, value in header.items()):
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


def restore_streams(path, meta):
    states = {}
    with np.load(path / "checkpoint.npz", allow_pickle=False) as archive:
        ck = dict(archive)
        for symbol, delivery in meta["deliveries"].items():
            streams = [DeliveryFrame(f, meta["tick_size_fixed"]) for f in FRAMES]
            for f, stream in zip(FRAMES, streams, strict=True):
                import_state(stream, ck, symbol + "." + f.name + ".")
            states[(symbol, delivery)] = streams
    return states


def publish_day(path, source, parts, header, states, info, ends, mappings, edition):
    tick, first = header["tick_size_fixed"], info["first_ordinal"]
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / "day"
        staged.mkdir()
        ck = {}
        active = {}
        for part in parts:
            symbol = part["symbol"]
            key = (symbol, part["delivery_month"])
            rows, _ = native_seconds(source, part, symbol, ends, info["utc_conditions"], mappings)
            streams = states.get(key)
            if streams is None:
                streams = [DeliveryFrame(f, tick) for f in FRAMES]
            if any(s.pivots.indicators.tick_size != tick for s in streams):
                raise ValueError("Continuity across a tick regime change needs a declared reset")
            data = {"coverage_known": rows[:, 5] == 0, "observed": rows[:, 4] > 0}
            for frame, stream in zip(FRAMES, streams, strict=True):
                out = stream.session(rows, ends, first)
                data.update({frame.name + "." + k: v for k, v in out.items()})
                ck.update(export_state(stream, symbol + "." + frame.name + "."))
            np.savez_compressed(staged / f"{symbol}.npz", **data)
            active[key] = streams

        np.savez_compressed(staged / "checkpoint.npz", **ck)
        session = reference_calendar.session_distances(header["product"], ends)
        since, until = reference_calendar.distances(ends, "fomc_statement")
        clocks = np.column_stack((session["open_since"], session["close_until"], since, until))
        np.savez_compressed(staged / "clock.npz", end_ns=ends, features=clocks)
        meta = dict(
            **header,
            hashes={p.name: digest(p) for p in staged.glob("*.npz")},
        )
        (staged / "manifest.json").write_text(json.dumps(meta, sort_keys=True, indent=2) + "\n")
        try:
            staged.rename(path)
        except OSError:
            if (
                not path.is_dir()
                or (path / "manifest.json").read_bytes() != (staged / "manifest.json").read_bytes()
            ):
                raise
            read_day(path, header)
    return meta, active


def build_features(sources, destination, through=None):
    destination.mkdir(parents=True, exist_ok=True)
    with (destination / ".writer.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _build(sources, destination, through)


def _build(sources, destination, through):
    spec = schema()
    spec_id = fingerprint(spec)
    meta = {}
    previous = None
    prior_mappings = None
    previous_info = None
    previous_day = None
    prior_parts = []
    incumbent = None
    states = {}
    paths = []
    days = {}
    sealed_days = {}
    for source in sources:
        m, table, parts, mappings = verified_source(source)
        check_bar_dates(m["sessions"], through)
        product = table["product"]
        edition = m.get("reference")
        if (
            edition
            and edition.get("reference_edition", spec["reference_edition"])
            != spec["reference_edition"]
        ):
            raise ValueError("Source and feature calendar editions differ")
        tick = edition["tick_size_fixed"] if edition else PRODUCTS[product].tick_size
        if paths and paths[-1].parent.name != product:
            raise ValueError("Supply adjacent sources for one product")
        if not paths:
            for seal in (destination / product / "datasets").glob("*.json"):
                bundle = json.loads(seal.read_text())
                if fingerprint(bundle) != seal.stem or bundle["product"] != product:
                    raise ValueError("Modified prior dataset seal")
                for day, sha in bundle["days"].items():
                    if sealed_days.setdefault(day, sha) != sha:
                        raise ValueError("Conflicting sealed feature days")
        from .reference_clocks import checked_segments

        checked_segments(product, m["sessions"])
        by_day = defaultdict(list)
        for part in parts.values():
            by_day[part["trade_date"]].append(part)
        source_id = digest(source / "manifest.json")
        for index, row in enumerate(table["sessions"]):
            day = row["trade_date"]
            if through and day > through:
                break
            info = m["sessions"][day]
            first = info["first_ordinal"]
            ends = session_clock(info)
            if (
                index == 0
                and previous_info
                and (
                    not edition
                    or edition.get("previous_trade_date") != previous_day
                    or to_ns(edition["previous_close"]) != previous_info["intervals"][-1][1]
                )
            ):
                raise ValueError("Missing or incompatible preceding trade date and close")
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
                    pair,
                    prior_parts,
                    mappings,
                    edition=edition,
                    incumbent=incumbent,
                    previous_mappings=prior_mappings,
                )["sessions"][-1]
            chosen = row["selected"]
            if chosen:
                incumbent = chosen["delivery"]
            identity = fingerprint([source_id, product, day, tick, spec_id, row])
            folder = destination / product
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / day
            deliveries = {part["symbol"]: part["delivery_month"] for part in by_day[day]}
            if chosen and deliveries.get(chosen["symbol"]) != chosen["delivery"]:
                raise ValueError("Selected delivery missing from feature archive")
            if len(set(deliveries.values())) != len(deliveries):
                raise ValueError("Duplicate delivery identity")
            if previous_info:
                previous_symbols = {v: k for k, v in meta["deliveries"].items()}
                if any(previous_symbols.get(v, k) != k for k, v in deliveries.items()):
                    raise ValueError("Delivery alias transition needs dated continuity evidence")
            previous_deliveries = meta["deliveries"] if previous_info else {}
            header = dict(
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
                    k for k, v in previous_deliveries.items() if deliveries.get(k) != v
                ),
                tick_regime_reset=bool(previous_info and meta["tick_size_fixed"] != tick),
                absence_policy="reset_missing_partition_classify_scanned_slots",
            )
            if day in sealed_days and (
                not path.is_dir() or digest(path / "manifest.json") != sealed_days[day]
            ):
                raise ValueError("Feature day differs from prior dataset seal")
            if path.exists():
                for part in by_day[day]:
                    if digest(source / part["path"]) != part["sha256"]:
                        raise ValueError("Input partition checksum mismatch")
                meta = read_day(path, header)
                states = None  # restore only at the first unpublished day
            else:
                if not paths and any(folder.glob("*/manifest.json")):
                    raise ValueError("Existing history starts on a different date")
                if states is None:
                    states = restore_streams(paths[-1], meta)
                if previous_info and meta["tick_size_fixed"] != tick:
                    states = {}
                meta, states = publish_day(
                    path, source, by_day[day], header, states, info, ends, mappings, edition
                )
            paths.append(path)
            previous = digest(path / "manifest.json")
            days[day] = previous
            previous_day, previous_info, prior_parts = day, info, by_day[day]
            prior_mappings = mappings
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


def dataset_day(manifest_path, day, *, decisions=None):
    check_bar_dates([day])
    bundle = json.loads(manifest_path.read_text())
    if (
        bundle.get("format") != "ohlcv-1s.feature-dataset.v1"
        or fingerprint(bundle) != manifest_path.stem
        or bundle["schema"] not in (LEGACY_SCHEMA, fingerprint(schema()))
        or fingerprint(bundle["contract"]) != bundle["schema"]
        or bundle["feature_order"] != feature_order()
        or bundle["costs"] != fingerprint(schema()["execution_costs"])
    ):
        raise ValueError("Unsupported or modified native dataset manifest")
    folder = manifest_path.parent.parent / day
    expected = bundle["days"][day]
    if digest(folder / "manifest.json") != expected:
        raise ValueError("Feature day differs from sealed dataset")
    if decisions is not None:
        meta = json.loads((folder / "manifest.json").read_text())
        decision = json.loads((decisions / "manifest.json").read_text())
        entry = decision["sessions"][day]
        if (
            decision["source_manifest"] != meta["source_manifest"]
            or entry["selected"] != meta["selection"]["selected"]
            or digest(decisions / f"{day}.npz") != entry["sha256"]
            or digest(decisions / f"{day}.horizons.npy") != entry["horizon_sha256"]
        ):
            raise ValueError("Decision or horizon source differs from feature dataset")
    return decision_features(folder)


def decision_features(day_path):
    """Read only normalized columns on the selected decision clock. Abstentions yield NaNs."""
    meta = json.loads((day_path / "manifest.json").read_text())
    if (
        meta.get("schema") not in (LEGACY_SCHEMA, fingerprint(schema()))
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
