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
from scipy.stats import rankdata
from strategy_core import conditions, research_stats

from . import periods, second_data, second_study

DEFAULT_HORIZONS = (60, 300, 900, 3600)
DEFAULT_SAMPLE_SECONDS = 60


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


def _development_days(dataset, start=None, end=None):
    days = sorted(dataset.spec["days"])
    if start is not None:
        days = [d for d in days if d >= start]
    if end is not None:
        days = [d for d in days if d <= end]
    if not days:
        raise ValueError(f"No clearing dates in range for {dataset.product}")
    periods.research_dates("development", date.fromisoformat(days[0]), date.fromisoformat(days[-1]))
    return days


def _forward_log_vol(rows, horizon, vol_ticks, tick):
    """Log ratio of forward realized 1-minute volatility over `[i, i + horizon]` to `vol_ticks`."""
    n = len(rows.ends)
    out = np.full(n, np.nan, dtype=np.float64)
    if horizon >= n:
        return out
    printed = rows.raw[:, 4] > 0
    if not printed.any():
        return out
    # Forward-fill observed closes so empty seconds contribute zero return rather than price 0.
    close = rows.raw[:, 3].astype(np.float64)
    seen = np.where(printed, np.arange(n), 0)
    last_printed = np.maximum.accumulate(seen)
    filled = np.where(printed | (last_printed > 0) | printed[0], close[last_printed], np.nan)
    diffs = np.zeros(n, dtype=np.float64)
    diffs[1:] = (filled[1:] - filled[:-1]) / float(tick)
    sq = np.where(np.isfinite(diffs), diffs * diffs, 0.0)
    prefix = np.r_[0.0, np.cumsum(sq)]
    sum_sq = prefix[horizon + 1 :] - prefix[1 : n - horizon + 1]

    gaps = np.r_[0, np.cumsum(~rows.eligible)]
    vol = np.asarray(vol_ticks[:-horizon], dtype=np.float64)
    ok = (
        (gaps[horizon + 1 :] == gaps[: n - horizon])
        & (rows.raw[:-horizon, 4] > 0)
        & (rows.raw[horizon:, 4] > 0)
        & np.isfinite(vol)
        & (vol > 0.0)
        & (sum_sq > 0.0)
    )
    realized = np.sqrt(np.where(ok, sum_sq * (60.0 / horizon), np.nan))
    with np.errstate(divide="ignore", invalid="ignore"):
        out[:-horizon] = np.where(ok, np.log(realized / vol), np.nan)
    return out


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
    keep = mask & np.isfinite(move) & np.isfinite(ticks)
    if keep.any():
        tick_stats = research_stats.mean_by_date(
            ticks[keep], codes[keep], resamples=resamples, seed=seed
        )
        card["mean_ticks"] = _finite(tick_stats["mean"])
        card["mean_ticks_se"] = _finite(tick_stats["se"]) if tick_stats["dates"] >= 2 else None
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
    if (
        isinstance(sample_seconds, bool)
        or not isinstance(sample_seconds, (int, np.integer))
        or int(sample_seconds) <= 0
    ):
        raise ValueError("sample_seconds must be a positive integer")
    sample_seconds = int(sample_seconds)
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
            m_arr, d_arr = conditions.evaluate(clauses, rows.values.__getitem__)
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
                    fvol_s = _forward_log_vol(rows, h, vol, meta["tick"])[idx]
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
    used_pins = _dependency_pins(list(parts), cond_names, resolved_pins)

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
    card = dict(
        kind="second_what_followed",
        period="development",
        condition=cond_text,
        products=list(parts),
        skipped=skipped,
        pins=used_pins,
        start=min(p["start"] for p in parts.values()),
        end=max(p["end"] for p in parts.values()),
        sample_seconds=sample_seconds,
        cost_ticks=cost_ticks,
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
        products=list(parts),
        pins=used_pins,
        start=card["start"],
        end=card["end"],
        horizons=list(horizon_list),
        sample_seconds=sample_seconds,
        rows=int((match_all & np.isfinite(outcomes[detail_h]["move"])).sum()),
        digest=digest_hex,
    )
    card["look"] = log_look(looks or root.parent / "looks.jsonl", record)
    return card


def _ranked_date_sums(x, y, dates, min_rows):
    ok = np.isfinite(x) & np.isfinite(y)
    if int(ok.sum()) < min_rows:
        return None
    rx = rankdata(x[ok])
    ry = rankdata(y[ok])
    sx, sy = rx.std(), ry.std()
    if sx <= 0.0 or sy <= 0.0:
        return None
    rx = (rx - rx.mean()) / sx
    ry = (ry - ry.mean()) / sy
    return research_stats.date_sums(rx, ry, dates[ok])


