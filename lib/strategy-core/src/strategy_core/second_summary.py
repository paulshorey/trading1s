"""Pure numerical summaries and cross-example generalization for one-second inspection."""

from __future__ import annotations

import math

import numpy as np

from . import conditions
from .features import Unit
from .market import PX

_DISCRETE_PREFIXES = (
    "price_high_class_",
    "price_low_class_",
    "rsi_high_class_",
    "rsi_low_class_",
    "price_trend_",
    "rsi_trend_",
    "high_agreement_",
    "low_agreement_",
    "consolidating_",
    "opposing_breach_",
    "trend_invalidated_",
    "close_above_high_",
    "close_below_low_",
    "volume_confirmed_direction_",
)


def is_discrete_feature(name: str, unit: str | Unit | None = None) -> bool:
    """Return True for binary flags, ternary classifications, trends and agreements."""
    if unit == Unit.FLAG or unit == str(Unit.FLAG):
        return True
    return name.startswith(_DISCRETE_PREFIXES) or name.endswith(".approximate")


def _clean(value: float | np.floating) -> float | None:
    val = float(value)
    return val if np.isfinite(val) else None


class PriceAccumulator:
    """Streaming exact 1-second raw OHLCV reducer for a single delivery."""

    def __init__(self, tick: int = 0) -> None:
        self.scheduled_seconds = 0
        self.covered_seconds = 0
        self.printed_seconds = 0
        self.volume = 0
        self.open_raw: int | None = None
        self.open_t: int | None = None
        self.close_raw: int | None = None
        self.close_t: int | None = None
        self.high_raw: int | None = None
        self.high_t: int | None = None
        self.low_raw: int | None = None
        self.low_t: int | None = None
        self._ticks: set[int] = {int(tick)} if tick > 0 else set()

    def add(self, ends_s: np.ndarray, raw: np.ndarray, tick: int = 0) -> None:
        ends = np.asarray(ends_s, np.int64)
        bars = np.asarray(raw, np.int64)
        n = len(ends)
        if n == 0:
            return
        if tick > 0:
            self._ticks.add(int(tick))
        self.scheduled_seconds += n
        covered = bars[:, 5] == 0
        self.covered_seconds += int(covered.sum())
        self.volume += int(bars[covered, 4].sum())
        idx = np.flatnonzero(covered & (bars[:, 4] > 0))
        if len(idx) == 0:
            return
        self.printed_seconds += len(idx)
        first_i, last_i = int(idx[0]), int(idx[-1])
        if self.open_raw is None:
            self.open_raw = int(bars[first_i, 0])
            self.open_t = int(ends[first_i])
        self.close_raw = int(bars[last_i, 3])
        self.close_t = int(ends[last_i])
        hi_pos = int(idx[int(np.argmax(bars[idx, 1]))])
        hi_val = int(bars[hi_pos, 1])
        if self.high_raw is None or hi_val > self.high_raw:
            self.high_raw = hi_val
            self.high_t = int(ends[hi_pos])
        lo_pos = int(idx[int(np.argmin(bars[idx, 2]))])
        lo_val = int(bars[lo_pos, 2])
        if self.low_raw is None or lo_val < self.low_raw:
            self.low_raw = lo_val
            self.low_t = int(ends[lo_pos])

    def finalize(self) -> dict:
        tick = next(iter(self._ticks)) if len(self._ticks) == 1 else 0
        tick_size = (tick / PX) if tick > 0 else None
        if self.scheduled_seconds == 0 or self.open_raw is None:
            return dict(
                scheduled_seconds=self.scheduled_seconds,
                covered_seconds=self.covered_seconds,
                printed_seconds=0,
                activity_share=0.0 if self.scheduled_seconds else None,
                volume=self.volume,
                tick_size=tick_size,
                open=None,
                high=None,
                low=None,
                close=None,
                open_t=None,
                high_t=None,
                low_t=None,
                close_t=None,
                net_change=None,
                net_ticks=None,
                range_price=None,
                range_ticks=None,
            )
        assert (
            self.high_raw is not None
            and self.low_raw is not None
            and self.close_raw is not None
            and self.open_t is not None
            and self.high_t is not None
            and self.low_t is not None
            and self.close_t is not None
        )
        return dict(
            scheduled_seconds=self.scheduled_seconds,
            covered_seconds=self.covered_seconds,
            printed_seconds=self.printed_seconds,
            activity_share=round(self.printed_seconds / self.scheduled_seconds, 6),
            volume=self.volume,
            tick_size=tick_size,
            open=self.open_raw / PX,
            high=self.high_raw / PX,
            low=self.low_raw / PX,
            close=self.close_raw / PX,
            open_t=self.open_t,
            high_t=self.high_t,
            low_t=self.low_t,
            close_t=self.close_t,
            net_change=(self.close_raw - self.open_raw) / PX,
            net_ticks=round((self.close_raw - self.open_raw) / tick, 4) if tick > 0 else None,
            range_price=(self.high_raw - self.low_raw) / PX,
            range_ticks=round((self.high_raw - self.low_raw) / tick, 4) if tick > 0 else None,
        )


