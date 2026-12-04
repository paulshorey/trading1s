"""Statistics for exploration studies on the research panel.

Minute rows that share a clearing date are far from independent, so every interval here
resamples whole clearing dates. Rank correlations are computed once on global ranks and
re-derived for each resample from per-date sums, which keeps a screen of hundreds of
pairs fast. Nothing here fits a model.
"""

import numpy as np
from scipy.stats import rankdata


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
