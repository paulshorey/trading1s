"""Models, causal lagged feature builders, and bracket labels on one-second decisions."""

import itertools
import math
from dataclasses import dataclass

import numpy as np
from numba import njit

ALPHA = 1.0

# Exit reason codes returned by `forward_bracket`.
EXIT_TARGET = np.int8(1)
EXIT_TIME = np.int8(0)
EXIT_STOP = np.int8(-1)
EXIT_NONE = np.int8(-2)

# Default regularized HistGradientBoosting hyperparameters (aligned with research studies).
GBDT_DEFAULTS = dict(
    max_iter=200,
    learning_rate=0.05,
    max_depth=5,
    min_samples_leaf=200,
    l2_regularization=1.0,
    early_stopping=False,
)


class RidgeAccumulator:
    """Expanding centered-moment accumulator shared by single-split and walk-forward ridge."""

    def __init__(self, width):
        self.width = int(width)
        self.count = 0
        self.mean = np.zeros(self.width + 1, dtype=np.float64)
        self.products = np.zeros((self.width + 1, self.width + 1), dtype=np.float64)

    def add(self, inputs, target):
        n = len(target)
        if not n:
            return
        batch = np.column_stack((inputs, target)).astype(np.float64, copy=True)
        center = batch.mean(axis=0)
        batch -= center
        delta = center - self.mean
        self.products += batch.T @ batch + np.outer(delta, delta) * (
            self.count * n / (self.count + n)
        )
        self.count += n
        self.mean += delta * (n / self.count)

    def solve(self):
        if self.count < 2:
            raise ValueError("Fitting needs at least two eligible training examples")
        scale = np.sqrt(self.products.diagonal()[:-1] / self.count)
        scale[scale == 0] = 1
        design = self.products[:-1, :-1] / np.outer(scale, scale)
        weights = np.linalg.solve(
            design + ALPHA * np.eye(self.width), self.products[:-1, -1] / scale
        )
        return self.count, dict(
            center=self.mean[:-1].tolist(),
            scale=scale.tolist(),
            coefficients=weights.tolist(),
            intercept_ticks=float(self.mean[-1]),
        )


def fit(batches, width):
    """Fit standardized inputs from daily (inputs, target) batches.

    Merge centered cross products rather than storing the sample matrix. The
    last column tracks the target mean and its covariance with each input.
    """
    acc = RidgeAccumulator(width)
    for inputs, target in batches:
        acc.add(inputs, target)
    return acc.solve()


def predict(model, inputs):
    return (inputs - model["center"]) / model["scale"] @ model["coefficients"] + model[
        "intercept_ticks"
    ]


def validate_lags(lags):
    """Validate and normalize a non-empty sequence of distinct non-negative integer lags."""
    raw = tuple(lags)
    if not raw:
        raise ValueError("Lags must be a non-empty sequence of non-negative integers")
    out = []
    for lag in raw:
        if isinstance(lag, bool) or not isinstance(lag, (int, np.integer)) or int(lag) < 0:
            raise ValueError(f"Lag must be a non-negative integer, got {lag!r}")
        out.append(int(lag))
    if len(set(out)) != len(out):
        raise ValueError(f"Lags must be distinct, got {out!r}")
    return tuple(out)


def lagged_feature_names(columns, lags):
    """Canonical lagged feature names (e.g. `rsi_15`, `rsi_15@lag60s`, `rsi_15@lag300s`)."""
    checked = validate_lags(lags)
    names = []
    for col in columns:
        for lag in checked:
            names.append(col if lag == 0 else f"{col}@lag{lag}s")
    return names


