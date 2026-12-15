"""One pinned decision reader shared by charts, research samples and strategy replay."""

import json
import re
from bisect import bisect_left
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
from itertools import pairwise
from pathlib import Path

import numpy as np
from strategy_core import calendar_features, conditions, second_summary
from strategy_core import reference_calendar as rc
from strategy_core.market import PX, SECOND

from .decision_view import session_clock
from .feature_archive import fingerprint
from .second_archive import EXACT_INT64_COLUMNS, FORMAT, MATRIX_COLUMNS, STORE, calendar_intervals
from .session_pilot import digest

LEVELS = (1, 5, 15, 30, 60, 300, 900, 3600, 14400, 86400)


def revisions(root):
    return {p.parent.name: p.read_text() for p in sorted(root.glob("*/current"))}


@lru_cache(maxsize=64)
def _manifest_cached(path, identity, product, revision):
    del identity
    data = json.loads(path.read_text())
    if data["format"] != FORMAT or data["product"] != product or fingerprint(data) != revision:
        raise ValueError("Invalid decision dataset")
    return data


def manifest(root, product, revision):
    if not re.fullmatch(r"[A-Z0-9]{1,8}", product) or not re.fullmatch(r"[a-f0-9]{64}", revision):
        raise ValueError("Invalid product or revision")
    path = Path(root) / product / (revision + ".json")
    st = path.stat()
    return _manifest_cached(
        path, (st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size), product, revision
    )


@lru_cache(maxsize=1024)
def _verified(path, identity, expected):
    if digest(path) != expected:
        raise ValueError("Modified decision rows")


def columns(root, product, meta, names):
    rows_format = meta.get("rows_format", "npz")
    if rows_format == "parquet":
        import pyarrow as pa
        import pyarrow.parquet as pq

        path = root / product / meta["id"] / "rows.parquet"
        stat = path.stat()
        _verified(
            path, (stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size), meta["rows_sha"]
        )
        requested = list(dict.fromkeys(names))
        if not requested:
            return {}
        pq_cols = []
        for k in requested:
            if k in MATRIX_COLUMNS:
                pq_cols.extend(f"{k}_{j}" for j in range(6))
            else:
                pq_cols.append(k)
        table = pq.read_table(path, columns=pq_cols)
        out = {}
        for k in requested:
            if k in MATRIX_COLUMNS:
                out[k] = np.column_stack(
                    [
                        table.column(f"{k}_{j}")
                        .to_numpy(zero_copy_only=False)
                        .astype(np.int64, copy=False)
                        for j in range(6)
                    ]
                )
            else:
                col = table.column(k)
                dtype = (
                    np.int64
                    if k in EXACT_INT64_COLUMNS or pa.types.is_integer(col.type)
                    else np.float64
                )
                out[k] = col.to_numpy(zero_copy_only=False).astype(dtype, copy=False)
        return out
    if rows_format != "npz":
        raise ValueError(f"Unsupported decision rows format: {rows_format!r}")
    path = root / product / meta["id"] / "rows.npz"
    stat = path.stat()
    _verified(
        path, (stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size), meta["rows_sha"]
    )
    with np.load(path, allow_pickle=False) as saved:
        return {k: saved[k] for k in names}


def pivot_records(root, product, meta, names):
    path = root / product / meta["id"] / "pivots.npz"
    if not path.is_file():
        raise ValueError("Missing decision pivots")
    stat = path.stat()
    _verified(
        path, (stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size), meta["pivots_sha"]
    )
    with np.load(path, allow_pickle=False) as saved:
        missing = [k for k in names if k not in saved]
        if missing:
            raise ValueError(f"Missing pivot records: {sorted(missing)}")
        return {k: saved[k] for k in names}


# The volatility denominator used by daily price features needs two completed closes.
SESSION_HISTORY = {
    "volume_prior_20": ("volumes", 20),
    "mom_d20": ("daily_bars", 20),
    "mom_d5": ("daily_bars", 5),
    **{key: ("daily_bars", 2) for key in ("mom_d1", "prev_high", "prev_low", "from_open")},
}


