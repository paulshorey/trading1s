"""Seal sparse calendar features once per verified partition set; evaluate at any cadence."""

import json
import tempfile
from collections import defaultdict
from pathlib import Path

import numpy as np
from strategy_core import calendar_features as features
from strategy_core import reference_calendar as rc

from .decision_view import verified_source
from .feature_archive import fingerprint
from .session_pilot import digest


def checked_segments(product, days):
    segments = rc.segments(product, rc.FIRST, rc.LAST)
    intervals = defaultdict(list)
    pairs = []
    for segment in segments:
        pair = [int(t.timestamp()) * rc.NS for t in (segment.open, segment.close)]
        intervals[str(segment.trade_date)].append(pair)
        pairs.append(pair)
    low, high = min(days), max(days)
    if {d: v for d, v in intervals.items() if low <= d <= high} != {
        d: info["intervals"] for d, info in days.items()
    }:
        raise ValueError("Source clearing dates or scheduled segments differ from reference")
    return pairs, intervals


def publish(source, output):
    manifest, front, _, _ = verified_source(source)
    product = front["product"]
    edition = rc.edition()
    pinned = manifest.get("reference", {}).get("reference_edition")
    if pinned and pinned != edition:
        raise ValueError("Partition and clock calendar editions differ")
    days = manifest["sessions"]
    pairs, intervals = checked_segments(product, days)
    bounds = {}
    tables = {"segments": np.array(pairs, dtype=np.int64)}
    events = sorted(e for e in rc.event_types() if rc.applies(e, product))
    for event in events:
        bounds[event], tables[event] = features.event_table(event)
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        stage = Path(tmp) / "clocks"
        stage.mkdir()
        file = stage / "events.npz"
        np.savez_compressed(file, **tables)
        contract = dict(
            format="reference-clocks.v1",
            source=digest(source / "manifest.json"),
            product=product,
            edition=edition,
            days={d: intervals[d] for d in sorted(days)},
            events=events,
            columns=features.columns(events),
            coverage=bounds,
            resolver_sha256=digest(Path(rc.__file__)),
            features_sha256=digest(Path(features.__file__)),
            payload=digest(file),
        )
        target = output / fingerprint(contract)
        (stage / "manifest.json").write_text(json.dumps(contract, indent=2, sort_keys=True) + "\n")
        try:
            stage.rename(target)
        except OSError:
            if not target.is_dir() or any(
                digest(target / p.name) != digest(p) for p in stage.iterdir()
            ):
                raise ValueError("Existing calendar clock dataset differs") from None
    return {"manifest": str(target / "manifest.json"), "edition": edition, "events": len(events)}


class ClockDataset:
    def __init__(self, path, source_hash, product):
        contract = json.loads(path.read_text())
        file = path.parent / "events.npz"
        if (
            fingerprint(contract) != path.parent.name
            or contract["format"] != "reference-clocks.v1"
            or contract["source"] != source_hash
            or contract["product"] != product
            or contract["columns"] != features.columns(contract["events"])
            or contract["resolver_sha256"] != digest(Path(rc.__file__))
            or contract["features_sha256"] != digest(Path(features.__file__))
            or digest(file) != contract["payload"]
        ):
            raise ValueError("Incompatible or modified calendar clock dataset")
        with np.load(file, allow_pickle=False) as archive:
            self.tables = dict(archive)
        self.contract = contract

    def at(self, day, ends, events=None):
        if day not in self.contract["days"]:
            raise ValueError("Missing calendar clock trade date")
        ends = np.asarray(ends, dtype=np.int64)
        pairs = np.asarray(self.contract["days"][day])
        index = pairs[:, 1].searchsorted(ends)
        if np.any(index >= len(pairs)) or np.any(ends <= pairs[index, 0]):
            raise ValueError("Decision is outside the pinned clearing date or falls in a break")
        return features.evaluate(
            ends,
            self.tables,
            self.contract["coverage"],
            self.contract["events"] if events is None else events,
        )
