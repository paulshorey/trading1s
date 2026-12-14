"""Locked JSONL pattern casebook CRUD and cross-example generalization."""

from __future__ import annotations

import fcntl
import json
import os
import re
import tempfile
import uuid
from datetime import UTC, date, datetime
from pathlib import Path

from strategy_core import conditions, second_summary

from .databento_common import ROOT
from .json_server import Conflict
from .periods import research_dates
from .second_archive import STORE
from .second_data import LEVELS, Dataset
from .second_urls import (
    _fmt_num,
    _pick_pins,
    _select_pins,
    _subset_pins,
    build_explorer_url,
    fmt_utc,
    parse_derived_pivots,
    parse_pivot_frame,
    parse_pivot_sensitivity,
    parse_run_id,
    parse_utc,
)

ANNOTATIONS = ROOT / "data/research/annotations.jsonl"
MAX_NOTE_CHARS = 2_000
MAX_TAG_CHARS = 64
TAG_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
ANNOTATION_ID_RE = re.compile(r"^[a-f0-9]{12,32}$")
POLARITIES = ("positive", "negative", "note")
DEFAULT_COMPARE_COLUMNS = (
    "rsi_1",
    "rsi_15",
    "rsi_60",
    "rsi_change_15",
    "rsi_low_class_15",
    "rsi_high_class_15",
    "price_low_class_15",
    "price_high_class_15",
    "low_agreement_15",
    "high_agreement_15",
    "price_trend_15",
    "rsi_trend_15",
    "mom_5",
    "mom_15",
    "mom_60",
    "flow_15",
    "support_distance_15",
)


