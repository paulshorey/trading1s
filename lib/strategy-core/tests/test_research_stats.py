"""Date-resampled statistics used by the exploration studies."""

import numpy as np
from strategy_core import research_stats as stats


def columns(rows=40_000, days=200, strength=0.3, seed=11):
    rng = np.random.default_rng(seed)
    dates = np.repeat(np.arange(days), rows // days)
    x = rng.normal(size=rows)
    y = strength * x + rng.normal(size=rows)
    return x, y, dates


def test_a_pooled_rank_correlation_matches_a_direct_one_and_reports_its_error():
    x, y, dates = columns()
    direct = np.corrcoef(np.argsort(np.argsort(x)), np.argsort(np.argsort(y)))[0, 1]
    found = stats.pooled_correlation([stats.ranked_sums(x, y, dates)])
    assert abs(found["ic"] - direct) < 1e-9
    assert found["rows"] == len(x) and found["dates"] == 200
    assert 0.002 < found["se"] < 0.02  # about 1 / sqrt(rows) for independent rows
    # Two products pool by date, and an era keeps only its dates.
    other = columns(seed=12)
    both = stats.pooled_correlation([stats.ranked_sums(*columns()), stats.ranked_sums(*other)])
    assert both["rows"] == 2 * len(x) and both["dates"] == 200
    early = stats.pooled_correlation([stats.ranked_sums(x, y, dates)], keep=lambda d: d < 100)
    assert early["dates"] == 100 and abs(early["ic"] - direct) < 0.03


def test_dependence_inside_a_date_widens_the_error():
    rng = np.random.default_rng(5)
    days, per = 200, 200
    dates = np.repeat(np.arange(days), per)
    shared = np.repeat(rng.normal(size=days), per)  # one shock per date, seen by every row
    x = shared + 0.2 * rng.normal(size=days * per)
    y = shared + 0.2 * rng.normal(size=days * per)
    found = stats.pooled_correlation([stats.ranked_sums(x, y, dates)])
    independent = (1 - found["ic"] ** 2) / np.sqrt(days * per)
    assert found["se"] > 5 * independent  # far wider than independent rows would give
    mean = stats.mean_by_date(shared, dates)
    assert mean["se"] > 5 * shared.std() / np.sqrt(days * per)
    assert stats.ranked_sums(x[:500], y[:500], dates[:500]) is None  # too few rows to rank


def test_missing_values_drop_only_their_own_rows():
    x, y, dates = columns()
    x[::7] = np.nan
    found = stats.pooled_correlation([stats.ranked_sums(x, y, dates)])
    assert found["rows"] == int((~np.isnan(x)).sum())
    values = np.array([1.0, np.nan, 3.0, 5.0])
    assert stats.mean_by_date(values, np.array([1, 1, 2, 2]))["mean"] == 3.0


def test_scores_and_walk_forward_folds():
    outcome = np.array([0.0, 1.0, 1.0, 0.0])
    assert stats.brier(np.full(4, 0.5), outcome) == 0.25
    assert stats.r_squared(outcome, outcome, np.full(4, 0.5)) == 1.0
    assert stats.r_squared(np.full(4, 0.5), outcome, np.full(4, 0.5)) == 0.0
    years = [2010, 2011, 2012, 2013, 2014, 2015, 2016]
    folds = stats.walk_forward_years(years, first_test=2013, minimum_train=4)
    assert folds == [
        ([2010, 2011, 2012, 2013], 2014),
        ([2010, 2011, 2012, 2013, 2014], 2015),
        ([2010, 2011, 2012, 2013, 2014, 2015], 2016),
    ]
    assert all(max(train) < test for train, test in folds)  # only earlier years train
