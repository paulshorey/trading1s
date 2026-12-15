"""Pure feature health, missingness, and pairwise redundancy cluster analysis.

Computes per-feature coverage, constant/dead detection, distribution quantiles, and
pairwise Pearson correlation clusters over sampled decision rows without touching I/O
or outcome labels.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping

import numpy as np

DEFAULT_REDUNDANCY_THRESHOLD = 0.90
MIN_PEER_CORR = 0.50
MIN_CORR_OVERLAP = 30
_CHUNK_ROWS = 65536


def _finite_float(value: float | np.floating | None) -> float | None:
    if value is None:
        return None
    f = float(value)
    return f if np.isfinite(f) else None


def _round_share(value: float, digits: int = 6) -> float:
    return round(float(value), digits)


def summarize_feature_health(values_by_name: Mapping[str, object]) -> dict[str, dict]:
    """Summarize finite coverage, zero share, variance, quantiles, and health status.

    Status rules:
    - ``"dead_constant"``: ``valid_rows == 0`` or ``is_constant``
      (``std == 0`` or ``<= 1`` unique finite value)
    - ``"mostly_missing"``: ``valid_share < 0.25``
    - ``"low_coverage"``: ``0.25 <= valid_share < 0.80``
    - ``"active"``: otherwise
    """
    out: dict[str, dict] = {}
    for name, raw in values_by_name.items():
        arr = np.asarray(raw, dtype=np.float64).ravel()
        total_rows = int(arr.size)
        finite = np.isfinite(arr)
        valid_rows = int(finite.sum())
        if total_rows > 0:
            valid_ratio = valid_rows / total_rows
            valid_share = _round_share(valid_ratio)
            missing_share = _round_share(1.0 - valid_ratio)
        else:
            valid_ratio = 0.0
            valid_share = 0.0
            missing_share = 1.0

        if valid_rows > 0:
            valid = arr[finite]
            zero_share = _round_share(float(np.mean(valid == 0.0)))
            unique_sample_count = int(np.unique(valid).size)
            mean_val = _finite_float(np.mean(valid))
            std_val = _finite_float(np.std(valid))
            q05, q50, q95 = np.percentile(valid, [5, 50, 95])
            p05 = _finite_float(q05)
            p50 = _finite_float(q50)
            p95 = _finite_float(q95)
            is_constant = bool(
                unique_sample_count <= 1
                or std_val is None
                or std_val == 0.0
                or float(valid.min()) == float(valid.max())
            )
        else:
            zero_share = None
            unique_sample_count = 0
            mean_val = None
            std_val = None
            p05 = None
            p50 = None
            p95 = None
            is_constant = True

        if valid_rows == 0 or is_constant:
            status = "dead_constant"
        elif valid_ratio < 0.25:
            status = "mostly_missing"
        elif valid_ratio < 0.80:
            status = "low_coverage"
        else:
            status = "active"

        out[name] = {
            "total_rows": total_rows,
            "valid_rows": valid_rows,
            "valid_share": valid_share,
            "missing_share": missing_share,
            "zero_share": zero_share,
            "unique_sample_count": unique_sample_count,
            "is_constant": is_constant,
            "mean": mean_val,
            "std": std_val,
            "p05": p05,
            "p50": p50,
            "p95": p95,
            "status": status,
        }
    return out


def _exact_pearson(x: np.ndarray, y: np.ndarray, min_overlap: int) -> float | None:
    """Numerically exact pairwise Pearson correlation over jointly finite entries."""
    ok = np.isfinite(x) & np.isfinite(y)
    if int(ok.sum()) < min_overlap:
        return None
    xv = x[ok]
    yv = y[ok]
    if float(xv.min()) == float(xv.max()) or float(yv.min()) == float(yv.max()):
        return None
    dx = xv - xv.mean()
    dy = yv - yv.mean()
    vx = float(np.dot(dx, dx))
    vy = float(np.dot(dy, dy))
    if vx <= 0.0 or vy <= 0.0:
        return None
    corr = float(np.dot(dx, dy) / np.sqrt(vx * vy))
    if not np.isfinite(corr):
        return None
    return float(np.clip(corr, -1.0, 1.0))


def find_redundancy_clusters(
    values_by_name: Mapping[str, object],
    *,
    threshold: float = DEFAULT_REDUNDANCY_THRESHOLD,
    min_overlap: int = MIN_CORR_OVERLAP,
    min_peer_corr: float = MIN_PEER_CORR,
) -> dict[str, dict]:
    """Compute pairwise Pearson correlation and redundancy clusters across features.

    Non-constant features with at least ``min_overlap`` jointly finite rows are correlated
    pairwise. Connected components at ``|r| >= threshold`` of size ``>= 2`` receive
    deterministic 1-based integer ``cluster_id`` labels ordered by descending cluster size
    and then alphabetically by lowest member name.
    """
    if not (0.0 < float(threshold) <= 1.0):
        raise ValueError("threshold must be in (0, 1]")
    if isinstance(min_overlap, bool) or int(min_overlap) < 2:
        raise ValueError("min_overlap must be an integer >= 2")
    threshold = float(threshold)
    min_overlap = int(min_overlap)
    peer_floor = min(float(min_peer_corr), threshold)

    names = list(values_by_name.keys())
    result: dict[str, dict] = {
        name: {
            "top_peer": None,
            "top_corr": None,
            "cluster_id": None,
            "cluster_size": 1,
            "redundant": False,
        }
        for name in names
    }
    if len(names) < 2:
        return result

    arrays: dict[str, np.ndarray] = {}
    expected_len: int | None = None
    for name in names:
        arr = np.asarray(values_by_name[name], dtype=np.float64).ravel()
        if expected_len is None:
            expected_len = int(arr.size)
        elif int(arr.size) != expected_len:
            raise ValueError(f"Feature {name!r} has length {arr.size}, expected {expected_len}")
        arrays[name] = arr

    assert expected_len is not None
    if expected_len < min_overlap:
        return result

    # Keep only non-constant features with enough finite observations.
    active_names: list[str] = []
    means: list[float] = []
    stds: list[float] = []
    for name in names:
        arr = arrays[name]
        finite = np.isfinite(arr)
        if int(finite.sum()) < min_overlap:
            continue
        valid = arr[finite]
        if float(valid.min()) == float(valid.max()):
            continue
        std = float(np.std(valid))
        if not np.isfinite(std) or std <= 0.0:
            continue
        active_names.append(name)
        means.append(float(np.mean(valid)))
        stds.append(std)

    k = len(active_names)
    if k < 2:
        return result

    # Accumulate pairwise moments in chunks of standardized columns for BLAS speed and
    # bounded peak memory even on full 12-year development samples.
    n_mat = np.zeros((k, k), dtype=np.float64)
    sx_mat = np.zeros((k, k), dtype=np.float64)
    sxx_mat = np.zeros((k, k), dtype=np.float64)
    sxy_mat = np.zeros((k, k), dtype=np.float64)

    mean_vec = np.asarray(means, dtype=np.float64)
    std_vec = np.asarray(stds, dtype=np.float64)

    for start in range(0, expected_len, _CHUNK_ROWS):
        stop = min(expected_len, start + _CHUNK_ROWS)
        width = stop - start
        raw_chunk = np.empty((width, k), dtype=np.float64)
        for j, name in enumerate(active_names):
            raw_chunk[:, j] = arrays[name][start:stop]
        mask = np.isfinite(raw_chunk)
        w = mask.astype(np.float64)
        zc = np.where(mask, (raw_chunk - mean_vec) / std_vec, 0.0)
        n_mat += w.T @ w
        sx_mat += zc.T @ w
        sxx_mat += (zc * zc).T @ w
        sxy_mat += zc.T @ zc

    sy_mat = sx_mat.T
    syy_mat = sxx_mat.T
    with np.errstate(divide="ignore", invalid="ignore"):
        cov = sxy_mat - (sx_mat * sy_mat) / n_mat
        vx = sxx_mat - (sx_mat * sx_mat) / n_mat
        vy = syy_mat - (sy_mat * sy_mat) / n_mat
        valid_pair = (
            (n_mat >= min_overlap)
            & (sxx_mat > 0.0)
            & (syy_mat > 0.0)
            & (vx > 1e-12 * sxx_mat)
            & (vy > 1e-12 * syy_mat)
        )
        corr = np.where(valid_pair, cov / np.sqrt(np.maximum(vx * vy, 0.0)), np.nan)
    np.fill_diagonal(corr, np.nan)
    corr = np.clip(corr, -1.0, 1.0)

    # Verify high-correlation pairs with exact locally-centered Pearson to guard against
    # extreme non-overlapping outliers affecting global standardization.
    verify_floor = max(0.0, peer_floor - 0.05)
    high_i, high_j = np.where(np.isfinite(corr) & (np.abs(corr) >= verify_floor))
    for i, j in zip(high_i.tolist(), high_j.tolist(), strict=True):
        if i >= j:
            continue
        exact = _exact_pearson(arrays[active_names[i]], arrays[active_names[j]], min_overlap)
        val = np.nan if exact is None else exact
        corr[i, j] = val
        corr[j, i] = val

    # Record strongest peer per active feature (if |r| >= peer_floor).
    adj: list[list[int]] = [[] for _ in range(k)]
    for i in range(k):
        best_j: int | None = None
        best_abs = -1.0
        best_r = 0.0
        for j in range(k):
            if i == j:
                continue
            r = corr[i, j]
            if not np.isfinite(r):
                continue
            abs_r = abs(float(r))
            if abs_r >= threshold:
                adj[i].append(j)
            if abs_r >= peer_floor and (
                abs_r > best_abs
                or (
                    abs_r == best_abs
                    and best_j is not None
                    and active_names[j] < active_names[best_j]
                )
            ):
                best_abs = abs_r
                best_r = float(r)
                best_j = j
        if best_j is not None:
            result[active_names[i]]["top_peer"] = active_names[best_j]
            result[active_names[i]]["top_corr"] = round(best_r, 4)

    # Connected components at |r| >= threshold.
    visited = [False] * k
    components: list[list[int]] = []
    for start_idx in range(k):
        if visited[start_idx] or not adj[start_idx]:
            continue
        comp: list[int] = []
        queue = deque([start_idx])
        visited[start_idx] = True
        while queue:
            cur = queue.popleft()
            comp.append(cur)
            for nxt in adj[cur]:
                if not visited[nxt]:
                    visited[nxt] = True
                    queue.append(nxt)
        if len(comp) >= 2:
            components.append(comp)

    components.sort(key=lambda comp: (-len(comp), min(active_names[idx] for idx in comp)))
    for cid, comp in enumerate(components, start=1):
        size = len(comp)
        for idx in comp:
            entry = result[active_names[idx]]
            entry["cluster_id"] = cid
            entry["cluster_size"] = size
            entry["redundant"] = True

    return result