def _read_annotations(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    out = []
    for line in path.read_text().splitlines():
        text = line.strip()
        if text:
            out.append(json.loads(text))
    return out


def list_annotations(
    path: Path | None = None, *, product: str | None = None, tag: str | None = None
) -> list[dict]:
    """List saved pattern annotations, newest first."""
    items = _read_annotations(ANNOTATIONS if path is None else path)
    if product:
        items = [i for i in items if i.get("product") == product]
    if tag:
        items = [i for i in items if i.get("tag") == tag]
    items.sort(key=lambda i: i.get("created_at", ""), reverse=True)
    return items


def save_annotation(payload: dict, *, path: Path | None = None, root: Path | None = None) -> dict:
    """Validate and append one developer pattern annotation on development data."""
    from .second_inspect import _locate_second, _read_single_point

    path = ANNOTATIONS if path is None else path
    root = STORE if root is None else root
    if not isinstance(payload, dict):
        raise ValueError("Annotation payload must be a JSON object")
    product = str(payload.get("product", "")).strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{1,8}", product):
        raise ValueError("Valid product is required")
    tag = str(payload.get("tag", "")).strip().lower()
    if not TAG_RE.fullmatch(tag):
        raise ValueError(
            "Tag must be 1..64 lowercase letters, digits, hyphens, dots, or underscores"
        )
    polarity = str(payload.get("polarity", "positive")).strip().lower()
    if polarity not in POLARITIES:
        raise ValueError(f"Polarity must be one of {POLARITIES}")
    note = str(payload.get("note", "")).strip()
    if len(note) > MAX_NOTE_CHARS:
        raise ValueError(f"Note must be at most {MAX_NOTE_CHARS} characters")
    start = parse_utc(payload["start"])
    end = parse_utc(payload["end"])
    if end <= start:
        raise ValueError("Annotation end must be after start")
    at = parse_utc(payload["at"]) if payload.get("at") is not None else end
    if not (start < at <= end):
        raise ValueError("Annotation focus `at` must fall inside (start, end]")
    candle = str(payload.get("candle") or "1m")
    if candle not in ("display", "1m", "1h"):
        raise ValueError("Choose display, 1m, or 1h candles")
    step = payload.get("step")
    step_val = int(step) if step is not None and int(step) > 0 else None
    if step_val is not None and step_val not in LEVELS:
        raise ValueError("Invalid display step")
    cols_raw = payload.get("columns") or []
    if not isinstance(cols_raw, list):
        raise ValueError("columns must be a list")
    columns = list(dict.fromkeys(str(c).strip() for c in cols_raw if str(c).strip()))
    where_raw = str(payload.get("where") or "").strip() or None
    clauses = conditions.parse(where_raw) if where_raw else None
    where = conditions.text(clauses) if clauses else None
    pivots_val = parse_pivot_frame(payload.get("pivots"))
    dpv_val = parse_derived_pivots(payload.get("derived_pivots"))
    pvs_raw = parse_pivot_sensitivity(payload.get("pivot_sensitivity"))
    pvs_val = pvs_raw if (pivots_val is not None or dpv_val is not None) else None
    run_val = parse_run_id(payload.get("run"))
    if dpv_val is not None and dpv_val not in columns:
        if len(columns) >= 24:
            raise ValueError(
                f"Derived pivot series {dpv_val!r} requires room within the 24-input limit"
            )
        columns.append(dpv_val)
    where_cols = conditions.names(clauses) if clauses else []
    all_cols = list(dict.fromkeys([*columns, *where_cols]))
    pins_in = payload.get("pins")
    resolved_pins = _pick_pins(root, product, pins_in if isinstance(pins_in, dict) else None)
    dataset = Dataset(root, product, resolved_pins)
    unknown = set(all_cols) - dataset.spec["features"].keys()
    if unknown:
        raise ValueError(f"Unknown inputs: {sorted(unknown)}")
    # Resolve `at` to a completed second and check its clearing date before loading values.
    located = _locate_second(dataset, at, snap="none")
    if located is None:
        raise ValueError(
            f"No completed decision second at {fmt_utc(at)} in pinned {product} dataset"
        )
    clearing_day, resolved_t, _ = located
    d = date.fromisoformat(clearing_day)
    research_dates("development", d, d)
    if not (start < resolved_t <= end):
        raise ValueError("Annotation focus `at` must fall inside (start, end]")
    # Validate all referenced peer dependencies and evaluate the saved condition before writing.
    for col in all_cols:
        if col.startswith("peer_"):
            parts = col.split("_", 2)
            if len(parts) == 3:
                peer = parts[1]
                if peer not in resolved_pins:
                    raise ValueError(f"Missing dataset pin for peer product {peer!r}")
                Dataset(root, peer, resolved_pins)
    minimal_pins = _select_pins(resolved_pins, product, all_cols, preserve_all=run_val is not None)
    point = _read_single_point(dataset, resolved_t, columns, candle, clauses, snap="none")
    if point is None:
        raise ValueError(
            f"No completed decision second at {fmt_utc(resolved_t)} in pinned {product} dataset"
        )
    raw_id = payload.get("id")
    if raw_id is not None:
        if not isinstance(raw_id, str) or not ANNOTATION_ID_RE.fullmatch(raw_id.strip()):
            raise ValueError("Invalid annotation id (use 12–32 lowercase hex characters)")
        ann_id = raw_id.strip()
    else:
        ann_id = uuid.uuid4().hex[:12]
    record = dict(
        id=ann_id,
        created_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        product=product,
        tag=tag,
        polarity=polarity,
        note=note,
        start=start,
        end=end,
        at=point["t"],
        at_utc=fmt_utc(point["t"]),
        day=point["day"],
        symbol=point["symbol"],
        candle=candle,
        step=step_val,
        columns=columns,
        where=where,
        pins=minimal_pins,
        explorer_url=build_explorer_url(
            product=product,
            start=start,
            end=end,
            columns=columns,
            candle=candle,
            step=step_val,
            at=point["t"],
            where=where,
            pivots=pivots_val,
            pivot_sensitivity=pvs_val,
            derived_pivots=dpv_val,
            run=run_val,
            pins=minimal_pins,
        ),
    )
    if pivots_val is not None:
        record["pivots"] = pivots_val
    if pvs_val is not None and pvs_val != 1.0:
        record["pivot_sensitivity"] = pvs_val
    if dpv_val is not None:
        record["derived_pivots"] = dpv_val
    if run_val is not None:
        record["run"] = run_val
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(".lock")
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        existing_items = _read_annotations(path)
        for existing in existing_items:
            if existing.get("id") == ann_id:
                existing_body = {k: v for k, v in existing.items() if k != "created_at"}
                incoming_body = {k: v for k, v in record.items() if k != "created_at"}
                if existing_body == incoming_body:
                    return existing
                raise Conflict(f"Annotation id {ann_id!r} already exists with different content")
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, sort_keys=True, allow_nan=False) + "\n")
    return record


def delete_annotation(annotation_id: str, *, path: Path | None = None) -> dict:
    """Remove an annotation by id atomically."""
    path = ANNOTATIONS if path is None else path
    if not ANNOTATION_ID_RE.fullmatch(annotation_id):
        raise ValueError("Invalid annotation id")
    if not path.is_file():
        raise FileNotFoundError("Annotation not found")
    lock_path = path.with_suffix(".lock")
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        items = _read_annotations(path)
        kept = [item for item in items if item.get("id") != annotation_id]
        if len(kept) == len(items):
            raise FileNotFoundError("Annotation not found")
        with tempfile.NamedTemporaryFile(
            dir=path.parent, mode="w", encoding="utf-8", delete=False
        ) as temp:
            for item in kept:
                temp.write(json.dumps(item, sort_keys=True, allow_nan=False) + "\n")
            temp_path = Path(temp.name)
        os.replace(temp_path, path)
    return dict(deleted=annotation_id, remaining=len(kept))