def summarize_price(ends_s: np.ndarray, raw: np.ndarray, tick: int) -> dict:
    """Summarize raw 1-second OHLCV bars over a window without losing intra-bucket extremes."""
    acc = PriceAccumulator(tick)
    acc.add(ends_s, raw, tick)
    return acc.finalize()


def _turning_points(
    times: np.ndarray, values: np.ndarray, *, min_reversal_share: float = 0.2, max_points: int = 8
) -> list[dict]:
    """Identify prominent alternating local highs and lows in a continuous series."""
    if len(values) < 3:
        return []
    span = float(values.max() - values.min())
    if not np.isfinite(span) or span <= 0:
        return []
    threshold = span * min_reversal_share
    points: list[tuple[str, int, float]] = []
    direction = 0  # +1 tracking high, -1 tracking low, 0 undecided
    ext_i = 0
    ext_v = float(values[0])
    lo_i = hi_i = 0
    lo_v = hi_v = float(values[0])
    for i in range(1, len(values)):
        v = float(values[i])
        if direction == 0:
            if v < lo_v:
                lo_i, lo_v = i, v
            if v > hi_v:
                hi_i, hi_v = i, v
            if hi_v - v >= threshold and hi_i < i:
                points.append(("high", hi_i, hi_v))
                direction = -1
                ext_i, ext_v = i, v
            elif v - lo_v >= threshold and lo_i < i:
                points.append(("low", lo_i, lo_v))
                direction = 1
                ext_i, ext_v = i, v
        elif direction == 1:
            if v >= ext_v:
                ext_i, ext_v = i, v
            elif ext_v - v >= threshold:
                points.append(("high", ext_i, ext_v))
                direction = -1
                ext_i, ext_v = i, v
        else:
            if v <= ext_v:
                ext_i, ext_v = i, v
            elif v - ext_v >= threshold:
                points.append(("low", ext_i, ext_v))
                direction = 1
                ext_i, ext_v = i, v
    if direction != 0:
        points.append(("high" if direction == 1 else "low", ext_i, ext_v))
    if len(points) > max_points:
        points = points[-max_points:]
    out = []
    last_by_kind: dict[str, float] = {}
    for kind, i, val in points:
        prev = last_by_kind.get(kind)
        rel = None
        if prev is not None:
            if val > prev:
                rel = "higher_" + kind
            elif val < prev:
                rel = "lower_" + kind
            else:
                rel = "equal_" + kind
        last_by_kind[kind] = val
        out.append(dict(kind=kind, relation=rel, t=int(times[i]), value=round(val, 6)))
    return out


