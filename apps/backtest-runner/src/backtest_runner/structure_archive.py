"""Sealed GC development-year structure matrices and validated training reads."""

import json
import re
import tempfile
from datetime import date
from pathlib import Path

import numpy as np
from strategy_core import decision_structure as structure
from strategy_core.native_windows import FRAMES

from .decision_view import native_seconds, session_clock, verified_source
from .feature_archive import fingerprint
from .gc_benchmark import GC_2021_DECISIONS, GC_2021_SEAL, GC_2021_SOURCE
from .session_pilot import digest

CODE_HASHES = ("core", "builder")
SHA256 = re.compile(r"[0-9a-f]{64}")
GC_SYMBOL = re.compile(r"GC[FGHJKMNQUVXZ][0-9]{1,2}")
DAY_COLUMNS = dict(
    end_ns="i8",
    slot_ordinal="i8",
    instrument_id="i8",
    observed="b1",
    coverage_known="b1",
    eligible="b1",
    **{key: "f8" for key in structure.COLUMNS},
)


def format_contract():
    return dict(
        format="ohlcv-1s.gc-structure.v1",
        product="GC",
        period="2021",
        feature_dataset=GC_2021_SEAL,
        decisions=GC_2021_DECISIONS,
        columns=[list(item) for item in structure.COLUMNS.items()],
    )


def contract():
    return dict(
        **format_contract(),
        core=digest(Path(structure.__file__)),
        builder=digest(Path(__file__)),
    )


def _is_sha256(value):
    return isinstance(value, str) and SHA256.fullmatch(value) is not None


def _iso_date(value):
    try:
        parsed = date.fromisoformat(value)
    except (ValueError, TypeError):
        return None
    return parsed if parsed.isoformat() == value else None


def _valid_day(day, entry):
    parsed = _iso_date(day)
    if (
        parsed is None
        or parsed.year != 2021
        or not isinstance(entry, dict)
        or entry.keys() != {"file", "rows", "sha256", "selected", "reason"}
        or entry["file"] != day + ".npz"
        or type(entry["rows"]) is not int
        or not 0 < entry["rows"] < 2**31
        or not _is_sha256(entry["sha256"])
        or not isinstance(entry["reason"], str)
        or not entry["reason"].strip()
    ):
        return False
    selected = entry["selected"]
    if selected is None:
        return True
    if not isinstance(selected, dict) or selected.keys() != {"symbol", "delivery", "instrument_id"}:
        return False
    delivery = _iso_date(selected["delivery"])
    return (
        delivery is not None
        and delivery.day == 1
        and isinstance(selected["symbol"], str)
        and GC_SYMBOL.fullmatch(selected["symbol"]) is not None
        and type(selected["instrument_id"]) is int
        and 0 < selected["instrument_id"] < 2**32
    )


def open_dataset(path):
    bundle = json.loads(path.read_text())
    if not isinstance(bundle, dict) or bundle.keys() != {"contract", "source", "days"}:
        raise ValueError("Unsupported or modified structure dataset")
    recorded, days = bundle["contract"], bundle["days"]
    spec = format_contract()
    if (
        fingerprint(bundle) != path.stem
        or not isinstance(recorded, dict)
        or recorded.keys() != spec.keys() | set(CODE_HASHES)
        or any(recorded[key] != value for key, value in spec.items())
        or not all(_is_sha256(recorded[key]) for key in CODE_HASHES)
        or bundle["source"] != GC_2021_SOURCE
        or not isinstance(days, dict)
        or len(days) != 252
        or any(not _valid_day(day, entry) for day, entry in days.items())
    ):
        raise ValueError("Unsupported or modified structure dataset")
    return bundle


def read_day(folder, entry):
    path = folder / entry["file"]
    if digest(path) != entry["sha256"]:
        raise ValueError("Structure day checksum mismatch")
    with np.load(path, allow_pickle=False) as source:
        if source.files != list(DAY_COLUMNS):
            raise ValueError("Structure day columns differ from the format")
        data = dict(source)
    for key, dtype in DAY_COLUMNS.items():
        v = data[key]
        if v.shape != (entry["rows"],) or v.dtype.newbyteorder("=") != np.dtype(dtype):
            raise ValueError(f"Invalid structure day column {key}")
    return data