def compare_annotations(
    root: Path,
    tag: str,
    *,
    path: Path | None = None,
    product: str | None = None,
    columns: list[str] | tuple[str, ...] | None = None,
    pins: dict[str, str] | None = None,
    lookback_seconds: int = 300,
) -> dict:
    """Inspect all tagged examples and generalize separating features & candidate conditions.

    When `pins` is provided (e.g. from the open chart), every example is evaluated against
    those exact pins so reported coverage agrees with what Find where will match.
    """
    from .second_inspect import _locate_second, _read_single_point

    peer_datasets: dict[tuple[str, str], Dataset] = {}

    def _peer_same_contract(dataset: Dataset, peer: str, now_t: int, earlier_t: int) -> bool:
        peer_rev = dataset.pins.get(peer)
        if not peer_rev:
            return False
        cache_key = (peer, peer_rev)
        peer_ds = peer_datasets.get(cache_key)
        if peer_ds is None:
            try:
                peer_ds = Dataset(dataset.root, peer, dataset.pins)
            except (OSError, ValueError, KeyError):
                return False
            peer_datasets[cache_key] = peer_ds
        loc_now = _locate_second(peer_ds, now_t, snap="none")
        loc_earlier = _locate_second(peer_ds, earlier_t, snap="none")
        if loc_now is None or loc_earlier is None:
            return False
        meta_now = peer_ds.spec["days"][loc_now[0]]
        meta_earlier = peer_ds.spec["days"][loc_earlier[0]]
        return (
            meta_now.get("status") == "active"
            and meta_earlier.get("status") == "active"
            and bool(meta_now.get("delivery"))
            and bool(meta_now.get("symbol"))
            and meta_now.get("delivery") == meta_earlier.get("delivery")
            and meta_now.get("symbol") == meta_earlier.get("symbol")
        )

    path = ANNOTATIONS if path is None else path
    if lookback_seconds < 0 or lookback_seconds > 86400:
        raise ValueError("lookback_seconds must be between 0 and 86400")
    items = list_annotations(path, product=product, tag=tag)
    if not items:
        raise ValueError(f"No annotations found for tag {tag!r}")
    # Union of explicit columns or columns stored on the annotations.
    if columns:
        feature_names = list(dict.fromkeys(c for c in columns if c))
    else:
        seen = [c for item in items for c in item.get("columns", [])]
        feature_names = list(dict.fromkeys(seen)) or list(DEFAULT_COMPARE_COLUMNS)

    examples = []
    discrete_names: set[str] = set()
    pin_mismatches = 0
    for item in items:
        prod = item["product"]
        saved_pins = item.get("pins") or {}
        if pins is not None:
            eval_pins = _pick_pins(root, prod, pins)
        else:
            eval_pins = _pick_pins(root, prod, saved_pins or None)
        dataset = Dataset(root, prod, eval_pins)
        valid_cols = [c for c in feature_names if c in dataset.spec["features"]]
        if pins is not None:
            saved_relevant = _subset_pins(saved_pins, prod, valid_cols)
            eval_relevant = _subset_pins(eval_pins, prod, valid_cols)
            if saved_relevant != eval_relevant:
                pin_mismatches += 1
        for c in valid_cols:
            if second_summary.is_discrete_feature(c, dataset.spec["features"][c].get("unit")):
                discrete_names.add(c)
        pt = _read_single_point(
            dataset, int(item["at"]), valid_cols, item.get("candle", "1m"), include_raw=True
        )
        values = dict(pt["values"]) if pt else {}
        raw_values = dict(pt["raw_values"]) if pt else {}
        base_eligible = bool(pt["base_eligible"]) if pt else False
        deltas = {}
        if pt and lookback_seconds > 0 and pt.get("delivery") and pt.get("symbol"):
            earlier = _read_single_point(
                dataset,
                int(item["at"]) - lookback_seconds,
                valid_cols,
                item.get("candle", "1m"),
                include_raw=True,
            )
            # Never compute deltas across a delivery roll or unassigned contract boundary.
            if (
                earlier
                and earlier.get("delivery") == pt["delivery"]
                and earlier.get("symbol") == pt["symbol"]
            ):
                peer_ok: dict[str, bool] = {}
                for c in valid_cols:
                    if c.startswith("peer_"):
                        parts = c.split("_", 2)
                        peer = parts[1] if len(parts) == 3 else ""
                        if not peer:
                            continue
                        if peer not in peer_ok:
                            peer_ok[peer] = _peer_same_contract(
                                dataset, peer, int(pt["t"]), int(earlier["t"])
                            )
                        if not peer_ok[peer]:
                            continue
                    now_v, old_v = raw_values.get(c), earlier["raw_values"].get(c)
                    if now_v is not None and old_v is not None:
                        deltas[c] = round(now_v - old_v, 6)
        examples.append(
            dict(
                id=item["id"],
                product=prod,
                polarity=item["polarity"],
                at=item["at"],
                at_utc=item["at_utc"],
                symbol=pt["symbol"] if pt else item.get("symbol"),
                eligible=base_eligible,
                saved_pins=saved_pins,
                note=item.get("note", ""),
                explorer_url=item.get("explorer_url"),
                values=values,
                raw_values=raw_values,
                deltas=deltas,
            )
        )

    summary = second_summary.generalize_examples(
        examples, feature_names, discrete_names=discrete_names
    )
    public_examples = [{k: v for k, v in ex.items() if k != "raw_values"} for ex in examples]
    report = dict(
        tag=tag,
        product=product,
        lookback_seconds=lookback_seconds,
        columns=feature_names,
        evaluated_pins=(_subset_pins(pins, product, feature_names) if pins and product else pins),
        pin_mismatches=pin_mismatches,
        **summary,
        examples=public_examples,
    )
    report["markdown"] = format_comparison_markdown(report)
    return report