def summarize_series(
    ends_s: np.ndarray,
    values: np.ndarray,
    *,
    discrete: bool = False,
    max_transitions: int = 32,
) -> dict:
    """Summarize one feature array over a window: stats, turning points, or state transitions."""
    ends = np.asarray(ends_s, np.int64)
    arr = np.asarray(values, np.float64)
    count = len(arr)
    finite = np.isfinite(arr)
    valid = int(finite.sum())
    missing = count - valid
    base = dict(
        count=count,
        valid=valid,
        missing=missing,
        missing_share=round(missing / count, 6) if count else None,
        discrete=discrete,
    )
    if valid == 0:
        return base
    v_idx = np.flatnonzero(finite)
    v_vals = arr[v_idx]
    v_times = ends[v_idx]
    min_pos = int(np.argmin(v_vals))
    max_pos = int(np.argmax(v_vals))
    first_val = float(v_vals[0])
    last_val = float(v_vals[-1])
    slope_per_min = None
    if valid >= 2 and v_times[-1] > v_times[0]:
        x = (v_times - v_times[0]).astype(np.float64) / 60.0
        xc = x - x.mean()
        denom = float(xc @ xc)
        if denom > 0:
            slope_per_min = _clean(float((xc @ (v_vals - v_vals.mean())) / denom))
    summary = {
        **base,
        "first": round(first_val, 6),
        "first_t": int(v_times[0]),
        "last": round(last_val, 6),
        "last_t": int(v_times[-1]),
        "delta": round(last_val - first_val, 6),
        "min": round(float(v_vals[min_pos]), 6),
        "min_t": int(v_times[min_pos]),
        "max": round(float(v_vals[max_pos]), 6),
        "max_t": int(v_times[max_pos]),
        "mean": round(float(v_vals.mean()), 6),
        "median": round(float(np.median(v_vals)), 6),
        "std": round(float(v_vals.std()), 6),
        "slope_per_min": round(slope_per_min, 6) if slope_per_min is not None else None,
    }
    if discrete:
        unique, counts = np.unique(v_vals, return_counts=True)
        summary["value_counts"] = {
            conditions.number(float(u)): int(c) for u, c in zip(unique, counts, strict=True)
        }
        changed = np.flatnonzero(v_vals[1:] != v_vals[:-1]) + 1
        transitions = [
            dict(
                t=int(v_times[int(pos)]),
                from_value=round(float(v_vals[int(pos) - 1]), 6),
                to_value=round(float(v_vals[int(pos)]), 6),
            )
            for pos in changed[:max_transitions]
        ]
        summary["total_transitions"] = len(changed)
        summary["transitions"] = transitions
    else:
        summary["turning_points"] = _turning_points(v_times, v_vals)
    return summary


def _distribution(values: list[float]) -> dict:
    if not values:
        return dict(count=0)
    arr = np.asarray(values, np.float64)
    p25, med, p75 = np.percentile(arr, [25, 50, 75])
    return dict(
        count=len(arr),
        min=round(float(arr.min()), 6),
        p25=round(float(p25), 6),
        median=round(float(med), 6),
        p75=round(float(p75), 6),
        max=round(float(arr.max()), 6),
        mean=round(float(arr.mean()), 6),
    )


def _rank_separation(pos: np.ndarray, neg: np.ndarray) -> float:
    """Rank-biserial correlation in [-1, 1]: +1 means every positive exceeds every negative."""
    diff = pos[:, None] - neg[None, :]
    wins = float((diff > 0).sum() + 0.5 * (diff == 0).sum())
    auc = wins / (len(pos) * len(neg))
    return 2.0 * auc - 1.0


def _best_threshold_clause(name: str, pos: np.ndarray, neg: np.ndarray, separation: float) -> str:
    """Pick the single-threshold inequality with highest balanced accuracy."""
    combined = np.unique(np.concatenate((pos, neg)))
    candidates = (combined[:-1] + combined[1:]) / 2.0 if len(combined) > 1 else combined
    higher = separation >= 0
    best_score = -1.0
    best_cut = float(np.median(pos))
    for cut in candidates:
        tpr = float((pos >= cut).mean() if higher else (pos <= cut).mean())
        tnr = float((neg < cut).mean() if higher else (neg > cut).mean())
        score = 0.5 * (tpr + tnr)
        if score > best_score:
            best_score = score
            best_cut = float(cut)
    op = ">=" if higher else "<="
    rounded = round(best_cut, 4)
    r_tpr = float((pos >= rounded).mean() if higher else (pos <= rounded).mean())
    r_tnr = float((neg < rounded).mean() if higher else (neg > rounded).mean())
    chosen = rounded if 0.5 * (r_tpr + r_tnr) >= best_score - 1e-12 else best_cut
    return f"{name} {op} {conditions.number(chosen)}"


def _floor4(value: float) -> float:
    return math.floor(value * 10_000.0) / 10_000.0


def _ceil4(value: float) -> float:
    return math.ceil(value * 10_000.0) / 10_000.0


def _example_values(example: dict) -> dict:
    return example["raw_values"] if "raw_values" in example else example.get("values", {})


def _example_eligible(example: dict) -> bool:
    return bool(example.get("eligible", True))


