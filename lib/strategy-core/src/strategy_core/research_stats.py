"""Statistics for exploration studies on the research panel.

Minute rows that share a clearing date are far from independent, so every interval here
resamples whole clearing dates. Rank correlations are computed once on global ranks and
re-derived for each resample from per-date sums, which keeps a screen of hundreds of
pairs fast. Nothing here fits a model.
"""

import math

import numpy as np
from scipy.stats import rankdata

DEVELOPMENT_ERAS = {"2010-2014": (2010, 2014), "2015-2018": (2015, 2018), "2019-2022": (2019, 2022)}


def date_sums(x, y, dates):
    """Per-date sums of two columns that allow a correlation to be rebuilt for any
    resample of dates: count, sum x, sum y, sum xy, sum xx, sum yy."""
    order, row = np.unique(dates, return_inverse=True)
    columns = (np.ones_like(x), x, y, x * y, x * x, y * y)
    return order, np.stack([np.bincount(row, weights=c, minlength=len(order)) for c in columns])


def correlation(sums):
    """Pearson correlation from summed columns (one set, or one per resample)."""
    n, sx, sy, sxy, sxx, syy = sums
    cov = sxy - sx * sy / n
    var = (sxx - sx * sx / n) * (syy - sy * sy / n)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(var > 0, cov / np.sqrt(var), np.nan)


def ranked_sums(x, y, dates):
    """Per-date sums of the standardized ranks of two columns over their jointly known
    rows, or None when too few rows are known."""
    ok = ~(np.isnan(x) | np.isnan(y))
    if ok.sum() < 1000:
        return None
    rx, ry = rankdata(x[ok]), rankdata(y[ok])
    rx, ry = (rx - rx.mean()) / rx.std(), (ry - ry.mean()) / ry.std()
    return date_sums(rx, ry, dates[ok])


def pooled_correlation(parts, resamples=300, seed=2026, keep=None):
    """Rank correlation pooled over products, resampling whole dates with every product
    together. `parts` holds each product's `ranked_sums`. `keep` limits the dates, for an
    era. Returns the correlation, its standard error, and rows and dates."""
    parts = [p for p in parts if p is not None]
    if not parts:
        return dict(ic=np.nan, se=np.nan, rows=0, dates=0)
    order = np.unique(np.concatenate([p[0] for p in parts]))
    if keep is not None:
        order = order[keep(order)]
    total = np.zeros((6, len(order)))
    for dates, sums in parts:
        inside = np.isin(dates, order)
        total[:, np.searchsorted(order, dates[inside])] += sums[:, inside]
    if not len(order) or total[0].sum() < 1000:
        return dict(ic=np.nan, se=np.nan, rows=int(total[0].sum()), dates=len(order))
    rng = np.random.default_rng(seed)
    draws = rng.integers(0, len(order), size=(resamples, len(order)))
    spread = float(np.nanstd(correlation(total[:, draws].sum(axis=2))))
    return dict(
        ic=float(correlation(total.sum(axis=1))),
        se=spread,
        rows=int(total[0].sum()),
        dates=len(order),
    )


def ratio_by_date(total, count, resamples=1000, seed=2026):
    """Mean from per-date sums and counts, with a standard error from resampling whole
    dates."""
    if not len(total) or not count.sum():
        return dict(mean=np.nan, se=np.nan, rows=0, dates=0)
    rng = np.random.default_rng(seed)
    draws = rng.integers(0, len(total), size=(resamples, len(total)))
    means = total[draws].sum(axis=1) / count[draws].sum(axis=1)
    return dict(
        mean=float(total.sum() / count.sum()),
        se=float(means.std()),
        rows=int(count.sum()),
        dates=len(total),
    )


def mean_by_date(values, dates, resamples=1000, seed=2026):
    """Mean of a column with a standard error from resampling whole dates."""
    ok = ~np.isnan(values)
    order, row = np.unique(dates[ok], return_inverse=True)
    total = np.bincount(row, weights=values[ok], minlength=len(order))
    count = np.bincount(row, minlength=len(order)).astype(float)
    return ratio_by_date(total, count, resamples, seed)


def brier(probability, outcome):
    return float(np.mean((probability - outcome) ** 2))


def r_squared(prediction, outcome, baseline):
    """Share of the baseline's squared error that the prediction removes."""
    base = float(np.sum((outcome - baseline) ** 2))
    return 1.0 - float(np.sum((outcome - prediction) ** 2)) / base if base > 0 else np.nan