def build_lagged_matrix(values_by_col, columns, lags, indices):
    """Build a strictly causal same-day lagged feature matrix and canonical column names.

    For each column in `columns` and non-negative integer `lag` in `lags`, reads row
    `idx - lag` strictly within the supplied day arrays (never peeking ahead and never
    wrapping around negative indices; rows with `idx < lag` are filled with `np.nan`).
    `indices` may be a 1D integer index array or a boolean mask over the day.
    """
    cols = list(columns)
    checked_lags = validate_lags(lags)
    names = lagged_feature_names(cols, checked_lags)

    idx_arr = np.asarray(indices)
    if idx_arr.ndim != 1:
        raise ValueError("indices must be a 1D index array or boolean mask")
    if idx_arr.dtype == bool:
        idx = np.flatnonzero(idx_arr).astype(np.int64, copy=False)
    else:
        idx = idx_arr.astype(np.int64, copy=False)

    n_rows = len(idx)
    n_cols = len(names)
    if not cols:
        return np.empty((n_rows, 0), dtype=np.float64), names

    day_len = len(values_by_col[cols[0]])
    for col in cols[1:]:
        if len(values_by_col[col]) != day_len:
            raise ValueError(f"Column {col!r} length does not match day length {day_len}")
    if idx_arr.dtype == bool and len(idx_arr) != day_len:
        raise ValueError("Boolean indices length must match day length")
    if n_rows and (int(idx.min()) < 0 or int(idx.max()) >= day_len):
        raise IndexError("Selected row indices are out of bounds for the day")

    matrix = np.full((n_rows, n_cols), np.nan, dtype=np.float64)
    if not n_rows:
        return matrix, names

    out_col = 0
    for col in cols:
        series = np.asarray(values_by_col[col], dtype=np.float64)
        for lag in checked_lags:
            shifted = idx - lag
            valid = shifted >= 0
            if valid.any():
                matrix[valid, out_col] = series[shifted[valid]]
            out_col += 1
    return matrix, names


@njit(cache=True)
def _quantize_ticks_scalar(distance):
    rounded = round(distance)
    return rounded if rounded >= 1 else 1


@njit(cache=True)
def _evaluate_bracket_bar_njit(
    side, bar_open, bar_high, bar_low, has_stop, stop_px, has_target, target_px
):
    """Evaluate one bar against standing stop/target levels.

    Checks the opening print before applying the conservative stop-first tie-break
    to intrabar high/low extremes, matching `strategy_core.bar_simulator.bracket`.
    Returns `(exit_reason, fill_price, ambiguous, at_open)`.
    """
    if has_stop and side * (bar_open - stop_px) <= 0.0:
        return np.int8(-1), bar_open, False, True
    if has_target and side * (bar_open - target_px) >= 0.0:
        return np.int8(1), bar_open, False, True

    adverse = bar_low if side > 0 else bar_high
    favorable = bar_high if side > 0 else bar_low
    stop_hit = has_stop and side * (adverse - stop_px) <= 0.0
    target_hit = has_target and side * (favorable - target_px) >= 0.0
    if stop_hit:
        return np.int8(-1), stop_px, target_hit, False
    if target_hit:
        return np.int8(1), target_px, False, False
    return np.int8(-2), 0.0, False, False


def quantize_ticks(distance):
    """Round a positive tick distance to the nearest whole tick, floored at 1 tick."""
    return max(1, round(float(distance)))


def horizon_vol_ticks(vol_ticks, horizon):
    """Scale 1-minute volatility in ticks to `horizon` seconds, floored at 1 tick."""
    return max(1.0, float(vol_ticks) * math.sqrt(horizon / 60.0))


def horizon_vol_scale(vol_ticks, horizon):
    """Vectorized horizon-scaled volatility in ticks with 1-tick floor; NaN where invalid."""
    vol = np.asarray(vol_ticks, dtype=np.float64)
    return np.where(
        np.isfinite(vol) & (vol > 0.0),
        np.maximum(1.0, vol * math.sqrt(horizon / 60.0)),
        np.nan,
    )


def bracket_scale_and_distances(vol_ticks, horizon, stop_vol, target_vol):
    """Vectorized `(scale, stop_dist, target_dist)` matching core horizon-vol quantization."""
    scale = horizon_vol_scale(vol_ticks, horizon)
    stop_dist = np.where(
        np.isfinite(scale), np.maximum(1.0, np.rint(float(stop_vol) * scale)), np.nan
    )
    target_dist = np.where(
        np.isfinite(scale), np.maximum(1.0, np.rint(float(target_vol) * scale)), np.nan
    )
    return scale, stop_dist, target_dist