def format_comparison_markdown(report: dict) -> str:
    """Format a cross-example generalization summary for an AI agent."""
    c = report["counts"]
    lines = [
        f"## Pattern Comparison · `{report['tag']}`",
        (
            f"- **Tagged examples:** {c['total']} total (`{c['positive']}` positive, "
            f"`{c['negative']}` negative look-alikes, `{c['note']}` notes)"
        ),
    ]
    if report.get("evaluated_pins"):
        pins_str = json.dumps(report["evaluated_pins"], separators=(",", ":"), sort_keys=True)
        lines.append(f"- **Evaluated pins:** `{pins_str}`")
    if report.get("pin_mismatches"):
        lines.append(
            f"- **Dataset revision note:** Evaluated on the current chart pins "
            f"(`{report['pin_mismatches']}` example(s) were saved under different pins)."
        )
    if report.get("candidate_condition"):
        lines.append(f"- **Suggested candidate condition:** `{report['candidate_condition']}`")
        cov = report.get("candidate_coverage")
        if cov:
            pos_part = (
                f"`{cov['positive_matched']}/{cov['positive_defined']}` evaluable positive matched "
                f"(`{cov['positive_missing']}` missing, `{cov['positive_ineligible']}` ineligible)"
            )
            neg_part = (
                f", `{cov['negative_matched']}/{cov['negative_defined']}` evaluable negative "
                f"matched (`{cov['negative_missing']}` missing, "
                f"`{cov['negative_ineligible']}` ineligible)"
                if cov.get("negative_total")
                else ""
            )
            lines.append(f"- **Candidate coverage on tagged examples:** {pos_part}{neg_part}")
    lines.append("")
    lines.append(
        "| Input | Pos median (p25..p75) | Neg median (p25..p75) "
        "| Separation | Suggested clause (coverage) |"
    )
    lines.append("| --- | --- | --- | ---: | --- |")
    for feat in report["features"]:
        pos = feat["positive"]
        neg = feat["negative"]
        pos_str = (
            f"`{_fmt_num(pos['median'])}` "
            f"(`{_fmt_num(pos['p25'])}`..`{_fmt_num(pos['p75'])}`, n={pos['count']})"
            if pos.get("count")
            else "—"
        )
        neg_str = (
            f"`{_fmt_num(neg['median'])}` "
            f"(`{_fmt_num(neg['p25'])}`..`{_fmt_num(neg['p75'])}`, n={neg['count']})"
            if neg.get("count")
            else "—"
        )
        sep_str = f"`{feat['separation']:+.2f}`" if feat["separation"] is not None else "—"
        clause = f"`{feat['suggested_clause']}`" if feat.get("suggested_clause") else ""
        cc = feat.get("clause_coverage")
        if clause and cc:
            neg_bit = (
                f", {cc['negative_matched']}/{cc['negative_defined']} neg"
                if cc.get("negative_total")
                else ""
            )
            clause += f" ({cc['positive_matched']}/{cc['positive_defined']} pos{neg_bit})"
        lines.append(f"| `{feat['name']}` | {pos_str} | {neg_str} | {sep_str} | {clause} |")
    lines.append("")
    lines.append("### Tagged Instances")
    for ex in report["examples"]:
        note = f" — {ex['note']}" if ex.get("note") else ""
        sym = ex.get("symbol") or "—"
        lines.append(f"- `[{ex['polarity']}]` `{ex['product']}` `{ex['at_utc']}` ({sym}){note}")
    return "\n".join(lines) + "\n"