def _evaluate_clause_on_examples(expr: str, target: list[dict], negatives: list[dict]) -> dict:
    """Measure exact matches on unrounded values with the finder's eligibility mask."""
    clauses = conditions.parse(expr)
    names = conditions.names(clauses)

    def eval_group(group: list[dict]) -> tuple[int, int, int, int]:
        if not group:
            return 0, 0, 0, 0
        elig = np.asarray([_example_eligible(ex) for ex in group], dtype=bool)
        cols = {}
        for col in names:
            vals = []
            for ex in group:
                raw = _example_values(ex).get(col)
                vals.append(float(raw) if raw is not None and np.isfinite(raw) else np.nan)
            cols[col] = np.asarray(vals, np.float64)
        match, defined = conditions.evaluate(clauses, cols.__getitem__)
        elig_match = elig & match
        elig_defined = elig & defined
        ineligible = int((~elig).sum())
        matched = int(elig_match.sum())
        def_count = int(elig_defined.sum())
        missing = int((elig & ~defined).sum())
        return matched, def_count, missing, ineligible

    pos_m, pos_d, pos_miss, pos_inelig = eval_group(target)
    neg_m, neg_d, neg_miss, neg_inelig = eval_group(negatives)
    return dict(
        positive_matched=pos_m,
        positive_defined=pos_d,
        positive_missing=pos_miss,
        positive_ineligible=pos_inelig,
        positive_total=len(target),
        negative_matched=neg_m,
        negative_defined=neg_d,
        negative_missing=neg_miss,
        negative_ineligible=neg_inelig,
        negative_total=len(negatives),
    )


def _balanced_score(cov: dict) -> float:
    pos_rate = cov["positive_matched"] / cov["positive_total"] if cov["positive_total"] else 0.0
    if cov["negative_defined"] <= 0:
        return pos_rate
    neg_reject = (cov["negative_defined"] - cov["negative_matched"]) / cov["negative_defined"]
    return 0.5 * (pos_rate + neg_reject)