def walk_forward_years(years, first_test, minimum_train=4):
    """Expanding folds by calendar year: train on every earlier year, test on one."""
    ordered = sorted(set(years))
    return [
        ([y for y in ordered if y < test], test)
        for test in ordered
        if test >= first_test and sum(y < test for y in ordered) >= minimum_train
    ]


def _finite_float(value):
    return float(value) if value is not None and np.isfinite(value) else None


def horizon_vol_scale(vol_ticks, horizon):
    """Horizon-scaled volatility in ticks with 1-tick floor; NaN where `vol_ticks` is invalid."""
    vol = np.asarray(vol_ticks, dtype=np.float64)
    return np.where(
        np.isfinite(vol) & (vol > 0.0),
        np.maximum(1.0, vol * math.sqrt(horizon / 60.0)),
        np.nan,
    )


def normalize_horizon_ticks(ticks, vol_ticks, horizon, *, cost_ticks=None):
    """Normalize forward tick moves (and optional cost) by horizon-scaled volatility."""
    scale = horizon_vol_scale(vol_ticks, horizon)
    norm_ticks = np.asarray(ticks, dtype=np.float64) / scale
    if cost_ticks is None:
        return norm_ticks
    return norm_ticks, float(cost_ticks) / scale


def forward_log_vol(raw, eligible, horizon, vol_ticks, tick):
    """Log ratio of forward realized 1-minute volatility over `[i, i + horizon]` to `vol_ticks`."""
    n = len(eligible)
    out = np.full(n, np.nan, dtype=np.float64)
    if horizon >= n:
        return out
    printed = raw[:, 4] > 0
    if not printed.any():
        return out
    # Forward-fill observed closes so empty seconds contribute zero return rather than price 0.
    close = raw[:, 3].astype(np.float64)
    seen = np.where(printed, np.arange(n), 0)
    last_printed = np.maximum.accumulate(seen)
    filled = np.where(printed | (last_printed > 0) | printed[0], close[last_printed], np.nan)
    diffs = np.zeros(n, dtype=np.float64)
    diffs[1:] = (filled[1:] - filled[:-1]) / float(tick)
    sq = np.where(np.isfinite(diffs), diffs * diffs, 0.0)
    prefix = np.r_[0.0, np.cumsum(sq)]
    sum_sq = prefix[horizon + 1 :] - prefix[1 : n - horizon + 1]

    gaps = np.r_[0, np.cumsum(~eligible)]
    vol = np.asarray(vol_ticks[:-horizon], dtype=np.float64)
    ok = (
        (gaps[horizon + 1 :] == gaps[: n - horizon])
        & (raw[:-horizon, 4] > 0)
        & (raw[horizon:, 4] > 0)
        & np.isfinite(vol)
        & (vol > 0.0)
        & (sum_sq > 0.0)
    )
    realized = np.sqrt(np.where(ok, sum_sq * (60.0 / horizon), np.nan))
    with np.errstate(divide="ignore", invalid="ignore"):
        out[:-horizon] = np.where(ok, np.log(realized / vol), np.nan)
    return out


def ranked_date_sums(x, y, dates, min_rows):
    """Per-date sums of standardized ranks plus exact per-date min/max for constant detection."""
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
    d = dates[ok]
    order, sums = date_sums(rx, ry, d)
    row = np.searchsorted(order, d)
    n_dates = len(order)
    x_min = np.full(n_dates, np.inf, dtype=np.float64)
    x_max = np.full(n_dates, -np.inf, dtype=np.float64)
    y_min = np.full(n_dates, np.inf, dtype=np.float64)
    y_max = np.full(n_dates, -np.inf, dtype=np.float64)
    np.minimum.at(x_min, row, rx)
    np.maximum.at(x_max, row, rx)
    np.minimum.at(y_min, row, ry)
    np.maximum.at(y_max, row, ry)
    return order, sums, x_min, x_max, y_min, y_max


