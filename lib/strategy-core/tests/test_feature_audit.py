import json

import numpy as np
import pytest
from strategy_core.feature_audit import find_redundancy_clusters, summarize_feature_health


def test_summarize_feature_health_statuses_and_stats():
    rng = np.random.default_rng(7)
    n = 100
    active = rng.normal(10.0, 2.5, size=n)
    active[0] = 0.0  # 1% zero share
    low_cov = np.full(n, np.nan)
    low_cov[:50] = np.linspace(-2.0, 2.0, 50)  # 50% valid -> low_coverage
    mostly_missing = np.full(n, np.nan)
    mostly_missing[:20] = np.linspace(1.0, 20.0, 20)  # 20% valid -> mostly_missing
    all_nan = np.full(n, np.nan)
    const_val = np.full(n, 42.0)
    const_with_nan = np.full(n, np.nan)
    const_with_nan[:60] = 3.14  # only 1 unique value -> dead_constant
    single_valid = np.full(n, np.nan)
    single_valid[5] = 1.0  # 1 valid row -> dead_constant
    with_inf = np.array([np.inf, -np.inf, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0])

    health = summarize_feature_health(
        {
            "active": active,
            "low_cov": low_cov,
            "mostly_missing": mostly_missing,
            "all_nan": all_nan,
            "const_val": const_val,
            "const_with_nan": const_with_nan,
            "single_valid": single_valid,
            "with_inf": with_inf,
            "empty": np.array([], dtype=np.float64),
        }
    )

    # JSON-safe check (no NaN / numpy scalars)
    json.dumps(health, allow_nan=False)

    assert health["active"]["status"] == "active"
    assert health["active"]["total_rows"] == 100
    assert health["active"]["valid_rows"] == 100
    assert health["active"]["valid_share"] == 1.0
    assert health["active"]["missing_share"] == 0.0
    assert health["active"]["zero_share"] == 0.01
    assert health["active"]["is_constant"] is False
    assert health["active"]["p05"] < health["active"]["p50"] < health["active"]["p95"]

    assert health["low_cov"]["status"] == "low_coverage"
    assert health["low_cov"]["valid_rows"] == 50
    assert health["low_cov"]["valid_share"] == 0.5
    assert health["low_cov"]["missing_share"] == 0.5

    assert health["mostly_missing"]["status"] == "mostly_missing"
    assert health["mostly_missing"]["valid_share"] == 0.2
    assert health["mostly_missing"]["missing_share"] == 0.8

    for dead_key in ("all_nan", "const_val", "const_with_nan", "single_valid", "empty"):
        assert health[dead_key]["status"] == "dead_constant"
        assert health[dead_key]["is_constant"] is True

    assert health["all_nan"]["valid_rows"] == 0
    assert health["all_nan"]["mean"] is None
    assert health["all_nan"]["std"] is None
    assert health["all_nan"]["p50"] is None
    assert health["const_val"]["std"] == 0.0
    assert health["const_val"]["unique_sample_count"] == 1

    # Inf values are treated as non-finite (missing): 8/10 = 0.80 -> active
    assert health["with_inf"]["valid_rows"] == 8
    assert health["with_inf"]["valid_share"] == 0.8
    assert health["with_inf"]["status"] == "active"


def test_summarize_feature_health_exact_boundaries():
    n = 100
    at_25 = np.full(n, np.nan)
    at_25[:25] = np.arange(25, dtype=np.float64)
    below_25 = np.full(n, np.nan)
    below_25[:24] = np.arange(24, dtype=np.float64)
    at_80 = np.full(n, np.nan)
    at_80[:80] = np.arange(80, dtype=np.float64)
    below_80 = np.full(n, np.nan)
    below_80[:79] = np.arange(79, dtype=np.float64)

    health = summarize_feature_health(
        {
            "below_25": below_25,
            "at_25": at_25,
            "below_80": below_80,
            "at_80": at_80,
        }
    )
    assert health["below_25"]["status"] == "mostly_missing"
    assert health["at_25"]["status"] == "low_coverage"
    assert health["below_80"]["status"] == "low_coverage"
    assert health["at_80"]["status"] == "active"


