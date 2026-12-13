"""Fast one-second feature screening and condition outcome summaries on development data.

Every outcome read is confined to the development period and appended to `looks.jsonl`
with a running count, matching the anti-p-hacking discipline of `panel_find.py`.
"""

import fcntl
import hashlib
import json
import math
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
from strategy_core import calendar_features, conditions, research_stats
from strategy_core import reference_calendar as rc

from . import decision_view, periods, second_archive, second_data, second_study
from .session_pilot import digest

DEFAULT_HORIZONS = (60, 300, 900, 3600)
DEFAULT_SAMPLE_SECONDS = 60


def _uv_lock_digest():
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "uv.lock"
        if candidate.is_file():
            return digest(candidate)
    return None


def _calculation_provenance():
    return dict(
        numpy=np.__version__,
        uv_lock_sha=_uv_lock_digest(),
        code={
            Path(path).name: digest(Path(path))
            for path in (
                __file__,
                second_data.__file__,
                second_study.__file__,
                decision_view.__file__,
                second_archive.__file__,
                conditions.__file__,
                research_stats.__file__,
                calendar_features.__file__,
                rc.__file__,
            )
        },
    )


def _finite(value):
    return float(value) if value is not None and np.isfinite(value) else None


def _dependency_pins(products, feature_names, resolved_pins):
    used = {p: resolved_pins[p] for p in products if p in resolved_pins}
    for name in feature_names:
        if name.startswith("peer_"):
            parts = name.split("_", 2)
            if len(parts) == 3 and parts[1] in resolved_pins:
                used[parts[1]] = resolved_pins[parts[1]]
    return dict(sorted(used.items()))


def _normalize_products(products):
    items = [products] if isinstance(products, str) else list(dict.fromkeys(products))
    if not items:
        raise ValueError("Choose at least one product")
    return items


def _normalize_horizons(horizons):
    raw = tuple(horizons)
    if not raw:
        raise ValueError("Choose at least one positive integer horizon")
    out = []
    for h in raw:
        if isinstance(h, bool) or not isinstance(h, (int, np.integer)) or int(h) <= 0:
            raise ValueError(f"Horizon must be a positive integer, got {h!r}")
        out.append(int(h))
    if len(set(out)) != len(out):
        raise ValueError("Horizons must be distinct")
    return tuple(out)


def _parse_iso_bound(value, label):
    if value is None:
        return None
    if isinstance(value, date):
        return value.isoformat()
    raw = str(value).strip()
    try:
        parsed = date.fromisoformat(raw)
    except ValueError:
        raise ValueError(f"{label} must be a valid YYYY-MM-DD date, got {value!r}") from None
    if parsed.isoformat() != raw:
        raise ValueError(f"{label} must be formatted as YYYY-MM-DD, got {value!r}")
    return raw


def _validate_date_bounds(start, end):
    start_iso = _parse_iso_bound(start, "start")
    end_iso = _parse_iso_bound(end, "end")
    if start_iso is not None and end_iso is not None and start_iso > end_iso:
        raise ValueError(f"start {start_iso} must be on or before end {end_iso}")
    return start_iso, end_iso


def _development_days(dataset, start=None, end=None):
    start_iso, end_iso = _validate_date_bounds(start, end)
    days = sorted(dataset.spec["days"])
    if start_iso is not None:
        days = [d for d in days if d >= start_iso]
    if end_iso is not None:
        days = [d for d in days if d <= end_iso]
    if not days:
        raise ValueError(f"No clearing dates in range for {dataset.product}")
    periods.research_dates("development", date.fromisoformat(days[0]), date.fromisoformat(days[-1]))
    return days


def _validate_positive_int(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)) or int(value) <= 0:
        raise ValueError(f"{label} must be a positive integer")
    return int(value)


def _condition_key(condition):
    return conditions.key(conditions.parse(condition))