def generalize_examples(
    examples: list[dict],
    feature_names: list[str],
    *,
    discrete_names: set[str] | frozenset[str] = frozenset(),
) -> dict:
    """Compare positive vs negative tagged examples and propose verified candidate clauses."""
    positives = [e for e in examples if e.get("polarity") == "positive"]
    negatives = [e for e in examples if e.get("polarity") == "negative"]
    notes = [e for e in examples if e.get("polarity") not in ("positive", "negative")]
    # When no explicit positive polarity is tagged, summarize note examples together.
    target = positives if positives else notes
    elig_target = [e for e in target if _example_eligible(e)]
    elig_negatives = [e for e in negatives if _example_eligible(e)]
    features_out = []
    suggested_clauses: list[tuple[float, str]] = []
    for name in feature_names:
        pos_vals = [
            float(_example_values(e)[name])
            for e in elig_target
            if _example_values(e).get(name) is not None and np.isfinite(_example_values(e)[name])
        ]
        neg_vals = [
            float(_example_values(e)[name])
            for e in elig_negatives
            if _example_values(e).get(name) is not None and np.isfinite(_example_values(e)[name])
        ]
        if not pos_vals and not neg_vals:
            continue
        is_disc = name in discrete_names or is_discrete_feature(name)
        entry: dict = dict(
            name=name,
            discrete=is_disc,
            positive=_distribution(pos_vals),
            negative=_distribution(neg_vals),
            separation=None,
            abs_separation=None,
            direction=None,
            suggested_clause=None,
            clause_coverage=None,
        )
        if pos_vals and neg_vals:
            pos_arr = np.asarray(pos_vals, np.float64)
            neg_arr = np.asarray(neg_vals, np.float64)
            sep = _rank_separation(pos_arr, neg_arr)
            entry["separation"] = round(sep, 4)
            entry["abs_separation"] = round(abs(sep), 4)
            entry["direction"] = "higher" if sep > 0 else ("lower" if sep < 0 else "equal")
            if is_disc:
                vals, counts = np.unique(pos_arr, return_counts=True)
                mode = float(vals[int(np.argmax(counts))])
                pos_share = float((pos_arr == mode).mean())
                neg_share = float((neg_arr == mode).mean())
                if pos_share >= 0.7 and pos_share > neg_share:
                    clause = f"{name} = {conditions.number(mode)}"
                    cov = _evaluate_clause_on_examples(clause, target, negatives)
                    entry["suggested_clause"] = clause
                    entry["clause_coverage"] = cov
                    if cov["positive_matched"] > 0:
                        suggested_clauses.append((pos_share - neg_share, clause))
            elif abs(sep) >= 0.3:
                clause = _best_threshold_clause(name, pos_arr, neg_arr, sep)
                cov = _evaluate_clause_on_examples(clause, target, negatives)
                entry["suggested_clause"] = clause
                entry["clause_coverage"] = cov
                if cov["positive_matched"] > 0:
                    suggested_clauses.append((abs(sep), clause))
        elif len(pos_vals) >= 2:
            pos_arr = np.asarray(pos_vals, np.float64)
            if is_disc:
                vals, counts = np.unique(pos_arr, return_counts=True)
                mode = float(vals[int(np.argmax(counts))])
                share = float((pos_arr == mode).mean())
                if share >= 0.75:
                    clause = f"{name} = {conditions.number(mode)}"
                    cov = _evaluate_clause_on_examples(clause, target, negatives)
                    entry["suggested_clause"] = clause
                    entry["clause_coverage"] = cov
                    if cov["positive_matched"] > 0:
                        suggested_clauses.append((share, clause))
            else:
                raw_lo, raw_hi = float(pos_arr.min()), float(pos_arr.max())
                if raw_lo == raw_hi:
                    clause = f"{name} = {conditions.number(raw_lo)}"
                    lo, hi = raw_lo, raw_hi
                else:
                    lo = _floor4(raw_lo)
                    hi = _ceil4(raw_hi)
                    clause = f"{name} >= {conditions.number(lo)}; {name} <= {conditions.number(hi)}"
                cov = _evaluate_clause_on_examples(clause, target, negatives)
                entry["suggested_clause"] = clause
                entry["clause_coverage"] = cov
                if cov["positive_matched"] > 0:
                    # Rank narrower relative spread higher when no negative examples exist.
                    scale = max(abs(float(pos_arr.mean())), 1.0)
                    tightness = 1.0 / (1.0 + (hi - lo) / scale)
                    suggested_clauses.append((round(tightness, 4), clause))
        features_out.append(entry)
    features_out.sort(
        key=lambda item: (
            -(item["abs_separation"] if item["abs_separation"] is not None else -1.0),
            -(item["positive"].get("count", 0)),
            item["name"],
        )
    )
    # Prefer viable seeds with evaluable negatives over positive-only clauses so a
    # negative-blind feature cannot wipe out observed negative evidence on seed selection.
    ranked_clauses: list[tuple[int, float, str]] = []
    for score, expr in suggested_clauses:
        cov = _evaluate_clause_on_examples(expr, target, negatives)
        has_eval_neg = 1 if cov["negative_defined"] > 0 else 0
        ranked_clauses.append((has_eval_neg, score, expr))
    ranked_clauses.sort(key=lambda item: (-item[0], -item[1], item[2]))
    # Build a combined candidate greedily while verifying coverage against the motivating examples.
    picked: list[str] = []
    clause_count = 0
    best_cov: dict | None = None
    min_pos = max(1, math.ceil(0.5 * len(target))) if target else 1
    for _, _, expr in ranked_clauses:
        parts = [p.strip() for p in expr.split(";") if p.strip()]
        if clause_count + len(parts) > conditions.MAX_CLAUSES:
            continue
        trial = "; ".join([*picked, *parts])
        cov = _evaluate_clause_on_examples(trial, target, negatives)
        if cov["positive_matched"] < min_pos:
            continue
        if best_cov is None:
            if cov["negative_defined"] > 0:
                pos_denom = cov["positive_defined"] or cov["positive_total"]
                pos_rate = cov["positive_matched"] / pos_denom if pos_denom else 0.0
                neg_rate = cov["negative_matched"] / cov["negative_defined"]
                if pos_rate <= neg_rate:
                    continue
            picked.extend(parts)
            clause_count += len(parts)
            best_cov = cov
        else:
            if best_cov["negative_defined"] > 0:
                # Never add a clause that discards evaluable negative evidence.
                if cov["negative_defined"] < best_cov["negative_defined"]:
                    continue
                if _balanced_score(cov) > _balanced_score(best_cov) or (
                    cov["positive_matched"] >= best_cov["positive_matched"]
                    and cov["negative_matched"] <= best_cov["negative_matched"]
                ):
                    picked.extend(parts)
                    clause_count += len(parts)
                    best_cov = cov
            else:
                if cov["positive_matched"] >= best_cov["positive_matched"]:
                    picked.extend(parts)
                    clause_count += len(parts)
                    best_cov = cov
    candidate_condition = "; ".join(picked) if picked and best_cov else None
    candidate_coverage = best_cov if candidate_condition else None
    return dict(
        counts=dict(
            total=len(examples),
            positive=len(positives),
            negative=len(negatives),
            note=len(notes),
        ),
        features=features_out,
        candidate_condition=candidate_condition,
        candidate_coverage=candidate_coverage,
    )