def test_find_redundancy_clusters_positive_negative_and_transitive():
    rng = np.random.default_rng(123)
    n = 200
    x = rng.normal(size=n)
    # Transitive chain: a <-> b (|r| > 0.94) and b <-> c (|r| > 0.94) -> single cluster of 3
    a = x + rng.normal(scale=0.1, size=n)
    b = -2.0 * x + 5.0 + rng.normal(scale=0.1, size=n)  # negative correlation with a
    c = b + rng.normal(scale=0.15, size=n)

    # Independent pair of size 2
    y = rng.normal(size=n)
    d = y + rng.normal(scale=0.05, size=n)
    e = y + rng.normal(scale=0.05, size=n)

    # Moderate peer (0.50 <= |r| < 0.90) -> top_peer populated, not redundant
    mod = 0.72 * y + rng.normal(scale=0.65, size=n)

    # Uncorrelated independent feature
    indep = rng.normal(size=n)

    # Dead / constant feature
    dead = np.full(n, 7.0)

    clusters = find_redundancy_clusters(
        {
            "a": a,
            "b": b,
            "c": c,
            "d": d,
            "e": e,
            "mod": mod,
            "indep": indep,
            "dead": dead,
        },
        threshold=0.90,
    )
    json.dumps(clusters, allow_nan=False)

    # Largest cluster (size 3) gets cluster_id 1; pair (size 2) gets cluster_id 2.
    assert clusters["a"]["cluster_id"] == 1
    assert clusters["b"]["cluster_id"] == 1
    assert clusters["c"]["cluster_id"] == 1
    assert clusters["a"]["cluster_size"] == 3
    assert clusters["a"]["redundant"] is True
    assert clusters["b"]["top_corr"] is not None
    assert abs(clusters["b"]["top_corr"]) >= 0.90
    # Signed correlation preserved: a is negatively correlated with b and c
    assert clusters["a"]["top_corr"] < -0.90

    assert clusters["d"]["cluster_id"] == 2
    assert clusters["e"]["cluster_id"] == 2
    assert clusters["d"]["cluster_size"] == 2
    assert clusters["d"]["top_peer"] == "e"
    assert clusters["d"]["top_corr"] > 0.95
    assert clusters["d"]["redundant"] is True

    assert clusters["mod"]["redundant"] is False
    assert clusters["mod"]["cluster_id"] is None
    assert clusters["mod"]["cluster_size"] == 1
    assert clusters["mod"]["top_peer"] in ("d", "e")
    assert 0.50 <= abs(clusters["mod"]["top_corr"]) < 0.90

    assert clusters["indep"]["redundant"] is False
    assert clusters["indep"]["cluster_id"] is None
    assert clusters["indep"]["cluster_size"] == 1
    assert clusters["indep"]["top_peer"] is None
    assert clusters["indep"]["top_corr"] is None

    assert clusters["dead"]["redundant"] is False
    assert clusters["dead"]["top_peer"] is None
    assert clusters["dead"]["cluster_id"] is None


def test_find_redundancy_clusters_nan_overlap_and_constant_overlap():
    rng = np.random.default_rng(42)
    n = 100
    base_x = rng.normal(size=n)
    base_y = rng.normal(size=n)

    # Only 20 overlapping finite rows (< 30) -> must NOT correlate even when identical on overlap
    x1 = np.full(n, np.nan)
    x2 = np.full(n, np.nan)
    x1[:50] = base_x[:50]
    x2[30:80] = base_x[30:80]  # overlap is indices 30..49 = 20 rows

    # 40 overlapping finite rows (>= 30) with identical signal -> must cluster
    y1 = np.full(n, np.nan)
    y2 = np.full(n, np.nan)
    y1[:60] = base_y[:60]
    y2[20:80] = base_y[20:80]  # overlap is indices 20..59 = 40 rows

    # Non-constant globally, but constant on the overlap with y1 -> must NOT correlate
    const_overlap = np.full(n, np.nan)
    const_overlap[:60] = 5.0
    const_overlap[60:] = np.arange(40, dtype=np.float64)

    clusters = find_redundancy_clusters(
        {
            "x1": x1,
            "x2": x2,
            "y1": y1,
            "y2": y2,
            "const_overlap": const_overlap,
        },
        threshold=0.90,
    )
    assert clusters["x1"]["top_peer"] is None
    assert clusters["x1"]["redundant"] is False
    assert clusters["x2"]["top_peer"] is None

    assert clusters["y1"]["top_peer"] == "y2"
    assert clusters["y1"]["top_corr"] == 1.0
    assert clusters["y1"]["redundant"] is True
    assert clusters["y1"]["cluster_id"] == clusters["y2"]["cluster_id"] == 1

    assert clusters["const_overlap"]["top_peer"] is None
    assert clusters["const_overlap"]["redundant"] is False


def test_find_redundancy_clusters_validates_inputs():
    with pytest.raises(ValueError, match="length"):
        find_redundancy_clusters({"a": [1.0, 2.0, 3.0], "b": [1.0, 2.0]})
    with pytest.raises(ValueError, match="threshold"):
        find_redundancy_clusters({"a": [1.0], "b": [2.0]}, threshold=0.0)
    with pytest.raises(ValueError, match="threshold"):
        find_redundancy_clusters({"a": [1.0], "b": [2.0]}, threshold=1.5)