def log_look(path, record):
    """Append one outcome-read record to `looks.jsonl` under an exclusive file lock."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            handle.seek(0)
            text = handle.read()
            earlier = []
            for line in text.splitlines():
                if not line.strip():
                    continue
                try:
                    earlier.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
            lead = "\n" if text and not text.endswith("\n") else ""
            handle.write(lead + json.dumps(record, separators=(",", ":"), allow_nan=False) + "\n")
            handle.flush()
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
    counts = dict(number=len(earlier) + 1)
    if record.get("condition"):
        this = _condition_key(record["condition"])
        same = [r for r in earlier if r.get("condition") and _condition_key(r["condition"]) == this]
        counts["condition_looks"] = len(same) + 1
    return counts


def _summarize_horizon(move, cost, volatility, ticks, codes, mask, resamples, seed):
    card = conditions.summary(
        move, cost, volatility, codes, mask, ticks=ticks, resamples=resamples, seed=seed
    )
    if resamples < 2:
        if "mean_se" in card:
            card["mean_se"] = None
        if "up_se" in card:
            card["up_se"] = None
    keep = mask & np.isfinite(move) & np.isfinite(ticks)
    if keep.any():
        tick_stats = research_stats.mean_by_date(
            ticks[keep], codes[keep], resamples=resamples, seed=seed
        )
        card["mean_ticks"] = _finite(tick_stats["mean"])
        card["mean_ticks_se"] = (
            _finite(tick_stats["se"]) if tick_stats["dates"] >= 2 and resamples >= 2 else None
        )
    else:
        card["mean_ticks"] = None
        card["mean_ticks_se"] = None
    return card


def what_followed(
    root,
    products,
    where,
    *,
    horizons=DEFAULT_HORIZONS,
    sample_seconds=DEFAULT_SAMPLE_SECONDS,
    pins=None,
    start=None,
    end=None,
    cost_ticks=0.0,
    resamples=500,
    seed=2026,
    looks=None,
):
    """Condition outcome summary on one-second development data, resampling whole dates.

    Every call counts as one look and is appended to `looks.jsonl` beside the decision store.
    """
    root = Path(root)
    product_list = _normalize_products(products)
    horizon_list = _normalize_horizons(horizons)
    sample_seconds = _validate_positive_int(sample_seconds, "sample_seconds")
    resamples = _validate_positive_int(resamples, "resamples")
    start, end = _validate_date_bounds(start, end)
    if isinstance(seed, bool) or not isinstance(seed, (int, np.integer)) or int(seed) < 0:
        raise ValueError("seed must be a non-negative integer")
    seed = int(seed)
    if not math.isfinite(cost_ticks) or cost_ticks < 0:
        raise ValueError("cost_ticks must be a non-negative finite number")
    cost_ticks = float(cost_ticks)

    clauses = conditions.parse(where)
    cond_text = conditions.text(clauses)
    cond_names = conditions.names(clauses)
    resolved_pins = dict(pins) if pins is not None else second_data.revisions(root)

    kept_datasets, day_lists, skipped = {}, {}, {}
    for product in product_list:
        if product not in resolved_pins:
            raise ValueError(f"No dataset pin available for product {product}")
        dataset = second_data.Dataset(root, product, resolved_pins)
        days = _development_days(dataset, start=start, end=end)
        available = dataset.spec["features"].keys()
        missing = [n for n in cond_names if n not in available]
        if missing:
            skipped[product] = missing
            continue
        kept_datasets[product] = dataset
        day_lists[product] = days

    if not kept_datasets:
        raise ValueError("No chosen product has every input the condition names")

    # Select one outcome unit across all kept products so pooled statistics never mix units.
    used_vol_units = all("vol_ticks" in ds.spec["features"] for ds in kept_datasets.values())
    fetch = sorted(set(cond_names) | ({"vol_ticks"} if used_vol_units else set()))

    parts = {}
    for product, dataset in kept_datasets.items():
        days = day_lists[product]
        day_codes_list, year_list, match_list, defined_list = [], [], [], []
        h_buf = {h: dict(move=[], ticks=[], cost=[], volatility=[]) for h in horizon_list}
        for day in days:
            meta = dataset.spec["days"][day]
            rows = dataset.day(day, fetch)
            n = len(rows.ends)
            ordinal = meta["first"] + np.arange(n)
            idx = np.flatnonzero(ordinal % sample_seconds == 0)
            if not len(idx):
                continue
            m_arr, d_arr = rows.evaluate(clauses)
            match_s = (rows.eligible & m_arr)[idx]
            defined_s = (rows.eligible & d_arr)[idx]
            day_int = int(day.replace("-", ""))
            day_codes_list.append(np.full(len(idx), day_int, dtype=np.int64))
            year_list.append(np.full(len(idx), day_int // 10000, dtype=np.int64))
            match_list.append(match_s)
            defined_list.append(defined_s)

            vol = rows.values["vol_ticks"] if used_vol_units else None
            for h in horizon_list:
                fwd_ticks = second_study.forward_ticks(rows, h, meta["tick"])
                if used_vol_units:
                    vol_s = np.asarray(vol[idx], dtype=np.float64)
                    scale = np.where(
                        np.isfinite(vol_s) & (vol_s > 0.0),
                        np.maximum(1.0, vol_s * math.sqrt(h / 60.0)),
                        np.nan,
                    )
                    ticks_s = fwd_ticks[idx]
                    move_s = ticks_s / scale
                    cost_s = cost_ticks / scale
                    fvol_s = research_stats.forward_log_vol(
                        rows.raw, rows.eligible, h, vol, meta["tick"]
                    )[idx]
                else:
                    ticks_s = fwd_ticks[idx]
                    move_s = ticks_s
                    cost_s = np.full(len(idx), cost_ticks, dtype=np.float64)
                    fvol_s = np.full(len(idx), np.nan, dtype=np.float64)
                h_buf[h]["move"].append(move_s)
                h_buf[h]["ticks"].append(ticks_s)
                h_buf[h]["cost"].append(cost_s)
                h_buf[h]["volatility"].append(fvol_s)

        if day_codes_list:
            parts[product] = dict(
                day=np.concatenate(day_codes_list),
                year=np.concatenate(year_list),
                match=np.concatenate(match_list),
                defined=np.concatenate(defined_list),
                horizons={
                    h: {k: np.concatenate(v) for k, v in h_buf[h].items()} for h in horizon_list
                },
                start=days[0],
                end=days[-1],
            )

    if not parts:
        raise ValueError("No chosen product has every input the condition names")
    used_pins = _dependency_pins(product_list, cond_names, resolved_pins)

    day_all = np.concatenate([p["day"] for p in parts.values()])
    year_all = np.concatenate([p["year"] for p in parts.values()])
    match_all = np.concatenate([p["match"] for p in parts.values()])
    defined_all = np.concatenate([p["defined"] for p in parts.values()])
    owner_all = np.concatenate([np.full(len(p["day"]), prod) for prod, p in parts.items()])
    codes = conditions.date_codes(day_all)

    outcomes = {
        h: {
            k: np.concatenate([p["horizons"][h][k] for p in parts.values()])
            for k in ("move", "ticks", "cost", "volatility")
        }
        for h in horizon_list
    }

    horizons_summary = {}
    by_product = {}
    by_year = {}
    distinct_years = np.unique(year_all[defined_all]) if defined_all.any() else np.array([], int)

    for h in horizon_list:
        out = outcomes[h]
        key = str(h)
        horizons_summary[key] = dict(
            match=_summarize_horizon(
                out["move"],
                out["cost"],
                out["volatility"],
                out["ticks"],
                codes,
                match_all,
                resamples,
                seed,
            ),
            base=_summarize_horizon(
                out["move"],
                out["cost"],
                out["volatility"],
                out["ticks"],
                codes,
                defined_all,
                resamples,
                seed,
            ),
        )
        by_product[key] = [
            dict(
                product=prod,
                match=_summarize_horizon(
                    out["move"],
                    out["cost"],
                    out["volatility"],
                    out["ticks"],
                    codes,
                    match_all & (owner_all == prod),
                    resamples,
                    seed,
                ),
                base=_summarize_horizon(
                    out["move"],
                    out["cost"],
                    out["volatility"],
                    out["ticks"],
                    codes,
                    defined_all & (owner_all == prod),
                    resamples,
                    seed,
                ),
            )
            for prod in parts
        ]
        by_year[key] = [
            dict(
                year=int(yr),
                match=_summarize_horizon(
                    out["move"],
                    out["cost"],
                    out["volatility"],
                    out["ticks"],
                    codes,
                    match_all & (year_all == yr),
                    resamples,
                    seed,
                ),
                base=_summarize_horizon(
                    out["move"],
                    out["cost"],
                    out["volatility"],
                    out["ticks"],
                    codes,
                    defined_all & (year_all == yr),
                    resamples,
                    seed,
                ),
            )
            for yr in distinct_years
        ]

    detail_h = horizon_list[0]
    provenance = _calculation_provenance()
    request = dict(
        requested_products=product_list,
        condition=cond_text,
        horizons=list(horizon_list),
        sample_seconds=sample_seconds,
        start=start,
        end=end,
        cost_ticks=cost_ticks,
        resamples=resamples,
        seed=seed,
        pins=used_pins,
    )
    card = dict(
        kind="second_what_followed",
        period="development",
        condition=cond_text,
        requested_products=product_list,
        products=list(parts),
        skipped=skipped,
        pins=used_pins,
        start=min(p["start"] for p in parts.values()),
        end=max(p["end"] for p in parts.values()),
        sample_seconds=sample_seconds,
        cost_ticks=cost_ticks,
        resamples=resamples,
        seed=seed,
        request=request,
        provenance=provenance,
        units="horizon volatility units" if used_vol_units else "ticks",
        decisions=int(defined_all.sum()),
        matches=int(match_all.sum()),
        dates=len(np.unique(day_all[match_all])) if match_all.any() else 0,
        horizons=horizons_summary,
        by_product=by_product,
        by_year=by_year,
        note=(
            "Exploration without fills on development one-second decisions; standard errors"
            " resample whole clearing dates across products together."
        ),
    )
    payload = json.dumps(card, sort_keys=True, allow_nan=False)
    digest_hex = hashlib.sha256(payload.encode()).hexdigest()
    record = dict(
        at=datetime.now(UTC).isoformat(timespec="seconds"),
        kind="second_what_followed",
        span="development",
        condition=cond_text,
        requested_products=product_list,
        products=list(parts),
        pins=used_pins,
        start=card["start"],
        end=card["end"],
        horizons=list(horizon_list),
        sample_seconds=sample_seconds,
        cost_ticks=cost_ticks,
        resamples=resamples,
        seed=seed,
        request=request,
        provenance=provenance,
        rows=int((match_all & np.isfinite(outcomes[detail_h]["move"])).sum()),
        horizon_rows={
            str(h): dict(
                match=horizons_summary[str(h)]["match"]["rows"],
                base=horizons_summary[str(h)]["base"]["rows"],
            )
            for h in horizon_list
        },
        digest=digest_hex,
    )
    card["look"] = log_look(looks or root.parent / "looks.jsonl", record)
    return card


def screen_features(
    root,
    products,
    *,
    features=None,
    horizons=DEFAULT_HORIZONS,
    sample_seconds=DEFAULT_SAMPLE_SECONDS,
    pins=None,
    start=None,
    end=None,
    min_rows=30,
    resamples=300,
    seed=2026,
    common_rows=None,
    looks=None,
):
    """Screen candidate inputs by date-resampled rank correlation with forward moves.

    Strictly restricted to the development period and logged as one look in `looks.jsonl`.
    When `features` is explicit, `common_rows` defaults to True (joint eligible-row and
    joint product-set comparison across the declared features). When `features` is omitted
    (catalog-wide discovery sweep), `common_rows` defaults to False so unscheduled or
    sparse catalog columns never zero out fully observed features; passing
    `common_rows=True` requires an explicit `features` list.
    """
    root = Path(root)
    product_list = _normalize_products(products)
    horizon_list = _normalize_horizons(horizons)
    sample_seconds = _validate_positive_int(sample_seconds, "sample_seconds")
    resamples = _validate_positive_int(resamples, "resamples")
    start, end = _validate_date_bounds(start, end)
    if isinstance(seed, bool) or not isinstance(seed, (int, np.integer)) or int(seed) < 0:
        raise ValueError("seed must be a non-negative integer")
    seed = int(seed)
    if (
        isinstance(min_rows, bool)
        or not isinstance(min_rows, (int, np.integer))
        or int(min_rows) < 2
    ):
        raise ValueError("min_rows must be an integer >= 2")
    min_rows = int(min_rows)
    if common_rows is True and features is None:
        raise ValueError(
            "Joint-row comparison (common_rows=True) requires an explicit features list"
        )
    use_common_rows = (features is not None) if common_rows is None else bool(common_rows)

    resolved_pins = dict(pins) if pins is not None else second_data.revisions(root)
    datasets = {}
    day_lists = {}
    for product in product_list:
        if product not in resolved_pins:
            raise ValueError(f"No dataset pin available for product {product}")
        ds = second_data.Dataset(root, product, resolved_pins)
        datasets[product] = ds
        day_lists[product] = _development_days(ds, start=start, end=end)

    common = sorted(
        set.intersection(*(set(ds.spec["features"].keys()) for ds in datasets.values()))
    )
    if features is not None:
        requested = list(dict.fromkeys(features))
        unknown = sorted(set(requested) - set(common))
        if unknown:
            raise ValueError(f"Unknown or non-common features: {unknown}")
        feature_names = requested
    else:
        feature_names = common
    if not feature_names:
        raise ValueError("No common features available to screen")

    has_vol_all = all("vol_ticks" in ds.spec["features"] for ds in datasets.values())
    fetch = sorted(set(feature_names) | ({"vol_ticks"} if has_vol_all else set()))

    # Rank one product at a time and release its sampled arrays immediately to bound peak memory.
    part_by_h_feat = {h: {name: {} for name in feature_names} for h in horizon_list}
    joint_coverage = {str(h): {} for h in horizon_list}
    target_rows_by_h = {h: 0 for h in horizon_list}
    joint_rows_by_h = {h: 0 for h in horizon_list}
    culprits_by_h = {h: set() for h in horizon_list}

    for product in product_list:
        ds = datasets[product]
        days = day_lists[product]
        dates_buf = []
        feat_buf = {name: [] for name in feature_names}
        y_buf = {h: [] for h in horizon_list}
        for day in days:
            meta = ds.spec["days"][day]
            rows = ds.day(day, fetch)
            n = len(rows.ends)
            ordinal = meta["first"] + np.arange(n)
            idx = np.flatnonzero(rows.eligible & (ordinal % sample_seconds == 0))
            if not len(idx):
                continue
            day_int = int(day.replace("-", ""))
            dates_buf.append(np.full(len(idx), day_int, dtype=np.int64))
            for name in feature_names:
                feat_buf[name].append(np.asarray(rows.values[name][idx], dtype=np.float64))
            vol_s = (
                np.asarray(rows.values["vol_ticks"][idx], dtype=np.float64) if has_vol_all else None
            )
            for h in horizon_list:
                fwd = second_study.forward_ticks(rows, h, meta["tick"])[idx]
                if has_vol_all:
                    scale = np.where(
                        np.isfinite(vol_s) & (vol_s > 0.0),
                        np.maximum(1.0, vol_s * math.sqrt(h / 60.0)),
                        np.nan,
                    )
                    fwd = fwd / scale
                y_buf[h].append(fwd)

        if not dates_buf:
            prod_dates = np.empty(0, dtype=np.int64)
            prod_feats = {name: np.empty(0, dtype=np.float64) for name in feature_names}
            prod_targets = {h: np.empty(0, dtype=np.float64) for h in horizon_list}
        else:
            prod_dates = np.concatenate(dates_buf)
            prod_feats = {name: np.concatenate(feat_buf[name]) for name in feature_names}
            prod_targets = {h: np.concatenate(y_buf[h]) for h in horizon_list}

        for h in horizon_list:
            h_key = str(h)
            target_arr = prod_targets[h]
            target_ok = np.isfinite(target_arr)
            target_count = int(target_ok.sum())
            target_rows_by_h[h] += target_count
            mask = None
            if use_common_rows:
                joint_ok = target_ok.copy()
                feat_counts = {}
                for name in feature_names:
                    f_ok = np.isfinite(prod_feats[name])
                    feat_counts[name] = int((target_ok & f_ok).sum())
                    joint_ok &= f_ok
                mask = joint_ok
                kept_count = int(joint_ok.sum())
                joint_rows_by_h[h] += kept_count
                zero_feats = [
                    name for name, c in feat_counts.items() if target_count > 0 and c == 0
                ]
                culprits_by_h[h].update(zero_feats)
                joint_coverage[h_key][product] = dict(
                    target_finite_rows=target_count,
                    joint_rows=kept_count,
                    dropped_rows=target_count - kept_count,
                    feature_finite_rows=feat_counts,
                    zero_finite_features=zero_feats,
                )
            for name in feature_names:
                x_arr = prod_feats[name]
                y_arr = target_arr
                d_arr = prod_dates
                if mask is not None:
                    x_arr, y_arr, d_arr = x_arr[mask], y_arr[mask], d_arr[mask]
                part_by_h_feat[h][name][product] = research_stats.ranked_date_sums(
                    x_arr, y_arr, d_arr, min_rows
                )

    rows_out = []
    horizon_coverage = {}
    all_empty_culprits = set()
    for h in horizon_list:
        h_key = str(h)
        part_by_feat = part_by_h_feat[h]
        joint_pool_products = (
            [
                prod
                for prod in product_list
                if all(part_by_feat[name][prod] is not None for name in feature_names)
            ]
            if use_common_rows
            else None
        )
        empty_h = bool(use_common_rows and target_rows_by_h[h] > 0 and joint_rows_by_h[h] == 0)
        empty_feats_h = (
            (sorted(culprits_by_h[h]) if culprits_by_h[h] else list(feature_names))
            if empty_h
            else []
        )
        all_empty_culprits.update(empty_feats_h)
        pooled_products_h = (
            joint_pool_products
            if use_common_rows
            else [
                prod
                for prod in product_list
                if any(part_by_feat[name][prod] is not None for name in feature_names)
            ]
        )
        pooled_rows_h = (
            sum(
                int(part_by_feat[feature_names[0]][prod][1][0].sum())
                for prod in joint_pool_products
            )
            if use_common_rows
            else None
        )
        horizon_coverage[h_key] = dict(
            target_rows=target_rows_by_h[h],
            joint_rows=joint_rows_by_h[h] if use_common_rows else None,
            pooled_rows=pooled_rows_h,
            empty_joint_intersection=empty_h,
            empty_intersection_features=empty_feats_h,
            pooled_products=pooled_products_h,
        )

        for name in feature_names:
            part_by_product = part_by_feat[name]
            if use_common_rows:
                row_pool_products = joint_pool_products
            else:
                row_pool_products = [
                    prod for prod in product_list if part_by_product[prod] is not None
                ]
            row_excluded = [p for p in product_list if p not in row_pool_products]
            parts = [part_by_product[prod] for prod in row_pool_products]
            pooled = research_stats.pooled_rank_corr(
                parts, min_rows=min_rows, resamples=resamples, seed=seed
            )
            each = {
                prod: research_stats.pooled_rank_corr(
                    [part_by_product[prod]], min_rows=min_rows, resamples=1
                )["ic"]
                for prod in product_list
            }
            eras = {
                era: research_stats.pooled_rank_corr(
                    parts,
                    min_rows=min_rows,
                    resamples=1,
                    keep=lambda d, lo=lo, hi=hi: (d // 10000 >= lo) & (d // 10000 <= hi),
                )["ic"]
                for era, (lo, hi) in research_stats.DEVELOPMENT_ERAS.items()
            }
            ic = pooled["ic"]
            se = pooled["se"]
            pool_ics = [each[prod] for prod in row_pool_products if each[prod] is not None]
            n_requested = len(product_list)
            needed = n_requested - 1 if n_requested >= 5 else n_requested
            missing_products = [prod for prod in product_list if each[prod] is None]
            insufficient_coverage = len(pool_ics) < needed
            insufficient_bootstrap = bool(pooled["insufficient_bootstrap"])
            if (
                ic is not None
                and se is not None
                and not insufficient_coverage
                and not insufficient_bootstrap
            ):
                sign = 1 if ic > 0 else -1
                same_sign = sum((1 if v > 0 else -1) == sign for v in pool_ics if v != 0)
                passed = bool(abs(ic) >= max(4.0 * se, 0.01) and same_sign >= needed)
            else:
                passed = False
            rows_out.append(
                dict(
                    feature=name,
                    horizon_seconds=h,
                    **pooled,
                    eras=eras,
                    products=each,
                    pooled_products=row_pool_products,
                    excluded_from_pool=row_excluded,
                    requested_products=n_requested,
                    defined_products=len([v for v in each.values() if v is not None]),
                    required_agreement=needed,
                    missing_products=missing_products,
                    insufficient_coverage=insufficient_coverage,
                    passed=passed,
                )
            )

    empty_joint_intersection = any(v["empty_joint_intersection"] for v in horizon_coverage.values())
    empty_intersection_features = sorted(all_empty_culprits)

    rows_out.sort(
        key=lambda r: (
            r["t_stat"] is None,
            -(abs(r["t_stat"]) if r["t_stat"] is not None else -1.0),
            r["feature"],
            r["horizon_seconds"],
        )
    )
    used_pins = _dependency_pins(product_list, feature_names, resolved_pins)
    provenance = _calculation_provenance()
    request = dict(
        products=product_list,
        features=feature_names if features is not None else None,
        horizons=list(horizon_list),
        sample_seconds=sample_seconds,
        start=start,
        end=end,
        min_rows=min_rows,
        resamples=resamples,
        seed=seed,
        common_rows=use_common_rows,
        pins=used_pins,
    )
    report = dict(
        kind="second_screen",
        period="development",
        products=product_list,
        pins=used_pins,
        start=min(day_lists[p][0] for p in product_list),
        end=max(day_lists[p][-1] for p in product_list),
        horizons=list(horizon_list),
        sample_seconds=sample_seconds,
        min_rows=min_rows,
        resamples=resamples,
        seed=seed,
        common_rows=use_common_rows,
        joint_coverage=joint_coverage if use_common_rows else None,
        horizon_coverage=horizon_coverage,
        empty_joint_intersection=empty_joint_intersection,
        empty_intersection_features=empty_intersection_features,
        request=request,
        provenance=provenance,
        units="horizon volatility units" if has_vol_all else "ticks",
        pairs_tested=len(rows_out),
        passed=[r for r in rows_out if r["passed"]],
        rows=rows_out,
        declared=(
            "Pool Spearman rank correlation across products resampling whole clearing dates"
            + (
                " on the joint eligible row mask and common product set."
                if use_common_rows
                else " per feature (catalog discovery mode)."
            )
            + " Pass requires complete finite bootstrap draws, |ic| >= max(4 * se, 0.01),"
            " and consistent sign across the requested product set (all requested products,"
            " or n - 1 when n >= 5)."
        ),
    )
    payload = json.dumps(report, sort_keys=True, allow_nan=False)
    digest_hex = hashlib.sha256(payload.encode()).hexdigest()
    record = dict(
        at=datetime.now(UTC).isoformat(timespec="seconds"),
        kind="second_screen",
        span="development",
        products=product_list,
        pins=used_pins,
        start=report["start"],
        end=report["end"],
        features=feature_names,
        horizons=list(horizon_list),
        sample_seconds=sample_seconds,
        min_rows=min_rows,
        resamples=resamples,
        seed=seed,
        common_rows=use_common_rows,
        horizon_coverage=horizon_coverage,
        empty_joint_intersection=empty_joint_intersection,
        empty_intersection_features=empty_intersection_features,
        request=request,
        provenance=provenance,
        pairs_tested=len(rows_out),
        digest=digest_hex,
    )
    report["look"] = log_look(looks or root.parent / "looks.jsonl", record)
    return report