def bracket_distances_ticks(vol_ticks, horizon, stop_vol, target_vol):
    """Volatility-scaled stop and target distances quantized to whole ticks (min 1 tick)."""
    scale = horizon_vol_ticks(vol_ticks, horizon)
    stop_dist = quantize_ticks(float(stop_vol) * scale) if stop_vol is not None else None
    target_dist = quantize_ticks(float(target_vol) * scale) if target_vol is not None else None
    return stop_dist, target_dist


def breakeven_distance_ticks(vol_ticks, horizon, breakeven_vol):
    """Volatility-scaled break-even trigger distance quantized to whole ticks (min 1 tick)."""
    if breakeven_vol is None:
        return None
    scale = horizon_vol_ticks(vol_ticks, horizon)
    return quantize_ticks(float(breakeven_vol) * scale)


def evaluate_bracket_bar(side, bar_open, bar_high, bar_low, stop_px, target_px):
    """Shared open-first, conservative-intrabar bracket bar trigger rule.

    Returns `(exit_reason, fill_price, ambiguous, phase)` where `exit_reason` is one of
    `EXIT_STOP`, `EXIT_TARGET`, or `EXIT_NONE`, and `phase` is `"open"`, `"intrabar"`,
    or `None`.
    """
    reason, fill_px, ambig, at_open = _evaluate_bracket_bar_njit(
        int(side),
        float(bar_open),
        float(bar_high),
        float(bar_low),
        stop_px is not None,
        0.0 if stop_px is None else float(stop_px),
        target_px is not None,
        0.0 if target_px is None else float(target_px),
    )
    phase = None if reason == np.int8(-2) else ("open" if at_open else "intrabar")
    return np.int8(reason), float(fill_px), bool(ambig), phase


def bracket_trade_pnl(side, entry_price, exit_price, tick, cost):
    """Compute `(gross_ticks, net_ticks)` for one closed bracket trade."""
    gross = float(side) * (float(exit_price) - float(entry_price)) / float(tick)
    return float(gross), float(gross - float(cost))


def step_bracket_position(
    side,
    bar_open,
    bar_high,
    bar_low,
    entry_price,
    active_stop_price,
    target_price,
    breakeven_trigger=None,
    breakeven_armed=False,
):
    """Advance one open bracket position by one bar.

    Checks standing stop/target triggers first via `evaluate_bracket_bar`; if still open,
    evaluates causal break-even arming for subsequent bars.
    Returns `(exit_reason, fill_price, ambiguous, phase, next_stop_price, next_be_armed)`.
    """
    reason_code, fill_px, ambiguous, phase = evaluate_bracket_bar(
        side, bar_open, bar_high, bar_low, active_stop_price, target_price
    )
    if reason_code != EXIT_NONE:
        reason = "stop" if reason_code == EXIT_STOP else "target"
        return reason, fill_px, ambiguous, phase, active_stop_price, bool(breakeven_armed)

    next_stop = active_stop_price
    next_armed = bool(breakeven_armed)
    if breakeven_trigger is not None and not next_armed:
        reached_be = (
            float(bar_high) >= float(breakeven_trigger)
            if side > 0
            else float(bar_low) <= float(breakeven_trigger)
        )
        if reached_be:
            next_armed = True
            next_stop = entry_price
    return None, 0.0, False, None, next_stop, next_armed