def pooled_rank_corr(parts, *, min_rows, resamples=300, seed=2026, keep=None):
    """JSON-safe pooled Spearman rank correlation with whole-date bootstrap SE and draw counts."""
    valid = [p for p in parts if p is not None]
    if not valid:
        return dict(
            ic=None,
            se=None,
            t_stat=None,
            rows=0,
            dates=0,
            bootstrap_draws=0,
            finite_bootstrap_draws=0,
            insufficient_bootstrap=True,
        )
    order = np.unique(np.concatenate([p[0] for p in valid]))
    if keep is not None:
        order = order[keep(order)]
    n_dates = len(order)
    total = np.zeros((6, n_dates), dtype=np.float64)
    has_bounds = all(len(p) == 6 for p in valid)
    d_xmin = np.full(n_dates, np.inf, dtype=np.float64)
    d_xmax = np.full(n_dates, -np.inf, dtype=np.float64)
    d_ymin = np.full(n_dates, np.inf, dtype=np.float64)
    d_ymax = np.full(n_dates, -np.inf, dtype=np.float64)
    for part in valid:
        dates, sums = part[0], part[1]
        inside = np.isin(dates, order)
        pos = np.searchsorted(order, dates[inside])
        total[:, pos] += sums[:, inside]
        if has_bounds:
            np.minimum.at(d_xmin, pos, part[2][inside])
            np.maximum.at(d_xmax, pos, part[3][inside])
            np.minimum.at(d_ymin, pos, part[4][inside])
            np.maximum.at(d_ymax, pos, part[5][inside])
    n_rows = int(total[0].sum())
    if not n_dates or n_rows < min_rows:
        return dict(
            ic=None,
            se=None,
            t_stat=None,
            rows=n_rows,
            dates=n_dates,
            bootstrap_draws=0,
            finite_bootstrap_draws=0,
            insufficient_bootstrap=True,
        )
    if has_bounds and (not (d_xmax.max() > d_xmin.min()) or not (d_ymax.max() > d_ymin.min())):
        ic = None
    else:
        ic = _finite_float(correlation(total.sum(axis=1)))
    if n_dates < 2 or resamples < 2:
        return dict(
            ic=ic,
            se=None,
            t_stat=None,
            rows=n_rows,
            dates=n_dates,
            bootstrap_draws=0,
            finite_bootstrap_draws=0,
            insufficient_bootstrap=True,
        )
    rng = np.random.default_rng(seed)
    draws = rng.integers(0, n_dates, size=(resamples, n_dates))
    distinct_compositions = len({tuple(np.sort(row).tolist()) for row in draws})
    sampled = correlation(total[:, draws].sum(axis=2))
    if has_bounds:
        # Exact constant-series detection prevents floating-point rounding in sum(x^2)-sum(x)^2/n
        # from turning a constant-rank draw into a spurious finite correlation.
        draw_nonconst = (d_xmax[draws].max(axis=1) > d_xmin[draws].min(axis=1)) & (
            d_ymax[draws].max(axis=1) > d_ymin[draws].min(axis=1)
        )
        sampled = np.where(draw_nonconst, sampled, np.nan)
    finite_draws = int(np.isfinite(sampled).sum())
    se = _finite_float(np.nanstd(sampled)) if finite_draws >= 2 else None
    insufficient_bootstrap = finite_draws < resamples or distinct_compositions < 2
    if distinct_compositions < 2:
        se = None
    elif se is not None and se <= 1e-12:
        # Accept zero SE only when invariance across ALL possible date reweightings is proven:
        # (1) perfect global collinearity (|ic| == 1) with every individual date non-constant
        #     and also at ic, OR
        # (2) all five normalized per-date moments agree across every clearing date.
        counts = total[0]
        per_date = correlation(total)
        if has_bounds:
            date_nonconst = (d_xmax > d_xmin) & (d_ymax > d_ymin)
            per_date = np.where(date_nonconst, per_date, np.nan)
        collinear_invariant = bool(
            ic is not None
            and abs(ic) >= 1.0 - 1e-12
            and np.isfinite(per_date).all()
            and float(np.max(np.abs(per_date - ic))) <= 1e-12
        )
        if (counts > 0.0).all():
            norm = total[1:] / counts
            moment_invariant = bool(
                np.isfinite(norm).all() and float(np.ptp(norm, axis=1).max()) <= 1e-12
            )
        else:
            moment_invariant = False
        if collinear_invariant or moment_invariant:
            se = 0.0
        else:
            se = None
            insufficient_bootstrap = True
    t_stat = _finite_float(ic / se) if ic is not None and se is not None and se > 0.0 else None
    return dict(
        ic=ic,
        se=se,
        t_stat=t_stat,
        rows=n_rows,
        dates=n_dates,
        bootstrap_draws=int(resamples),
        finite_bootstrap_draws=finite_draws,
        insufficient_bootstrap=insufficient_bootstrap,
    )
