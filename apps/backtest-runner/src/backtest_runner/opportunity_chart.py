"""Read only published development move labels matching the displayed product pin."""

import json
import re
from dataclasses import asdict
from datetime import date
from functools import lru_cache

import pyarrow.parquet as pq
from strategy_core.market import SECOND
from strategy_core.opportunities import MoveSpec
from strategy_core.opportunity_review import marker_indices

from .feature_archive import fingerprint
from .periods import research_dates
from .second_data import Dataset
from .session_pilot import digest

_COLUMNS = (
    "end_ns",
    "horizon_end_ns",
    "label",
    "first_side",
    "reach_seconds",
    "target_ticks",
    "adverse_ticks",
    "peak_close_ticks",
    "min_retained",
    "change_ticks",
)


@lru_cache(maxsize=2048)
def _report(path, identity):
    report = json.loads(path.read_text())
    request = report["request"]
    if request["format"] != "second-opportunities.v1" or fingerprint(request) != path.parent.name:
        raise ValueError("Invalid opportunity run")
    return report


def _runs(dataset):
    root = dataset.root.parent / "second-opportunities"
    p = dataset.product
    for path in sorted(root.glob("*/run.json")):
        if not re.fullmatch("[0-9a-f]{64}", path.parent.name):
            continue
        st = path.stat()
        report = _report(path, (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns))
        req = report["request"]
        if p not in req["products"] or req["pins"].get(p) != dataset.pins[p]:
            continue
        days = report["days"][p]
        if not days or req["editions"][p] != dataset.spec["edition"]:
            continue
        first, last = min(days), max(days)
        research_dates("development", date.fromisoformat(first), date.fromisoformat(last))
        spec = MoveSpec(**req["spec"])
        yield dict(id=path.parent.name, first=first, last=last, spec=asdict(spec)), days


def window(dataset: Dataset, start, end, *, run=None, every=False):
    if start >= end:
        raise ValueError("Expected a nonempty opportunity window")
    runs = sorted(_runs(dataset), key=lambda item: len(item[1]), reverse=True)
    if not runs:
        return dict(runs=[], markers=[])
    selected = next((item for item in runs if item[0]["id"] == run), None) if run else runs[0]
    if selected is None:
        raise ValueError("No opportunity run matches the displayed revision")
    info, days = selected
    spec = MoveSpec(**info["spec"])
    response = dict(runs=[r for r, _ in runs], run=info["id"], markers=[], zoom=False)
    folder = dataset.root.parent / "second-opportunities" / info["id"] / dataset.product
    visible = [
        (day, meta)
        for day, meta in sorted(dataset.spec["days"].items())
        if day in days
        and meta["status"] == "active"
        and meta["segments"][0][0] < end * SECOND
        and meta["segments"][-1][1] > start * SECOND
    ]
    # Bound I/O and rendering on multi-year zooms. Never present an arbitrary prefix.
    if len(visible) > 14:
        return {**response, "zoom": True}
    for day, meta in visible:
        entry = days[day]
        if any(entry[k] != meta[k] for k in ("status", "symbol", "delivery", "tick", "rows_sha")):
            raise ValueError("Opportunity source differs from decision rows")
        path = folder / f"{day}.labels.parquet"
        if digest(path) != entry["labels_sha"]:
            raise ValueError("Modified opportunity labels")
        table = pq.ParquetFile(path).read(columns=list(_COLUMNS))
        labels = {k: table[k].to_numpy() for k in _COLUMNS}
        idx = marker_indices(labels, spec, every=every)
        times = labels["end_ns"][idx]
        idx = idx[(times > start * SECOND) & (times <= end * SECOND)]
        if len(response["markers"]) + len(idx) > 1200:
            return {**response, "markers": [], "zoom": True}
        for i in idx:
            response["markers"].append(
                dict(
                    t=int(labels["end_ns"][i]) // SECOND,
                    held=bool(labels["label"][i]),
                    side=int(labels["first_side"][i]),
                    reach=int(labels["reach_seconds"][i]),
                    target=float(labels["target_ticks"][i]),
                    adverse=float(labels["adverse_ticks"][i]),
                    peak=float(labels["peak_close_ticks"][i]),
                    retained=float(labels["min_retained"][i]),
                    change=float(labels["change_ticks"][i]),
                )
            )
    return response
