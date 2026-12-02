"""Publish per-delivery pivot timelines before selecting a front contract."""

import json
import tempfile
from collections import defaultdict
from pathlib import Path

import numpy as np
from strategy_core.market import PRODUCTS
from strategy_core.native_indicators import PERIOD
from strategy_core.native_pivots import RSI_FLOOR, NativePivots
from strategy_core.native_windows import FRAMES

from .decision_view import native_seconds, session_clock, verified_source
from .periods import check_bar_dates
from .session_pilot import digest


def build_pivots(source: Path, destination: Path):
    manifest, table, parts, mappings = verified_source(source)
    check_bar_dates(manifest["sessions"])
    product = table["product"]
    tick = (
        manifest["reference"]["tick_size_fixed"]
        if "reference" in manifest
        else PRODUCTS[product].tick_size
    )
    by_day = defaultdict(list)
    for part in parts.values():
        by_day[part["trade_date"]].append(part)
    destination.mkdir(parents=True, exist_ok=True)
    final = destination / f"{product}-{manifest['month']}-pivots-v1"
    index = {}
    states = {}
    confirmations = 0
    with tempfile.TemporaryDirectory(dir=destination) as tmp:
        folder = Path(tmp) / "pivots"
        folder.mkdir()
        for selection in table["sessions"]:
            day = selection["trade_date"]
            info = manifest["sessions"][day]
            ends = session_clock(info)
            first = info["first_ordinal"]
            (folder / day).mkdir()
            active = {}
            files = {}
            for part in by_day[day]:
                symbol = part["symbol"]
                delivery = part["delivery_month"]
                key = (symbol, delivery)
                streams = states.get(key)
                if streams is None:
                    streams = [NativePivots(frame, tick) for frame in FRAMES]
                active[key] = streams
                rows, _ = native_seconds(
                    source, part, symbol, ends, info["utc_conditions"], mappings
                )
                data = {}
                for frame, stream in zip(FRAMES, streams, strict=True):
                    columns = {k: [v] for k, v in stream.opening(ends[0]).items()}
                    for i in range(0, len(ends), 4096):
                        emitted = stream.update(rows[i : i + 4096], ends[i : i + 4096], first + i)
                        for k, v in emitted.items():
                            confirmations += int((v["confirmed_ns"] >= 0).sum())
                            columns[k].append(v)
                    for k, pieces in columns.items():
                        data[frame.name + "." + k] = np.concatenate(pieces)
                path = folder / day / f"{symbol}.npz"
                np.savez_compressed(path, **data)
                files[symbol] = dict(delivery=delivery, sha256=digest(path))
            states = active
            chosen = selection["selected"]
            if chosen and files.get(chosen["symbol"], {}).get("delivery") != chosen["delivery"]:
                raise ValueError(f"Missing selected delivery on {day}")
            index[day] = dict(selected=chosen, files=files)
        meta = dict(
            version=1,
            product=product,
            period=PERIOD,
            tick_size_fixed=tick,
            threshold_atr=1,
            rsi_floor_points=RSI_FLOOR,
            source_manifest=digest(source / "manifest.json"),
            sessions=index,
            confirmations=confirmations,
        )
        path = folder / "manifest.json"
        path.write_text(json.dumps(meta, sort_keys=True, indent=2) + "\n")
        if final.exists():
            if path.read_bytes() != (final / "manifest.json").read_bytes() or any(
                digest(final / day / f"{symbol}.npz") != file["sha256"]
                for day, entry in index.items()
                for symbol, file in entry["files"].items()
            ):
                raise ValueError(f"Existing pivot view differs: {final}")
        else:
            folder.rename(final)
    return dict(path=str(final), confirmations=confirmations, partitions=len(parts))