def _pooled_rank_corr(parts, *, min_rows, resamples=300, seed=2026, keep=None):
    valid = [p for p in parts if p is not None]
    if not valid:
        return dict(ic=None, se=None, t_stat=None, rows=0, dates=0)
    order = np.unique(np.concatenate([p[0] for p in valid]))
    if keep is not None:
        order = order[keep(order)]
    total = np.zeros((6, len(order)), dtype=np.float64)
    for dates, sums in valid:
        inside = np.isin(dates, order)
        total[:, np.searchsorted(order, dates[inside])] += sums[:, inside]
    n_rows = int(total[0].sum())
    if not len(order) or n_rows < min_rows:
        return dict(ic=None, se=None, t_stat=None, rows=n_rows, dates=len(order))
    ic = _finite(research_stats.correlation(total.sum(axis=1)))
    if len(order) < 2 or resamples < 2:
        return dict(ic=ic, se=None, t_stat=None, rows=n_rows, dates=len(order))
    rng = np.random.default_rng(seed)
    draws = rng.integers(0, len(order), size=(resamples, len(order)))
    sampled = research_stats.correlation(total[:, draws].sum(axis=2))
    se = _finite(np.nanstd(sampled))
    t_stat = _finite(ic / se) if ic is not None and se is not None and se > 0.0 else None
    return dict(ic=ic, se=se, t_stat=t_stat, rows=n_rows, dates=len(order))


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
    looks=None,
):
    """Screen candidate inputs by date-resampled rank correlation with forward moves.

    Strictly restricted to the development period and logged as one look in `looks.jsonl`.
    """
    root = Path(root)
    product_list = _normalize_products(products)
    horizon_list = _normalize_horizons(horizons)
    if (
        isinstance(sample_seconds, bool)
        or not isinstance(sample_seconds, (int, np.integer))
        or int(sample_seconds) <= 0
    ):
        raise ValueError("sample_seconds must be a positive integer")
    sample_seconds = int(sample_seconds)
    if (
        isinstance(min_rows, bool)
        or not isinstance(min_rows, (int, np.integer))
        or int(min_rows) < 2
    ):
        raise ValueError("min_rows must be an integer >= 2")
    min_rows = int(min_rows)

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

    per_product = {}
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
            per_product[product] = dict(
                dates=np.empty(0, dtype=np.int64),
                features={name: np.empty(0, dtype=np.float64) for name in feature_names},
                targets={h: np.empty(0, dtype=np.float64) for h in horizon_list},
            )
        else:
            per_product[product] = dict(
                dates=np.concatenate(dates_buf),
                features={name: np.concatenate(feat_buf[name]) for name in feature_names},
                targets={h: np.concatenate(y_buf[h]) for h in horizon_list},
            )

    rows_out = []
    for h in horizon_list:
        for name in feature_names:
            part_by_product = {
                prod: _ranked_date_sums(
                    per_product[prod]["features"][name],
                    per_product[prod]["targets"][h],
                    per_product[prod]["dates"],
                    min_rows,
                )
                for prod in product_list
            }
            parts = [part_by_product[prod] for prod in product_list]
            pooled = _pooled_rank_corr(parts, min_rows=min_rows, resamples=resamples, seed=seed)
            each = {
                prod: _pooled_rank_corr([part_by_product[prod]], min_rows=min_rows, resamples=1)[
                    "ic"
                ]
                for prod in product_list
            }
            ic = pooled["ic"]
            se = pooled["se"]
            prod_ics = [v for v in each.values() if v is not None]
            n_requested = len(product_list)
            needed = n_requested - 1 if n_requested >= 5 else n_requested
            missing_products = [prod for prod in product_list if each[prod] is None]
            insufficient_coverage = len(prod_ics) < needed
            if ic is not None and se is not None and se > 0.0 and not insufficient_coverage:
                sign = 1 if ic > 0 else -1
                same_sign = sum((1 if v > 0 else -1) == sign for v in prod_ics if v != 0)
                passed = bool(abs(ic) >= max(4.0 * se, 0.01) and same_sign >= needed)
            else:
                passed = False
            rows_out.append(
                dict(
                    feature=name,
                    horizon_seconds=h,
                    **pooled,
                    products=each,
                    requested_products=n_requested,
                    defined_products=len(prod_ics),
                    required_agreement=needed,
                    missing_products=missing_products,
                    insufficient_coverage=insufficient_coverage,
                    passed=passed,
                )
            )

    rows_out.sort(
        key=lambda r: (
            r["t_stat"] is None,
            -(abs(r["t_stat"]) if r["t_stat"] is not None else -1.0),
            r["feature"],
            r["horizon_seconds"],
        )
    )
    used_pins = _dependency_pins(product_list, feature_names, resolved_pins)
    report = dict(
        kind="second_screen",
        period="development",
        products=product_list,
        pins=used_pins,
        start=min(day_lists[p][0] for p in product_list),
        end=max(day_lists[p][-1] for p in product_list),
        horizons=list(horizon_list),
        sample_seconds=sample_seconds,
        units="horizon volatility units" if has_vol_all else "ticks",
        pairs_tested=len(rows_out),
        passed=[r for r in rows_out if r["passed"]],
        rows=rows_out,
        declared=(
            "Pool Spearman rank correlation across products resampling whole clearing dates."
            " Pass requires |ic| >= max(4 * se, 0.01) and consistent sign across the requested"
            " product set (all requested products, or n - 1 when n >= 5)."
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
        pairs_tested=len(rows_out),
        digest=digest_hex,
    )
    report["look"] = log_look(looks or root.parent / "looks.jsonl", record)
    return report