@njit(cache=True)
def _forward_bracket_kernel(
    raw, eligible, vol_ticks, horizon, stop_vol, target_vol, sides, tick, candidates
):
    n = len(eligible)
    hit_target = np.full(n, np.nan, dtype=np.float64)
    pnl_ticks = np.full(n, np.nan, dtype=np.float64)
    exit_reason = np.full(n, np.int8(-2), dtype=np.int8)
    ambiguous = np.zeros(n, dtype=np.bool_)

    if horizon >= n:
        return hit_target, pnl_ticks, exit_reason, ambiguous

    gaps = np.zeros(n + 1, dtype=np.int64)
    for k in range(n):
        gaps[k + 1] = gaps[k] + (0 if eligible[k] else 1)

    sqrt_scale = math.sqrt(horizon / 60.0)
    limit = n - horizon
    for i in range(limit):
        if not candidates[i]:
            continue
        way = sides[i]
        if way == 0:
            continue
        if gaps[i + horizon + 1] != gaps[i]:
            continue
        if raw[i, 4] <= 0 or raw[i + horizon, 4] <= 0:
            continue
        vol = vol_ticks[i]
        if not np.isfinite(vol) or vol <= 0.0:
            continue

        scale = vol * sqrt_scale
        if scale < 1.0:
            scale = 1.0
        stop_dist = float(_quantize_ticks_scalar(stop_vol * scale))
        target_dist = float(_quantize_ticks_scalar(target_vol * scale))

        entry_px = float(raw[i, 3])
        if way > 0:
            stop_px = entry_px - stop_dist * tick
            target_px = entry_px + target_dist * tick
        else:
            stop_px = entry_px + stop_dist * tick
            target_px = entry_px - target_dist * tick

        decided = False
        for j in range(i + 1, i + horizon + 1):
            if raw[j, 4] <= 0:
                continue
            reason, fill_px, ambig, _ = _evaluate_bracket_bar_njit(
                way,
                float(raw[j, 0]),
                float(raw[j, 1]),
                float(raw[j, 2]),
                True,
                stop_px,
                True,
                target_px,
            )
            if reason != np.int8(-2):
                ambiguous[i] = ambig
                hit_target[i] = 1.0 if reason == np.int8(1) else 0.0
                pnl_ticks[i] = way * (fill_px - entry_px) / tick
                exit_reason[i] = reason
                decided = True
                break

        if not decided:
            exit_px = float(raw[i + horizon, 3])
            hit_target[i] = 0.0
            pnl_ticks[i] = way * (exit_px - entry_px) / tick
            exit_reason[i] = np.int8(0)

    return hit_target, pnl_ticks, exit_reason, ambiguous


def forward_bracket(
    raw, eligible, vol_ticks, horizon, stop_vol, target_vol, side, tick, *, candidates=None
):
    """Strictly causal same-day close-based volatility-scaled bracket excursion labels (no fills).

    Measures two-sided first-passage outcomes starting at the decision close `raw[i, 3]`
    over `(i, i + horizon]`, timing out at `raw[i + horizon, 3]`. Requires full eligible
    coverage across `[i, i + horizon]`, observed entry and horizon endpoint bars
    (`raw[:, 4] > 0`), and positive finite `vol_ticks[i]`. Stop and target distances scale
    from `max(1.0, vol_ticks * sqrt(horizon / 60))` and round to whole ticks (nearest
    integer, floored at 1 tick) so barrier levels lie on the delivery's tick grid. Each
    printed bar checks its opening print against both barriers first (filling at open with
    `ambiguous=False` if the open already crossed a barrier); otherwise intrabar high/low
    touches use conservative stop-first resolution and mark simultaneous touches
    `ambiguous=True`. When `candidates` (boolean mask of length `n`) is given, only marked
    rows are scanned while preserving full coverage checks across `[i, i + horizon]`.

    Returns `(hit_target, pnl_ticks, exit_reason, ambiguous)`.
    """
    raw_arr = np.ascontiguousarray(raw, dtype=np.int64)
    elig_arr = np.ascontiguousarray(eligible, dtype=np.bool_)
    vol_arr = np.ascontiguousarray(vol_ticks, dtype=np.float64)
    n = len(elig_arr)
    if raw_arr.ndim != 2 or raw_arr.shape != (n, 6):
        raise ValueError("raw must have shape (n, 6)")
    if len(vol_arr) != n:
        raise ValueError("vol_ticks length must match raw")
    if isinstance(horizon, bool) or not isinstance(horizon, (int, np.integer)) or int(horizon) <= 0:
        raise ValueError("horizon must be a positive integer")
    if not np.isfinite(stop_vol) or stop_vol <= 0 or not np.isfinite(target_vol) or target_vol <= 0:
        raise ValueError("stop_vol and target_vol must be positive finite numbers")
    if not np.isfinite(tick) or tick <= 0:
        raise ValueError("tick must be a positive finite number")

    if np.ndim(side) == 0:
        if isinstance(side, (bool, np.bool_)) or side not in (-1, 1):
            raise ValueError("side must be -1 or +1")
        sides = np.full(n, int(side), dtype=np.int8)
    else:
        raw_sides = np.asarray(side)
        if (
            raw_sides.shape != (n,)
            or np.issubdtype(raw_sides.dtype, np.bool_)
            or not np.issubdtype(raw_sides.dtype, np.number)
            or not ((raw_sides == -1) | (raw_sides == 0) | (raw_sides == 1)).all()
        ):
            raise ValueError("side array must have length n with values in {-1, 0, 1}")
        sides = np.ascontiguousarray(raw_sides, dtype=np.int8)

    if candidates is None:
        cand_arr = np.ones(n, dtype=np.bool_)
    else:
        cand_arr = np.ascontiguousarray(candidates, dtype=np.bool_)
        if cand_arr.shape != (n,):
            raise ValueError("candidates mask must have shape (n,)")

    return _forward_bracket_kernel(
        raw_arr,
        elig_arr,
        vol_arr,
        int(horizon),
        float(stop_vol),
        float(target_vol),
        sides,
        float(tick),
        cand_arr,
    )