def publish(data_root, destination):
    source = data_root / "gc-history-v4/GC-2021"
    decisions = data_root / "decision-views/GC-2021-decisions"
    features = data_root / "delivery-features-v1/GC"
    seal = json.loads((features / "datasets" / (GC_2021_SEAL + ".json")).read_text())
    if (
        fingerprint(seal) != GC_2021_SEAL
        or digest(decisions / "manifest.json") != GC_2021_DECISIONS
    ):
        raise ValueError("Unexpected annual inputs")
    index = json.loads((decisions / "manifest.json").read_text())
    raw, front, parts, mappings = verified_source(source)
    source_id = digest(source / "manifest.json")
    if (
        source_id != index["source_manifest"]
        or raw["sessions"].keys() != seal["days"].keys()
        or index["sessions"].keys() != seal["days"].keys()
    ):
        raise ValueError("Mismatched source, selection, or dates")
    # Only a performance bound: warm every delivery used by the benchmark from its own
    # first partition. Its feature values never depend on when it will be selected.
    last_needed = {}
    for row in front["sessions"]:
        if chosen := row["selected"]:
            last_needed[chosen["symbol"], chosen["delivery"]] = row["trade_date"]
    states = {}
    bundle = dict(contract=contract(), source=source_id, days={})
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination) as tmp:
        stage = Path(tmp) / "dataset"
        stage.mkdir()
        for row in front["sessions"]:
            day, chosen = row["trade_date"], row["selected"]
            base_path = decisions / (day + ".npz")
            entry = index["sessions"][day]
            meta_path = features / day / "manifest.json"
            if digest(meta_path) != seal["days"][day] or digest(base_path) != entry["sha256"]:
                raise ValueError(f"Modified inputs on {day}")
            meta = json.loads(meta_path.read_text())
            if (
                meta["selection"] != row
                or entry["selected"] != chosen
                or meta["source_manifest"] != source_id
            ):
                raise ValueError(f"Mismatched front decision on {day}")
            info = raw["sessions"][day]
            ends = session_clock(info)
            with np.load(base_path) as base:
                if not np.array_equal(ends, base["end_ns"]):
                    raise ValueError(f"Decision clock mismatch on {day}")
                out = {
                    k: base[k]
                    for k in (
                        "end_ns",
                        "slot_ordinal",
                        "instrument_id",
                        "observed",
                        "coverage_known",
                        "eligible",
                    )
                }
                selected_close = base["close"]
            calculated = None
            for key, until in last_needed.items():
                symbol, delivery = key
                if day > until or meta["deliveries"].get(symbol) != delivery:
                    states.pop(key, None)
                    continue
                path = features / day / (symbol + ".npz")
                if digest(path) != meta["hashes"][path.name]:
                    raise ValueError(f"Modified features on {day} {symbol}")
                dense, ids = native_seconds(
                    source, parts[day, symbol], symbol, ends, info["utc_conditions"], mappings
                )
                close, known, observed = dense[:, 3], dense[:, 5] == 0, dense[:, 4] > 0
                selected = chosen is not None and key == (chosen["symbol"], chosen["delivery"])
                if selected and not all(
                    np.array_equal(a, b)
                    for a, b in (
                        (ids, out["instrument_id"]),
                        (known, out["coverage_known"]),
                        (observed, out["observed"]),
                        (close, selected_close),
                    )
                ):
                    raise ValueError("Decision and native bars disagree")
                if key not in states:
                    states[key] = [structure.StructureFrame() for _ in FRAMES]
                with np.load(path) as data:
                    if not (
                        np.array_equal(known, data["coverage_known"])
                        and np.array_equal(observed, data["observed"])
                    ):
                        raise ValueError("Underlying delivery coverage mismatch")
                    result = structure.structure_day(
                        states[key],
                        data,
                        ends,
                        close,
                        known,
                        observed,
                        out["eligible"],
                        meta["tick_size_fixed"],
                    )
                    if selected:
                        calculated = result
            if chosen and calculated is None:
                raise ValueError("Selected structure missing")
            if calculated is None:
                calculated = {k: np.full(len(ends), np.nan) for k in structure.COLUMNS}
            path = stage / (day + ".npz")
            np.savez_compressed(path, **out, **calculated)
            bundle["days"][day] = dict(
                file=path.name,
                rows=len(ends),
                sha256=digest(path),
                selected=chosen,
                reason=row["reason"],
            )
        seal_id = fingerprint(bundle)
        manifest = seal_id + ".json"
        (stage / manifest).write_text(json.dumps(bundle, indent=2, sort_keys=True) + "\n")
        final = destination / seal_id
        try:
            stage.rename(final)
        except OSError:
            if not final.is_dir() or open_dataset(final / manifest) != json.loads(
                json.dumps(bundle)
            ):
                raise
            for entry in bundle["days"].values():
                if digest(final / entry["file"]) != entry["sha256"]:
                    raise ValueError("Existing structure publication differs") from None
    return dict(manifest=str(final / manifest), days=len(bundle["days"]))
