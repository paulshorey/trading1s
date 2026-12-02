"""Publish indicator sidecars aligned with the existing bounded GC decision view."""

import json
import tempfile
from pathlib import Path

import numpy as np
from strategy_core.market import PRODUCTS
from strategy_core.native_indicators import COLUMNS, FEATURES, PERIOD, NativeIndicators
from strategy_core.native_windows import FRAMES

from .decision_view import native_seconds, session_clock, verified_source
from .gc_roll import DELIVERIES
from .periods import check_bar_dates
from .session_pilot import digest


def build_indicators(source: Path, decisions: Path, destination: Path):
    manifest, table, parts, mappings = verified_source(source)
    check_bar_dates(manifest["sessions"])
    decision_index = decisions / "manifest.json"
    decision = json.loads(decision_index.read_text())
    source_hash = digest(source / "manifest.json")
    if (
        decision["version"] != 1
        or decision["source_manifest"] != source_hash
        or decision["front_sha256"] != manifest["front_selection_sha256"]
        or set(decision["sessions"]) != set(manifest["sessions"])
    ):
        raise ValueError("Decision manifest disagrees with session source")
    by_day = {}
    for (day, _symbol), part in parts.items():
        if "reference" in manifest or part["delivery_month"] in DELIVERIES:
            by_day.setdefault(day, []).append(part)
    tick = (
        manifest["reference"]["tick_size_fixed"]
        if "reference" in manifest
        else PRODUCTS["GC"].tick_size
    )
    states = {}
    index = {}
    ready_total = 0
    destination.mkdir(parents=True, exist_ok=True)
    final = destination / f"{table['product']}-{manifest['month']}-indicators-v1"
    with tempfile.TemporaryDirectory(dir=destination) as tmp:
        folder = Path(tmp) / "indicators"
        folder.mkdir()
        for selection in table["sessions"]:
            day = selection["trade_date"]
            chosen = selection["selected"]
            session = manifest["sessions"][day]
            ends = session_clock(session)
            first = session["first_ordinal"]
            entry = decision["sessions"][day]
            path = decisions / f"{day}.npz"
            if entry["selected"] != chosen or digest(path) != entry["sha256"]:
                raise ValueError(f"Decision source mismatch on {day}")
            output = {}
            with np.load(path, allow_pickle=False) as base:
                if not np.array_equal(ends, base["end_ns"]) or not np.array_equal(
                    np.arange(first, first + len(ends)), base["slot_ordinal"]
                ):
                    raise ValueError(f"Decision clock mismatch on {day}")
                ready = base["eligible"].copy()
                present = set()
                for part in by_day.get(day, []):
                    key = (part["symbol"], part["delivery_month"])
                    present.add(key)
                    streams = states.get(key)
                    if streams is None:
                        streams = states[key] = [NativeIndicators(frame, tick) for frame in FRAMES]
                    dense, _ = native_seconds(
                        source, part, key[0], ends, session["utc_conditions"], mappings
                    )
                    selected = chosen is not None and key == (chosen["symbol"], chosen["delivery"])
                    for frame, stream in zip(FRAMES, streams, strict=True):
                        result = stream.update(dense, ends, first, join=selected)
                        if selected:
                            values, timestamps = result
                            if not np.array_equal(timestamps, base[frame.name + "_end_ns"]):
                                raise ValueError(f"Indicator clock mismatch on {day} {frame.name}")
                            output[frame.name] = values
                            ready &= np.isfinite(values).all(axis=1)
                states = {k: v for k, v in states.items() if k in present}
                if not output:
                    if chosen:
                        raise ValueError(f"Missing selected delivery on {day}")
                    ready[:] = False
                    output = {f.name: np.full((len(ends), len(COLUMNS)), np.nan) for f in FRAMES}
            ready_total += int(ready.sum())
            path = folder / f"{day}.npz"
            np.savez_compressed(path, eligible=ready, **output)
            index[day] = dict(sha256=digest(path), ready=int(ready.sum()), rows=len(ends))
        meta = dict(
            version=1,
            product=table["product"],
            **({"source_period": manifest["month"]} if "reference" in manifest else {"year": 2021}),
            source_manifest=source_hash,
            decision_manifest=digest(decision_index),
            period=PERIOD,
            floor_ticks=1,
            tick_size_fixed=tick,
            columns=COLUMNS,
            features={f.name: f.unit for f in FEATURES},
            sessions=index,
        )
        index_path = folder / "manifest.json"
        index_path.write_text(json.dumps(meta, sort_keys=True, indent=2) + "\n")
        if final.exists():
            if index_path.read_bytes() != (final / "manifest.json").read_bytes() or any(
                digest(final / f"{day}.npz") != row["sha256"] for day, row in index.items()
            ):
                raise ValueError(f"Existing indicator view differs: {final}")
        else:
            folder.rename(final)
    return dict(path=str(final), sessions=len(index), ready=ready_total)