@lru_cache(maxsize=1024)
def nearby_sessions(product, day):
    center = date.fromisoformat(day)
    margin = timedelta(days=90)
    return tuple(
        dict.fromkeys(
            s.trade_date.isoformat() for s in rc.segments(product, center - margin, center + margin)
        )
    )


@dataclass
class DecisionRows:
    ends: np.ndarray
    raw: np.ndarray
    values: dict
    meta: dict
    eligible: np.ndarray

    def ready(self, required):
        mask = self.eligible.copy()
        for name in required:
            mask &= np.isfinite(self.values[name])
        return mask

    def evaluate(self, clauses, rows=None):
        """Evaluate condition clauses with full-series eligibility masking."""
        return conditions.evaluate(
            clauses, self.values.__getitem__, rows=rows, eligible=self.eligible
        )


class Dataset:
    def __init__(self, root, product, pins):
        self.root = Path(root)
        self.product = product
        self.pins = dict(pins)
        self.spec = manifest(self.root, product, self.pins[product])
        dates = sorted(self.spec["days"])
        self._previous_day = {d: prev for prev, d in pairwise(dates)}

    def day(self, day, required):
        unknown = set(required) - self.spec["features"].keys()
        if unknown:
            raise ValueError(f"Unknown inputs: {sorted(unknown)}")
        meta = self.spec["days"][day]
        segments = meta["segments"]
        ends = session_clock(
            dict(intervals=segments, scheduled_seconds=sum((b - a) // SECOND for a, b in segments))
        )
        names = set(required)
        peers = [k for k in names if k.startswith("peer_")]
        clocks = [
            k
            for k in names
            if "." in k or k in ("open_since", "open_until", "close_since", "close_until")
        ]
        native = names.difference(peers, clocks)
        if meta["symbol"]:
            values = columns(self.root, self.product, meta, ["raw", *native])
            raw = values.pop("raw")
        else:
            values = {k: np.full(len(ends), np.nan) for k in native}
            raw = np.zeros((len(ends), 6), np.int64)
            raw[:, 5] = 1
        if clocks:
            if self.spec["edition"] != calendar_edition():
                raise ValueError("Rebuild to use the current reference calendar")
            if any(self.spec["code"].get(name) != sha for name, sha in calendar_code().items()):
                raise ValueError("Rebuild to use the current calendar calculations")
            events = {k.split(".")[0] for k in clocks if "." in k}
            bounds = {}
            tables = {"segments": calendar_intervals(self.product)}
            for event in events:
                bounds[event], tables[event] = calendar_features.event_table(event)
            result = calendar_features.evaluate(ends, tables, bounds, events)
            values.update({k: result[k] for k in clocks})
        peer_inputs = {}
        for name in peers:
            _, peer, key = name.split("_", 2)
            peer_inputs.setdefault(peer, {})[name] = key
            values[name] = np.full(len(ends), np.nan)
        for peer, keys in peer_inputs.items():
            if peer not in self.pins:
                continue
            other = Dataset(self.root, peer, self.pins)
            for other_day, session in other.spec["days"].items():
                intervals = session["segments"]
                if (
                    intervals[0][0] >= ends[-1]
                    or intervals[-1][1] < ends[0]
                    or session["status"] != "active"
                ):
                    continue
                record = other.day(other_day, keys.values())
                at = record.ends[record.eligible]
                indices = ends.searchsorted(at)
                hit = (indices < len(ends)) & (at == ends[indices.clip(max=len(ends) - 1)])
                for name, key in keys.items():
                    aligned = record.values[key][record.eligible][hit]
                    values[name][indices[hit]] = np.where(np.isfinite(aligned), aligned, np.nan)
        return DecisionRows(
            ends, raw, values, meta, (raw[:, 5] == 0) & (meta["status"] == "active")
        )

    def session_warmup(self, day, required):
        """Explain prior-session dependencies from pinned warmup counts or legacy checkpoints."""
        keys = set(required).intersection(SESSION_HISTORY)
        meta = self.spec["days"][day]
        if not keys or not meta["delivery"]:
            return {}
        delivery = meta["delivery"]
        prev_map = getattr(self, "_previous_day", None)
        if prev_map is not None:
            prev_day = prev_map.get(day)
            previous = self.spec["days"][prev_day] if prev_day is not None else None
        else:
            dates = sorted(self.spec["days"])
            index = bisect_left(dates, day)
            previous = self.spec["days"][dates[index - 1]] if index else None
        counts = {"daily_bars": 0, "volumes": 0}
        if previous and previous["tick"] == meta["tick"] and delivery in previous["warmed"]:
            warmup_map = previous.get("warmup_counts")
            if isinstance(warmup_map, dict) and delivery in warmup_map:
                entry = warmup_map[delivery]
                for name in {SESSION_HISTORY[k][0] for k in keys}:
                    counts[name] = int(entry[name])
            else:
                if not previous.get("state_sha"):
                    raise ValueError(
                        f"Missing warmup counts and state checkpoint for {previous['id']}"
                    )
                path = self.root / self.product / previous["id"] / "state.npz"
                stat = path.stat()
                _verified(
                    path,
                    (stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size),
                    previous["state_sha"],
                )
                with np.load(path, allow_pickle=False) as checkpoint:
                    for name in {SESSION_HISTORY[k][0] for k in keys}:
                        counts[name] = len(checkpoint[f"{delivery}/{name}"])
        # Calendar dates are conditional history bounds. Never inspect future coverage or selection.
        sessions = (
            nearby_sessions(self.product, day) if self.spec["edition"] == calendar_edition() else ()
        )
        today = bisect_left(sessions, day)
        dated = today < len(sessions) and sessions[today] == day
        result = {}
        for key in sorted(keys):
            name, total = SESSION_HISTORY[key]
            available = min(total, counts[name])
            earliest = today + total - available
            result[key] = {
                "available": available,
                "required": total,
                "history_from": sessions[today - total] if dated and today >= total else None,
                "earliest": sessions[earliest] if dated and earliest < len(sessions) else None,
            }
        return result

    def window(self, start, end, step, required, candle="display", where=None):
        if candle not in ("display", "1m", "1h"):
            raise ValueError("Choose display, 1m, or 1h candles")
        if step not in LEVELS or end <= start or len(required) > 24:
            raise ValueError("Invalid chart range, resolution, or input count")
        clauses = conditions.parse(where) if where and str(where).strip() else None
        fetch = list(dict.fromkeys([*required, *(conditions.names(clauses) if clauses else ())]))
        blocks = []
        count = 0
        for day, meta in self.spec["days"].items():
            if meta["segments"][0][0] >= end * SECOND or meta["segments"][-1][1] <= start * SECOND:
                continue
            record = self.day(day, fetch)
            warmup = self.session_warmup(day, required)
            cond_match = cond_defined = None
            if clauses is not None:
                m_arr, d_arr = record.evaluate(clauses)
                cond_match = record.eligible & m_arr
                cond_defined = record.eligible & d_arr
            rolling = None
            if candle != "display" and meta["symbol"]:
                key = "candle_" + candle
                rolling = columns(self.root, self.product, meta, [key])[key]
            for lo, hi in meta["segments"]:
                # Each display bucket ends at a known decision. Split at every segment and roll.
                first = lo // SECOND
                last = hi // SECOND
                earliest = max(1, (start - first) // step + 1)
                edges = np.arange(first + earliest * step, min(end, last) + 1, step, dtype=np.int64)
                if start < last <= end and (not len(edges) or edges[-1] != last):
                    edges = np.r_[edges, last]
                if not len(edges):
                    continue
                count += len(edges)
                if count > 6000:
                    raise ValueError("Zoom in or choose a coarser resolution")
                at = record.ends.searchsorted(edges * SECOND)
                starts = first + ((edges - first - 1) // step) * step
                begin = record.ends.searchsorted(starts * SECOND, side="right")
                raw = record.raw
                bars = []
                matches = [] if clauses is not None else None
                for a, b in zip(begin, at, strict=True):
                    if matches is not None:
                        denom = int(cond_defined[a : b + 1].sum())
                        matches.append(
                            round(int(cond_match[a : b + 1].sum()) / denom, 6) if denom else None
                        )
                    if rolling is not None:
                        bar = rolling[b]
                        bars.append((bar[:4] / PX).tolist() if bar[5] == 0 else [None] * 4)
                        continue
                    part = raw[a : b + 1]
                    printed = part[(part[:, 4] > 0) & (part[:, 5] == 0)]
                    bars.append(
                        [
                            float(printed[0, 0] / PX),
                            float(printed[:, 1].max() / PX),
                            float(printed[:, 2].min() / PX),
                            float(printed[-1, 3] / PX),
                        ]
                        if len(printed)
                        else [None] * 4
                    )
                block = dict(
                    day=day,
                    symbol=meta["symbol"],
                    status=meta["status"],
                    reason=meta.get("reason"),
                    session_warmup=warmup,
                    previous=meta["previous"],
                    start=starts.tolist(),
                    t=edges.tolist(),
                    ohlc=bars,
                    eligible=record.ready(required)[at].tolist(),
                    coverage=(record.raw[at, 5] == 0).tolist(),
                    columns={
                        k: [float(x) if np.isfinite(x) else None for x in record.values[k][at]]
                        for k in required
                    },
                )
                if matches is not None:
                    block["match"] = matches
                blocks.append(block)
        out = dict(blocks=blocks, pins=self.pins)
        if clauses is not None:
            out["condition"] = conditions.text(clauses)
        return out

    def pivots(self, start, end, frame, series="price", limit=600, *, keep="head"):
        if end <= start:
            raise ValueError("Invalid pivot range")
        if frame not in (1, 15, 60):
            raise ValueError("Choose frame 1, 15, or 60")
        if series not in ("price", "rsi"):
            raise ValueError("Choose price or rsi series")
        if limit < 1:
            raise ValueError("Invalid pivot limit")
        if keep not in ("head", "tail"):
            raise ValueError("Choose keep 'head' or 'tail'")
        start_ns = int(start) * SECOND
        end_ns = int(end) * SECOND
        keys = (f"{series}_high_{frame}", f"{series}_low_{frame}")
        items = []
        total = 0
        overlapping = 0
        available_days = 0

        def _pivot_key(pivot):
            return (pivot["confirmed_t"], pivot["extreme_t"], pivot["side"])

        for day, meta in sorted(self.spec["days"].items()):
            if meta["segments"][0][0] >= end_ns or meta["segments"][-1][1] <= start_ns:
                continue
            overlapping += 1
            if "pivots_sha" not in meta:
                continue
            loaded = pivot_records(self.root, self.product, meta, keys)
            available_days += 1
            if not meta.get("symbol"):
                continue
            cutoff_t = items[-1]["confirmed_t"] if keep == "head" and len(items) >= limit else None
            added = False
            for side, key in (("high", keys[0]), ("low", keys[1])):
                recs = loaded.get(key)
                if recs is None or len(recs) == 0:
                    continue
                mask = (
                    (recs["asof_ns"] >= 0)
                    & (recs["confirmed_ns"] > start_ns)
                    & (recs["confirmed_ns"] <= end_ns)
                )
                matched = recs[mask]
                if len(matched) == 0:
                    continue
                total += len(matched)
                if cutoff_t is not None:
                    matched = matched[(matched["confirmed_ns"] // SECOND) <= cutoff_t]
                    if len(matched) == 0:
                        continue
                if len(matched) > limit:
                    order = np.lexsort((matched["extreme_ns"], matched["confirmed_ns"]))
                    order = order[:limit] if keep == "head" else order[-limit:]
                    matched = matched[order]
                for rec in matched:
                    cls_val = int(rec["classification"])
                    level = float(rec["level"])
                    threshold = float(rec["threshold"])
                    items.append(
                        dict(
                            side=side,
                            day=day,
                            symbol=meta["symbol"],
                            extreme_t=int(rec["extreme_ns"] // SECOND),
                            confirmed_t=int(rec["confirmed_ns"] // SECOND),
                            level=level if np.isfinite(level) else None,
                            threshold=threshold if np.isfinite(threshold) else None,
                            classification=None if cls_val == 2 else cls_val,
                        )
                    )
                    added = True
            if added:
                items.sort(key=_pivot_key)
                if len(items) > limit:
                    if keep == "head":
                        del items[limit:]
                    else:
                        del items[:-limit]
        available = (
            available_days > 0
            if overlapping > 0
            else any("pivots_sha" in m for m in self.spec["days"].values())
        )
        return dict(
            product=self.product,
            frame=int(frame),
            series=series,
            start=int(start),
            end=int(end),
            available=available,
            total=total,
            truncated=total > limit,
            pivots=items,
            pins=self.pins,
        )


@lru_cache(maxsize=1)
def calendar_edition():
    return rc.edition()


@lru_cache(maxsize=1)
def calendar_code():
    return {
        Path(module.__file__).name: digest(Path(module.__file__))
        for module in (calendar_features, rc)
    }


def route(
    action, query, root=None, *, method="GET", body=None, annotations_path=None, runs_root=None
):
    from . import chart_overlays, second_inspect, second_runs

    root = STORE if root is None else Path(root)
    ann_path = annotations_path or second_inspect.ANNOTATIONS
    if action == "annotations":
        if method == "GET":
            return dict(
                annotations=second_inspect.list_annotations(
                    ann_path,
                    product=query.get("product", [None])[0],
                    tag=query.get("tag", [None])[0],
                )
            )
        if method == "POST":
            return second_inspect.save_annotation(body, path=ann_path, root=root)
        if method == "DELETE":
            return second_inspect.delete_annotation(query["id"][0], path=ann_path)
        raise FileNotFoundError("Unknown decision route")
    if action == "annotations/compare" and method == "GET":
        cols = list(dict.fromkeys(filter(None, query.get("columns", [""])[0].split(","))))
        cmp_pins = json.loads(query["pins"][0]) if "pins" in query else None
        return second_inspect.compare_annotations(
            root,
            query["tag"][0],
            path=ann_path,
            product=query.get("product", [None])[0],
            columns=cols or None,
            pins=cmp_pins,
            lookback_seconds=int(query.get("lookback", ["300"])[0]),
        )
    if method != "GET":
        raise FileNotFoundError("Unknown decision route")
    if action == "runs":
        return second_runs.list_runs(
            runs_root if runs_root is not None else second_runs.RUNS,
            query["product"][0],
            store_root=root,
        )
    if action == "trades":
        start_raw = query.get("start", [""])[0]
        end_raw = query.get("end", [""])[0]
        meta_raw = query.get("meta", [""])[0]
        if meta_raw not in ("", "0", "1"):
            raise ValueError("Invalid meta flag")
        return second_runs.load_trades(
            runs_root if runs_root is not None else second_runs.RUNS,
            query["run"][0],
            start=int(start_raw) if start_raw else None,
            end=int(end_raw) if end_raw else None,
            limit=min(5000, max(1, int(query.get("limit", ["500"])[0]))),
            include_trades=meta_raw != "1",
            include_summary=meta_raw != "0",
            store_root=root,
        )
    pins = json.loads(query["pins"][0]) if "pins" in query else revisions(root)
    if action == "catalog":
        return dict(pins=pins, products=sorted(pins))
    product = query["product"][0]
    dataset = Dataset(root, product, pins)
    if action == "opportunities":
        from . import opportunity_chart

        return opportunity_chart.window(
            dataset,
            int(query["start"][0]),
            int(query["end"][0]),
            run=query.get("run", [None])[0],
            every=query.get("every", ["0"])[0] == "1",
        )
    if action == "timeline":
        return dict(
            pins=pins,
            features={
                k: {**spec, "discrete": second_summary.is_discrete_feature(k, spec.get("unit"))}
                for k, spec in dataset.spec["features"].items()
            },
            sessions=[
                {k: meta[k] for k in ("day", "symbol", "previous", "status", "pending")}
                | {"segments": [[a // SECOND, b // SECOND] for a, b in meta["segments"]]}
                for meta in dataset.spec["days"].values()
            ],
        )
    if action == "warmup":
        return dataset.session_warmup(query["day"][0], SESSION_HISTORY)
    if action == "events":
        if dataset.spec["edition"] != calendar_edition():
            raise ValueError("Rebuild to use the current reference calendar")
        start, end = int(query["start"][0]), int(query["end"][0])
        limit = min(chart_overlays.EVENT_LIMIT, int(query.get("limit", ["200"])[0]))
        return chart_overlays.events(product, start, end, limit)
    if action == "pivots":
        from . import second_pivots

        sens_raw = query.get("sensitivity", [None])[0]
        sensitivity = float(sens_raw) if sens_raw not in (None, "") else 1.0
        return second_pivots.window_pivots(
            dataset,
            int(query["start"][0]),
            int(query["end"][0]),
            frame=int(query.get("frame", ["15"])[0]),
            series=query.get("series", ["price"])[0],
            sensitivity=sensitivity,
            limit=min(5000, max(1, int(query.get("limit", ["600"])[0]))),
        )
    if action == "point":
        cols = list(dict.fromkeys(filter(None, query.get("columns", [""])[0].split(","))))
        return dict(
            point=second_inspect.read_point(
                root,
                product,
                second_inspect.parse_utc(query["at"][0]),
                cols,
                candle=query.get("candle", ["1m"])[0],
                pins=pins,
                where=query.get("where", [None])[0],
                snap=query.get("snap", ["none"])[0],
            )
        )
    if action == "find":
        return second_inspect.find_condition(
            root,
            product,
            query["where"][0],
            pins=pins,
            start_day=query.get("start_day", [None])[0],
            end_day=query.get("end_day", [None])[0],
            after=int(query["after"][0]) if "after" in query else None,
            before=int(query["before"][0]) if "before" in query else None,
            limit=int(query.get("limit", ["50"])[0]),
            origin=query.get("origin", [""])[0],
            step_only=query.get("step_only", ["0"])[0] in ("1", "true", "yes"),
        )
    if action == "inspect":
        cols = list(dict.fromkeys(filter(None, query.get("columns", [""])[0].split(","))))
        step_raw = query.get("step", [None])[0]
        at_raw = query.get("at", [None])[0]
        pv_raw = query.get("pv", [None])[0]
        pvs_raw = query.get("pvs", [None])[0]
        dpv_raw = query.get("dpv", [None])[0]
        run_raw = query.get("run", [None])[0]
        report = second_inspect.inspect_window(
            root,
            product,
            second_inspect.parse_utc(query["start"][0]),
            second_inspect.parse_utc(query["end"][0]),
            cols,
            at=second_inspect.parse_utc(at_raw) if at_raw else None,
            step=int(step_raw) if step_raw and int(step_raw) > 0 else None,
            candle=query.get("candle", ["1m"])[0],
            pins=pins,
            where=query.get("where", [None])[0],
            pivots=pv_raw,
            pivot_sensitivity=pvs_raw,
            derived_pivots=dpv_raw,
            run=run_raw,
            include_series=query.get("series", ["0"])[0] in ("1", "true", "yes"),
            max_rows=min(300, max(1, int(query.get("max_rows", ["120"])[0]))),
            origin=query.get("origin", [""])[0],
        )
        note = query.get("note", [None])[0]
        report["markdown"] = second_inspect.format_inspect_markdown(report, note=note)
        return report
    if action == "window":
        return dataset.window(
            int(query["start"][0]),
            int(query["end"][0]),
            int(query["step"][0]),
            list(dict.fromkeys(filter(None, query.get("columns", [""])[0].split(",")))),
            query.get("candle", ["display"])[0],
            where=query.get("where", [None])[0],
        )
    raise FileNotFoundError("Unknown decision route")
