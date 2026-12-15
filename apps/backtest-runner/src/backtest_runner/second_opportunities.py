"""Publish development-only opportunity labels and independent feature snapshots."""

import csv
import json
import tempfile
from collections import Counter
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from strategy_core import conditions, opportunities
from strategy_core.market import SECOND

from . import second_data, second_screen, second_urls
from .feature_archive import fingerprint
from .periods import research_dates
from .session_pilot import digest

DEFAULT_FEATURES = (
    "rsi_15",
    "price_low_class_15",
    "rsi_low_class_15",
    "price_high_class_15",
    "rsi_high_class_15",
    "mom_15",
    "flow_15",
)
REVIEW_FIELDS = (
    "product",
    "day",
    "symbol",
    "delivery",
    "decision_utc",
    "label",
    "target_ticks",
    "reach_seconds",
    "adverse_ticks",
    "peak_close_ticks",
    "min_retained",
    "change_ticks",
    "chart",
)


def _write(path, arrays):
    pq.write_table(pa.table(arrays), path, compression="zstd")
    return digest(path)


def _day(dataset, day, folder, spec, names, clauses, writer):
    meta = dataset.spec["days"][day]
    info = {k: meta[k] for k in ("status", "symbol", "delivery", "tick", "rows_sha")}
    info["scheduled"] = sum((b - a) // SECOND for a, b in meta["segments"])
    if meta["status"] != "active":
        return info
    rows = dataset.day(day, names)
    ids = second_data.columns(dataset.root, dataset.product, meta, ["instrument_id"])
    decisions, labels = opportunities.sustained_moves(
        rows.raw, rows.ends, rows.eligible, rows.values["vol_ticks"], meta["tick"], spec
    )
    inputs = dict(end_ns=rows.ends[decisions], instrument_id=ids["instrument_id"][decisions])
    for name in names:
        values = rows.values[name][decisions]
        inputs[name] = pa.array(values, mask=~np.isfinite(values))
    info["inputs_sha"] = _write(folder / f"{day}.inputs.parquet", inputs)
    info["labels_sha"] = _write(folder / f"{day}.labels.parquet", labels)
    split = ()
    if clauses:
        at = rows.ends.searchsorted(labels["end_ns"])
        split = tuple(mask[at] for mask in rows.evaluate(clauses))
    counts = opportunities.counts(labels["label"], *split)
    counts.update(decisions=len(decisions), censored=len(decisions) - counts["rows"], review=0)
    for k in opportunities.review_indices(labels):
        ts = int(labels["end_ns"][k]) // SECOND
        chart = second_urls.build_explorer_url(
            product=dataset.product,
            start=ts - 900,
            end=ts + spec.horizon,
            at=ts,
            columns=names,
            candle="display",
            pins=second_urls._subset_pins(dataset.pins, dataset.product, names),
        )
        writer.writerow(
            dict(
                product=dataset.product,
                day=day,
                symbol=meta["symbol"],
                delivery=meta["delivery"],
                decision_utc=second_urls.fmt_utc(ts),
                chart=chart,
                **{key: labels[key][k] for key in REVIEW_FIELDS if key in labels},
            )
        )
        counts["review"] += 1
    info["counts"] = counts
    return info


def run(
    root,
    products,
    *,
    spec,
    output=None,
    pins=None,
    start=None,
    end=None,
    features=DEFAULT_FEATURES,
    where=None,
):
    root = Path(root)
    research_dates("development", start, end)
    resolved = second_data.revisions(root) if pins is None else pins
    products = sorted(set(products or resolved))
    if not products or set(products) - resolved.keys():
        raise ValueError("Every requested product needs a published dataset pin")
    clauses = conditions.parse(where) if where is not None else []
    names = second_urls.normalize_selected_columns(
        ["vol_ticks", *features, *conditions.names(clauses)], None
    )
    used = second_screen._dependency_pins(products, names, resolved)
    datasets = {p: second_data.Dataset(root, p, used) for p in used}
    days = {}
    for p in products:
        missing = set(names) - datasets[p].spec["features"].keys()
        if missing:
            raise ValueError(f"{p} missing inputs: {sorted(missing)}")
        days[p] = second_screen._development_days(datasets[p], start, end)
    for name in names:
        if name.startswith("peer_"):
            peer = name.split("_", 2)[1]
            if peer not in used:
                raise ValueError(f"Missing peer pin for {peer}")
            # Peer loads can read any overlapping day, including at range edges.
            second_screen._development_days(datasets[peer])
    provenance = second_screen._calculation_provenance()
    for path in (__file__, opportunities.__file__, second_urls.__file__):
        provenance["code"][Path(path).name] = digest(Path(path))
    request = dict(
        format="second-opportunities.v1",
        products=products,
        pins=used,
        editions={p: ds.spec["edition"] for p, ds in datasets.items()},
        start=start.isoformat() if start else None,
        end=end.isoformat() if end else None,
        spec=asdict(spec),
        inputs=names,
        condition=conditions.text(clauses) if clauses else None,
        provenance=provenance,
    )
    output = Path(output) if output else root.parent / "second-opportunities"
    output.mkdir(parents=True, exist_ok=True)
    target = output / fingerprint(request)
    if target.exists():
        raise ValueError(f"Run already exists: {target}")
    look = second_screen.log_look(
        root.parent / "looks.jsonl",
        dict(
            at=datetime.now(UTC).isoformat(timespec="seconds"),
            kind="second_opportunities",
            span="development",
            run=target.name,
            **request,
        ),
    )
    empty_masks = (np.empty(0, dtype=bool),) * 2 if clauses else ()
    empty_counts = opportunities.counts(np.empty(0, dtype=np.int8), *empty_masks)
    empty_counts.update(decisions=0, censored=0, review=0)
    summaries = {}
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        stage = Path(tmp) / "run"
        stage.mkdir()
        details = {}
        with (stage / "review.csv").open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=REVIEW_FIELDS)
            writer.writeheader()
            for p in products:
                folder = stage / p
                folder.mkdir()
                totals = Counter(empty_counts)
                details[p] = {}
                for day in days[p]:
                    info = _day(datasets[p], day, folder, spec, names, clauses, writer)
                    details[p][day] = info
                    totals.update(info.get("counts", {}))
                summaries[p] = dict(first=days[p][0], last=days[p][-1], days=len(days[p]), **totals)
        report = dict(
            request=request,
            look=look,
            summary=summaries,
            days=details,
            review_sha=digest(stage / "review.csv"),
        )
        (stage / "run.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
        stage.rename(target)
    return dict(path=str(target), look=look, summary=summaries)