@dataclass
class FittedGBDT:
    """HistGradientBoosting wrapper handling all-NaN columns and constant targets."""

    kind: str
    estimator: object | None
    active_columns: np.ndarray
    width: int
    params: dict
    constant_value: float | None = None


def _prepare_gbdt_inputs(x, y):
    x_arr = np.asarray(x, dtype=np.float64)
    y_arr = np.asarray(y, dtype=np.float64)
    if x_arr.ndim != 2:
        raise ValueError("x_train must be a 2D array")
    if y_arr.ndim != 1 or len(y_arr) != len(x_arr):
        raise ValueError("y_train must be a 1D array matching x_train rows")
    if x_arr.shape[1] == 0:
        raise ValueError("x_train must have at least one feature column")
    known = np.isfinite(y_arr)
    if int(known.sum()) < 2:
        raise ValueError("Fitting needs at least two eligible training examples")
    return x_arr[known], y_arr[known]


GBDT_MAX_SEED = 2**32 - 1


def _gbdt_params(n_samples, seed, overrides):
    if isinstance(seed, (bool, np.bool_)) or not isinstance(seed, (int, np.integer)):
        raise ValueError("seed must be an integer between 0 and 2**32 - 1")
    seed_int = int(seed)
    if seed_int < 0 or seed_int > GBDT_MAX_SEED:
        raise ValueError("seed must be an integer between 0 and 2**32 - 1")
    params = dict(GBDT_DEFAULTS)
    params["random_state"] = seed_int
    if "min_samples_leaf" not in overrides:
        params["min_samples_leaf"] = min(params["min_samples_leaf"], max(2, n_samples // 10))
    params.update(overrides)
    return params


def fit_gbdt_regressor(x_train, y_train, *, seed=2026, **kwargs):
    """Fit a regularized HistGradientBoostingRegressor on finite training targets."""
    from sklearn.ensemble import HistGradientBoostingRegressor

    x_clean, y_clean = _prepare_gbdt_inputs(x_train, y_train)
    active = ~np.isnan(x_clean).all(axis=0)
    params = _gbdt_params(len(y_clean), seed, kwargs)
    if not active.any():
        return FittedGBDT(
            kind="gbdt_regressor",
            estimator=None,
            active_columns=active,
            width=x_clean.shape[1],
            params=params,
            constant_value=float(np.mean(y_clean)),
        )
    estimator = HistGradientBoostingRegressor(**params)
    estimator.fit(x_clean[:, active], y_clean)
    return FittedGBDT(
        kind="gbdt_regressor",
        estimator=estimator,
        active_columns=active,
        width=x_clean.shape[1],
        params=params,
    )


def predict_gbdt_regressor(model, x):
    """Predict continuous targets from a fitted GBDT regressor."""
    x_arr = np.asarray(x, dtype=np.float64)
    if x_arr.ndim != 2 or x_arr.shape[1] != model.width:
        raise ValueError(f"Expected 2D input with {model.width} columns")
    if len(x_arr) == 0:
        return np.empty(0, dtype=np.float64)
    if model.estimator is None:
        return np.full(len(x_arr), float(model.constant_value), dtype=np.float64)
    return np.asarray(model.estimator.predict(x_arr[:, model.active_columns]), dtype=np.float64)


def fit_gbdt_classifier(x_train, y_train, *, seed=2026, **kwargs):
    """Fit a regularized HistGradientBoostingClassifier on binary `{0, 1}` targets."""
    from sklearn.ensemble import HistGradientBoostingClassifier

    x_clean, y_clean = _prepare_gbdt_inputs(x_train, y_train)
    binary = (y_clean > 0.5).astype(np.int8)
    active = ~np.isnan(x_clean).all(axis=0)
    params = _gbdt_params(len(binary), seed, kwargs)
    classes = np.unique(binary)
    if not active.any() or len(classes) < 2:
        return FittedGBDT(
            kind="gbdt_classifier",
            estimator=None,
            active_columns=active,
            width=x_clean.shape[1],
            params=params,
            constant_value=float(binary.mean()),
        )
    estimator = HistGradientBoostingClassifier(**params)
    estimator.fit(x_clean[:, active], binary)
    return FittedGBDT(
        kind="gbdt_classifier",
        estimator=estimator,
        active_columns=active,
        width=x_clean.shape[1],
        params=params,
    )


def predict_gbdt_proba(model, x):
    """Predict positive-class probabilities in `[0.0, 1.0]` from a fitted GBDT classifier."""
    x_arr = np.asarray(x, dtype=np.float64)
    if x_arr.ndim != 2 or x_arr.shape[1] != model.width:
        raise ValueError(f"Expected 2D input with {model.width} columns")
    if len(x_arr) == 0:
        return np.empty(0, dtype=np.float64)
    if model.estimator is None:
        return np.full(len(x_arr), float(model.constant_value), dtype=np.float64)
    proba = np.asarray(
        model.estimator.predict_proba(x_arr[:, model.active_columns])[:, 1], dtype=np.float64
    )
    return np.clip(proba, 0.0, 1.0)


def _average_ranks(values):
    """Compute 1-based average ranks in pure NumPy (matching `scipy.stats.rankdata`)."""
    arr = np.asarray(values, dtype=np.float64)
    n = len(arr)
    order = np.argsort(arr, kind="mergesort")
    sorted_vals = arr[order]
    ranks = np.empty(n, dtype=np.float64)
    change = np.empty(n + 1, dtype=bool)
    change[0] = True
    change[n] = True
    if n > 1:
        change[1:n] = sorted_vals[1:] != sorted_vals[:-1]
    edges = np.flatnonzero(change)
    for start, stop in itertools.pairwise(edges):
        ranks[order[start:stop]] = 0.5 * (start + stop + 1)
    return ranks


def _spearman(x, y):
    if len(x) < 2:
        return None
    rx = _average_ranks(x)
    ry = _average_ranks(y)
    rx = rx - rx.mean()
    ry = ry - ry.mean()
    denom = float(np.sqrt((rx @ rx) * (ry @ ry)))
    if denom <= 0.0 or not np.isfinite(denom):
        return None
    corr = float((rx @ ry) / denom)
    return corr if np.isfinite(corr) else None


def regression_metrics(y_true, pred, baseline_mean):
    """Compute regression quality against a constant or per-row baseline forecast."""
    y = np.asarray(y_true, dtype=np.float64)
    p = np.asarray(pred, dtype=np.float64)
    b = np.broadcast_to(np.asarray(baseline_mean, dtype=np.float64), y.shape)
    ok = np.isfinite(y) & np.isfinite(p) & np.isfinite(b)
    if not ok.any():
        raise ValueError("Regression metrics require at least one finite observation")
    y, p, b = y[ok], p[ok], b[ok]
    err = p - y
    base_err = b - y
    mse = float(np.mean(err * err))
    base_mse = float(np.mean(base_err * base_err))
    return dict(
        count=len(y),
        mae=float(np.mean(np.abs(err))),
        rmse=float(np.sqrt(mse)),
        spearman=_spearman(p, y),
        r2=float(1.0 - mse / base_mse) if base_mse > 0.0 else None,
        baseline_mae=float(np.mean(np.abs(base_err))),
        baseline_rmse=float(np.sqrt(base_mse)),
    )


def classification_metrics(y_true, proba, prevalence, *, bins=10):
    """Compute Brier score, log loss, prevalence baselines, and calibration bins."""
    y = np.asarray(y_true, dtype=np.float64)
    p = np.asarray(proba, dtype=np.float64)
    prev = np.broadcast_to(np.asarray(prevalence, dtype=np.float64), y.shape)
    ok = np.isfinite(y) & np.isfinite(p) & np.isfinite(prev)
    if not ok.any():
        raise ValueError("Classification metrics require at least one finite observation")
    y = (y[ok] > 0.5).astype(np.float64)
    p = np.clip(p[ok], 0.0, 1.0)
    prev = np.clip(prev[ok], 0.0, 1.0)

    eps = 1e-15
    p_clip = np.clip(p, eps, 1.0 - eps)
    prev_clip = np.clip(prev, eps, 1.0 - eps)

    brier = float(np.mean((p - y) ** 2))
    baseline_brier = float(np.mean((prev - y) ** 2))
    log_loss = float(-np.mean(y * np.log(p_clip) + (1.0 - y) * np.log(1.0 - p_clip)))
    baseline_log_loss = float(-np.mean(y * np.log(prev_clip) + (1.0 - y) * np.log(1.0 - prev_clip)))

    edges = np.linspace(0.0, 1.0, int(bins) + 1)
    calibration = []
    for k in range(int(bins)):
        lo, hi = float(edges[k]), float(edges[k + 1])
        in_bin = (p >= lo) & (p <= hi) if k == int(bins) - 1 else (p >= lo) & (p < hi)
        c = int(in_bin.sum())
        calibration.append(
            dict(
                low=round(lo, 6),
                high=round(hi, 6),
                count=c,
                mean_predicted=float(p[in_bin].mean()) if c else None,
                observed_rate=float(y[in_bin].mean()) if c else None,
            )
        )

    return dict(
        count=len(y),
        brier=brier,
        log_loss=log_loss,
        baseline_brier=baseline_brier,
        baseline_log_loss=baseline_log_loss,
        brier_skill=float(1.0 - brier / baseline_brier) if baseline_brier > 0.0 else None,
        log_loss_skill=float(1.0 - log_loss / baseline_log_loss)
        if baseline_log_loss > 0.0
        else None,
        prevalence=float(prev.mean()),
        actual_rate=float(y.mean()),
        mean_predicted=float(p.mean()),
        calibration_bins=calibration,
    )


def bracket_payoff_day_stats(y, pnl, scale, stop_dist, target_dist):
    """Compute compact sufficient statistics for conditional bracket payoffs on one day."""
    y_arr = np.asarray(y, dtype=np.float64)
    n = len(y_arr)
    if not n:
        return (0, 0.0, 0, 0.0, 0.0, 0.0, 0)
    pnl_arr = np.asarray(pnl, dtype=np.float64)
    scale_arr = np.asarray(scale, dtype=np.float64)
    stop_arr = np.asarray(stop_dist, dtype=np.float64)
    target_arr = np.asarray(target_dist, dtype=np.float64)
    hit_mask = y_arr > 0.5
    miss_mask = ~hit_mask
    return (
        int(hit_mask.sum()),
        float(np.sum(pnl_arr[hit_mask] / scale_arr[hit_mask])),
        int(miss_mask.sum()),
        float(np.sum(pnl_arr[miss_mask] / scale_arr[miss_mask])),
        float(np.sum(target_arr / scale_arr)),
        float(np.sum(stop_arr / scale_arr)),
        int(n),
    )


def bracket_payoff_params_from_stats(stats_list):
    """Reconstruct `(prevalence, hit_payoff_per_vol, miss_payoff_per_vol)` from daily stats."""
    hc = sum(s[0] for s in stats_list)
    hs = sum(s[1] for s in stats_list)
    mc = sum(s[2] for s in stats_list)
    ms = sum(s[3] for s in stats_list)
    tr = sum(s[4] for s in stats_list)
    sr = sum(s[5] for s in stats_list)
    tn = sum(s[6] for s in stats_list)
    if tn <= 0:
        raise ValueError("Bracket payoff estimation requires at least one training example")
    prevalence = float(hc / tn)
    hit_payoff_per_vol = float(hs / hc) if hc > 0 else float(tr / tn)
    miss_payoff_per_vol = float(ms / mc) if mc > 0 else float(-sr / tn)
    return prevalence, hit_payoff_per_vol, miss_payoff_per_vol


def bracket_payoff_params(y_train, pnl_train, scale_train, stop_dist_train, target_dist_train):
    """Estimate causal per-horizon-vol conditional payoffs from training bracket outcomes."""
    _, hit_payoff_per_vol, miss_payoff_per_vol = bracket_payoff_params_from_stats(
        [
            bracket_payoff_day_stats(
                y_train, pnl_train, scale_train, stop_dist_train, target_dist_train
            )
        ]
    )
    return hit_payoff_per_vol, miss_payoff_per_vol


def bracket_expected_gross(proba, scale, hit_payoff_per_vol, miss_payoff_per_vol):
    """Compute causal expected gross ticks from target-hit probabilities and conditional payoffs."""
    p = np.asarray(proba, dtype=np.float64)
    s = np.asarray(scale, dtype=np.float64)
    return s * (p * float(hit_payoff_per_vol) + (1.0 - p) * float(miss_payoff_per_vol))


def bracket_payoff_summary(
    expected_gross,
    y_true,
    pnl_ticks,
    exit_reason,
    ambiguous,
    cost,
    *,
    hit_payoff_per_vol=None,
    miss_payoff_per_vol=None,
):
    """Summarize cost-adjusted expected and realized bracket outcomes and positive-EV filter."""
    exp_gross = np.asarray(expected_gross, dtype=np.float64)
    exp_net = exp_gross - float(cost)
    real_gross = np.asarray(pnl_ticks, dtype=np.float64)
    real_net = real_gross - float(cost)
    y = np.asarray(y_true, dtype=np.float64)
    reason = np.asarray(exit_reason)
    ambig = np.asarray(ambiguous, dtype=bool)
    take = exp_net > 0.0
    summary = dict(
        payoff_estimate_source="training_conditional_outcomes",
        cost_ticks=float(cost),
        expected_gross_ticks_mean=float(np.mean(exp_gross)),
        expected_net_ticks_mean=float(np.mean(exp_net)),
        realized_gross_ticks_mean=float(np.mean(real_gross)),
        realized_net_ticks_mean=float(np.mean(real_net)),
        positive_ev_count=int(take.sum()),
        positive_ev_share=float(take.mean()),
        positive_ev_expected_net_ticks_mean=float(exp_net[take].mean()) if take.any() else None,
        positive_ev_realized_net_ticks_mean=float(real_net[take].mean()) if take.any() else None,
        positive_ev_hit_rate=float((y[take] > 0.5).mean()) if take.any() else None,
        ambiguous_count=int(ambig.sum()),
        exit_reasons=dict(
            target=int((reason == EXIT_TARGET).sum()),
            stop=int((reason == EXIT_STOP).sum()),
            time=int((reason == EXIT_TIME).sum()),
        ),
    )
    if hit_payoff_per_vol is not None:
        summary["train_hit_payoff_per_vol"] = float(hit_payoff_per_vol)
    if miss_payoff_per_vol is not None:
        summary["train_miss_payoff_per_vol"] = float(miss_payoff_per_vol)
    return summary
