"""Strictly causal fast price and raw oscillator/momentum pivot detection.

All calculations use `strategy_core.swings.Detector(swings.ADDITIVE, 1, 1)` with a frozen
reversal threshold (`theta`) drawn strictly from the previous completed second so falling
volatility alone never triggers a confirmation and no future observation ever influences
confirmed pivots, provisional candidate state, or pivot trend at `<= t`.

Intrabar wick ordering (`use_wicks=True` in `detect_price_pivots`):
  OHLCV-1s bars do not expose intrabar trade order. For each printed 1-second bar `(O, H, L, C)`
  with known coverage, we emit deterministic, strictly causal observations at `ends_ns[j]` using
  only that completed bar (never inspecting any bar `> j`):
  - Flat bar (`H == L`): emit `[C]`.
  - Up / flat-close bar (`C >= O`): emit `[L, H]` (plus `C` if `C != H`).
  - Down-close bar (`C < O`): emit `[H, L]` (plus `C` if `C != L`).
  Because every bar ends on `C` and tests both `H` and `L`, intrabar extrema and reversals are
  detected conservatively at bar completion without look-ahead, and every comparison is exact
  under positive multiplicative price rescaling `(raw * k, tick * k)` via tick-unit normalization.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numba import njit

from . import kernels, swings
from .market import PX
from .native_windows import VALID
from .second_features import FRAMES, PERIOD, candles

SENSITIVITIES: tuple[float, ...] = (0.25, 0.35, 0.5, 0.75, 1.0)


@dataclass(frozen=True)
class Pivot:
    extreme_ns: int
    confirmed_ns: int
    side: str
    level: float
    threshold: float
    classification: int | None


@dataclass(frozen=True)
class ProvisionalPivot:
    side: str
    extreme_ns: int
    level: float
    threshold: float
    progress: float
    current_value: float
    reversal_remaining: float


@dataclass(frozen=True)
class FastPivotResult:
    pivots: tuple[Pivot, ...]
    provisional: ProvisionalPivot | None
    trend_t: np.ndarray
    trend_val: np.ndarray


def validate_sensitivity(sensitivity: float | int | str) -> float:
    """Validate and return a canonical pivot sensitivity multiplier."""
    if isinstance(sensitivity, bool):
        raise ValueError(f"Pivot sensitivity must be one of {SENSITIVITIES}")
    try:
        val = float(sensitivity)
    except (TypeError, ValueError) as err:
        raise ValueError(f"Pivot sensitivity must be one of {SENSITIVITIES}") from err
    if not np.isfinite(val):
        raise ValueError(f"Pivot sensitivity must be one of {SENSITIVITIES}")
    for allowed in SENSITIVITIES:
        if abs(val - allowed) <= 1e-9:
            return allowed
    raise ValueError(f"Pivot sensitivity must be one of {SENSITIVITIES}")


@njit(cache=True)
def _wick_observations(raw, ends_ns, printed, tick_f):
    """Build deterministic causal observations per printed 1s bar in tick units."""
    n = raw.shape[0]
    count = 0
    for j in range(n):
        if not printed[j]:
            continue
        h = raw[j, 1]
        lo = raw[j, 2]
        if h == lo:
            count += 1
        else:
            c = raw[j, 3]
            if c >= raw[j, 0]:
                count += 2 if c == h else 3
            else:
                count += 2 if c == lo else 3
    vals = np.empty(count, np.float64)
    rows = np.empty(count, np.int64)
    ats = np.empty(count, np.int64)
    k = 0
    for j in range(n):
        if not printed[j]:
            continue
        o_i = raw[j, 0]
        h_i = raw[j, 1]
        l_i = raw[j, 2]
        c_i = raw[j, 3]
        t = ends_ns[j]
        if h_i == l_i:
            vals[k] = c_i / tick_f
            rows[k] = j
            ats[k] = t
            k += 1
        elif c_i >= o_i:
            vals[k] = l_i / tick_f
            rows[k] = j
            ats[k] = t
            k += 1
            vals[k] = h_i / tick_f
            rows[k] = j
            ats[k] = t
            k += 1
            if c_i != h_i:
                vals[k] = c_i / tick_f
                rows[k] = j
                ats[k] = t
                k += 1
        else:
            vals[k] = h_i / tick_f
            rows[k] = j
            ats[k] = t
            k += 1
            vals[k] = l_i / tick_f
            rows[k] = j
            ats[k] = t
            k += 1
            if c_i != l_i:
                vals[k] = c_i / tick_f
                rows[k] = j
                ats[k] = t
                k += 1
    return vals, rows, ats


@njit(cache=True)
def _rolling_hl(values, width):
    """Causal O(n) rolling high/low over complete finite `width`-second windows."""
    n = values.shape[0]
    hi = np.full(n, np.nan)
    lo = np.full(n, np.nan)
    valid = np.zeros(n, np.bool_)
    hi_q = np.empty(n, np.int64)
    lo_q = np.empty(n, np.int64)
    hi_s = hi_e = lo_s = lo_e = 0
    last_bad = -width
    for i in range(n):
        expired = i - width
        if hi_s < hi_e and hi_q[hi_s] <= expired:
            hi_s += 1
        if lo_s < lo_e and lo_q[lo_s] <= expired:
            lo_s += 1
        v = values[i]
        if not np.isfinite(v):
            last_bad = i
            hi_s = hi_e = lo_s = lo_e = 0
            continue
        while hi_e > hi_s and values[hi_q[hi_e - 1]] <= v:
            hi_e -= 1
        hi_q[hi_e] = i
        hi_e += 1
        while lo_e > lo_s and values[lo_q[lo_e - 1]] >= v:
            lo_e -= 1
        lo_q[lo_e] = i
        lo_e += 1
        if i + 1 >= width and last_bad <= expired:
            hi[i] = values[hi_q[hi_s]]
            lo[i] = values[lo_q[lo_s]]
            valid[i] = True
    return hi, lo, valid


@njit(cache=True)
def _trend_series(n, ready, ev_kind, ev_row, ev_trend):
    """Exact per-second causal pivot trend {-1, 0, +1} (NaN when undefined or reset)."""
    out = np.full(n, np.nan)
    m = ev_kind.shape[0]
    e = 0
    has = False
    cur = 0.0
    for j in range(n):
        if not ready[j]:
            has = False
        while e < m and ev_row[e] <= j:
            kind = ev_kind[e]
            if kind == swings.HIGH or kind == swings.LOW:
                tr = ev_trend[e]
                if tr != swings.NONE:
                    has = True
                    cur = float(tr)
            e += 1
        if has:
            out[j] = cur
    return out


@njit(cache=True)
def _provisional_at_row(
    target_row,
    ends_ns,
    ready,
    frozen_theta,
    obs_val,
    obs_row,
    piv_kind,
    piv_row,
    piv_conf_obs,
):
    """Reconstruct exact causal developing candidate state at `target_row` (0 look-ahead).

    Returns `(active, side_flag, extreme_ns, level, theta, progress, current_val, rev_rem)`
    where `side_flag` is `1` for developing high and `-1` for developing low.
    """
    if target_row < 0 or not ready[target_row]:
        return False, 0, 0, np.nan, np.nan, np.nan, np.nan, np.nan
    # Binary search for the latest confirmed pivot with `piv_row <= target_row`.
    n_piv = piv_row.shape[0]
    lo = 0
    hi = n_piv
    while lo < hi:
        mid = (lo + hi) >> 1
        if piv_row[mid] <= target_row:
            lo = mid + 1
        else:
            hi = mid
    last_ev = lo - 1
    if last_ev < 0:
        return False, 0, 0, np.nan, np.nan, np.nan, np.nan, np.nan
    # Verify no segment reset (`not ready`) occurred after `piv_row[last_ev]`.
    last_ev_row = int(piv_row[last_ev])
    for j in range(target_row, last_ev_row, -1):
        if not ready[j]:
            return False, 0, 0, np.nan, np.nan, np.nan, np.nan, np.nan

    # Direction after confirming `piv_kind[last_ev]`: confirming HIGH starts down leg (-1,
    # tracking low); confirming LOW starts up leg (+1, tracking high).
    side_flag = -1 if piv_kind[last_ev] == swings.HIGH else 1
    sign = float(side_flag)
    matched = int(piv_conf_obs[last_ev])
    n_obs = obs_val.shape[0]
    if matched < 0 or matched >= n_obs:
        return False, 0, 0, np.nan, np.nan, np.nan, np.nan, np.nan

    ext = obs_val[matched]
    conf_row = int(obs_row[matched])
    ext_at = ends_ns[conf_row]
    theta = frozen_theta[conf_row]
    opp = ext
    last_val = ext
    k = matched + 1
    while k < n_obs and obs_row[k] <= target_row:
        p = obs_val[k]
        r = int(obs_row[k])
        if sign * (p - ext) > 0.0:
            ext = p
            ext_at = ends_ns[r]
            theta = frozen_theta[r]
            opp = p
        elif sign * (p - opp) < 0.0:
            opp = p
        last_val = p
        k += 1
    progress = sign * (ext - opp) / theta
    if progress < 0.0:
        progress = 0.0
    elif progress > 1.0:
        progress = 1.0
    progress = progress + 0.0
    rev_rem = theta - sign * (ext - last_val)
    if rev_rem < 0.0:
        rev_rem = 0.0
    return True, side_flag, ext_at, ext, theta, progress, last_val, rev_rem


def _run_detector(
    ends_ns: np.ndarray,
    ready: np.ndarray,
    frozen_theta: np.ndarray,
    frozen_atr: np.ndarray,
    obs_val: np.ndarray,
    obs_row: np.ndarray,
    obs_at: np.ndarray,
    scale_to_display: float,
) -> tuple[FastPivotResult, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Run `swings.Detector(ADDITIVE, 1, 1)` and extract pivots, provisional state, and trend."""
    n = len(ends_ns)
    ordinals = np.arange(n, dtype=np.int64)
    emit = np.zeros(n, dtype=bool)
    emit[-1] = True
    rows = dict(
        missing=~ready,
        theta=frozen_theta,
        atr=frozen_atr,
        group=ordinals,
        pub=ordinals,
        emit=emit,
    )
    n_obs = len(obs_val)
    zero = np.zeros(n_obs, dtype=np.int64)
    # Pass exact observation indices as `obs["at"]` (`swings.Detector` treats `at` as an opaque
    # int64 tag), giving exact confirming and extreme observation indices even inside multi-wick
    # 1s bars without reverse-engineering from levels/thresholds.
    obs_idx = np.arange(n_obs, dtype=np.int64)
    obs = dict(value=obs_val, row=obs_row, at=obs_idx, size=zero, side=zero)
    det = swings.Detector(swings.ADDITIVE, 1, 1)
    out, ev_i, ev_f = det.advance(obs, rows)

    pivots: list[Pivot] = []
    piv_kind_list: list[int] = []
    piv_row_list: list[int] = []
    piv_conf_obs_list: list[int] = []
    piv_confirmed_ns_list: list[int] = []
    for idx in range(len(ev_i)):
        kind = int(ev_i[idx, swings.E_KIND])
        if kind not in (swings.HIGH, swings.LOW):
            continue
        ext_obs = int(ev_i[idx, swings.E_EXT_AT])
        conf_obs = int(ev_i[idx, swings.E_AT])
        ext_ns = int(obs_at[ext_obs])
        conf_ns = int(obs_at[conf_obs])
        cls_raw = int(ev_i[idx, swings.E_CLS])
        pivots.append(
            Pivot(
                extreme_ns=ext_ns,
                confirmed_ns=conf_ns,
                side="high" if kind == swings.HIGH else "low",
                level=float(ev_f[idx, swings.X_LEVEL]) * scale_to_display,
                threshold=float(ev_f[idx, swings.X_THETA]) * scale_to_display,
                classification=None if cls_raw == swings.NONE else cls_raw,
            )
        )
        piv_kind_list.append(kind)
        piv_row_list.append(int(ev_i[idx, swings.E_ROW]))
        piv_conf_obs_list.append(conf_obs)
        piv_confirmed_ns_list.append(conf_ns)

    provisional: ProvisionalPivot | None = None
    if det.g[swings.G_MODE] == swings.ACTIVE and np.isfinite(out[0, swings.O_DIR]):
        running = 0 if int(det.g[swings.G_DIR]) > 0 else 1
        sign = 1.0 if running == 0 else -1.0
        ext = float(out[0, swings.O_EXT])
        theta = float(out[0, swings.O_THETA])
        progress = float(out[0, swings.O_PROGRESS])
        current = float(det.gf[swings.F_LAST])
        rev_rem = max(0.0, theta - sign * (ext - current))
        ext_obs = int(det.ki[running, swings.K_AT])
        provisional = ProvisionalPivot(
            side="high" if running == 0 else "low",
            extreme_ns=int(obs_at[ext_obs]),
            level=ext * scale_to_display,
            threshold=theta * scale_to_display,
            progress=progress,
            current_value=current * scale_to_display,
            reversal_remaining=rev_rem * scale_to_display,
        )

    trend_val = _trend_series(
        n,
        ready,
        ev_i[:, swings.E_KIND],
        ev_i[:, swings.E_ROW],
        ev_i[:, swings.E_TREND],
    )
    return (
        FastPivotResult(
            pivots=tuple(pivots),
            provisional=provisional,
            trend_t=ends_ns,
            trend_val=trend_val,
        ),
        np.asarray(piv_kind_list, dtype=np.int8),
        np.asarray(piv_row_list, dtype=np.int32),
        np.asarray(piv_conf_obs_list, dtype=np.int32),
        np.asarray(piv_confirmed_ns_list, dtype=np.int64),
    )


def _prepare_price(
    ends_ns: np.ndarray,
    raw: np.ndarray,
    tick: int | float,
    frame: int,
    sensitivity: float,
    use_wicks: bool,
    units_per_point: float,
):
    sens = validate_sensitivity(sensitivity)
    if frame not in FRAMES:
        raise ValueError(f"Pivot frame must be one of {FRAMES}")
    ends = np.asarray(ends_ns, dtype=np.int64)
    bars_raw = np.asarray(raw, dtype=np.int64)
    if ends.ndim != 1 or bars_raw.ndim != 2 or bars_raw.shape[1] != 6 or len(ends) != len(bars_raw):
        raise ValueError("Expected aligned 1D ends_ns and (n, 6) raw OHLCV-1s arrays")
    tick_f = float(tick)
    if not np.isfinite(tick_f) or tick_f <= 0.0:
        raise ValueError("Tick size must be positive and finite")
    if len(ends) == 0:
        return None

    width = int(frame) * 60
    bars = candles(bars_raw, width)
    valid = bars[:, 5] == VALID
    ordinals = np.arange(len(ends), dtype=np.int64)
    phase = ordinals % width
    hi_t = bars[:, 1] / tick_f
    lo_t = bars[:, 2] / tick_f
    cl_t = bars[:, 3] / tick_f

    atr_t = np.empty(len(ends), dtype=np.float64)
    s = kernels.PhaseState(width, prev="nan", atr="zero", count="count")
    kernels.wilder_atr(hi_t, lo_t, cl_t, valid, phase, PERIOD, s.prev, s.atr, s.count, atr_t, True)
    nearest = np.rint(atr_t)
    integral = np.abs(atr_t - nearest) <= PERIOD * np.spacing(atr_t)
    atr_clean = np.where(integral, nearest, atr_t)
    atr_floor = np.maximum(atr_clean, 1.0)
    theta_curr = np.maximum(sens * atr_clean, 1.0)

    frozen_atr = np.empty(len(ends), dtype=np.float64)
    frozen_atr[0] = np.nan
    frozen_atr[1:] = atr_floor[:-1]
    frozen_theta = np.empty(len(ends), dtype=np.float64)
    frozen_theta[0] = np.nan
    frozen_theta[1:] = theta_curr[:-1]

    ready = valid & np.isfinite(atr_floor) & np.isfinite(frozen_theta)
    printed = ready & (bars_raw[:, 4] > 0) & (bars_raw[:, 5] == 0)
    if use_wicks:
        obs_val, obs_row, obs_at = _wick_observations(bars_raw, ends, printed, tick_f)
    else:
        where = np.flatnonzero(printed)
        obs_val = bars_raw[where, 3] / tick_f
        obs_row = where.astype(np.int64)
        obs_at = ends[where]
    scale_to_display = tick_f / float(units_per_point)
    return ends, ready, frozen_theta, frozen_atr, obs_val, obs_row, obs_at, scale_to_display


def _prepare_series(
    ends_ns: np.ndarray,
    values: np.ndarray,
    sensitivity: float,
    scale_window: int,
    min_floor: float,
):
    sens = validate_sensitivity(sensitivity)
    ends = np.asarray(ends_ns, dtype=np.int64)
    vals = np.asarray(values, dtype=np.float64)
    if ends.ndim != 1 or vals.ndim != 1 or len(ends) != len(vals):
        raise ValueError("Expected aligned 1D ends_ns and values arrays")
    width = int(scale_window)
    if width < 1:
        raise ValueError("scale_window must be a positive integer")
    floor = float(min_floor)
    if not np.isfinite(floor) or floor <= 0.0:
        raise ValueError("min_floor must be positive and finite")
    if len(ends) == 0:
        return None

    hi, lo, valid = _rolling_hl(vals, width)
    ordinals = np.arange(len(ends), dtype=np.int64)
    phase = ordinals % width
    osc_atr = np.empty(len(ends), dtype=np.float64)
    s = kernels.PhaseState(width, prev="nan", atr="zero", count="count")
    kernels.wilder_atr(hi, lo, vals, valid, phase, PERIOD, s.prev, s.atr, s.count, osc_atr, True)
    scale_floor = np.maximum(osc_atr, floor)
    theta_curr = np.maximum(sens * osc_atr, floor)

    frozen_scale = np.empty(len(ends), dtype=np.float64)
    frozen_scale[0] = np.nan
    frozen_scale[1:] = scale_floor[:-1]
    frozen_theta = np.empty(len(ends), dtype=np.float64)
    frozen_theta[0] = np.nan
    frozen_theta[1:] = theta_curr[:-1]

    ready = np.isfinite(vals) & np.isfinite(scale_floor) & np.isfinite(frozen_theta)
    where = np.flatnonzero(ready)
    obs_val = vals[where]
    obs_row = where.astype(np.int64)
    obs_at = ends[where]
    return ends, ready, frozen_theta, frozen_scale, obs_val, obs_row, obs_at, 1.0


@dataclass(frozen=True)
class CachedPivotRun:
    """Precomputed causal run supporting instant exact `provisional_at(end_ns)` queries."""

    ends_ns: np.ndarray
    ready: np.ndarray
    frozen_theta: np.ndarray
    obs_val: np.ndarray
    obs_row: np.ndarray
    piv_kind: np.ndarray
    piv_row: np.ndarray
    piv_conf_obs: np.ndarray
    piv_confirmed_ns: np.ndarray
    scale_to_display: float
    result: FastPivotResult

    @property
    def nbytes(self) -> int:
        return (
            self.ends_ns.nbytes
            + self.ready.nbytes
            + self.frozen_theta.nbytes
            + self.obs_val.nbytes
            + self.obs_row.nbytes
            + self.piv_kind.nbytes
            + self.piv_row.nbytes
            + self.piv_conf_obs.nbytes
            + self.piv_confirmed_ns.nbytes
            + self.result.trend_val.nbytes
            + len(self.result.pivots) * 128
        )

    def provisional_at(self, end_ns: int) -> tuple[ProvisionalPivot | None, int | None]:
        """Return exact causal `(provisional, asof_ns)` up to `end_ns` (zero look-ahead)."""
        cut = int(np.searchsorted(self.ends_ns, int(end_ns), side="right"))
        if cut <= 0:
            return None, None
        target_row = cut - 1
        asof_ns = int(self.ends_ns[target_row])
        active, side_flag, ext_ns, level, theta, progress, current, rev_rem = _provisional_at_row(
            target_row,
            self.ends_ns,
            self.ready,
            self.frozen_theta,
            self.obs_val,
            self.obs_row,
            self.piv_kind,
            self.piv_row,
            self.piv_conf_obs,
        )
        if not active:
            return None, asof_ns
        s = self.scale_to_display
        return (
            ProvisionalPivot(
                side="high" if side_flag > 0 else "low",
                extreme_ns=int(ext_ns),
                level=float(level) * s,
                threshold=float(theta) * s,
                progress=float(progress),
                current_value=float(current) * s,
                reversal_remaining=float(rev_rem) * s,
            ),
            asof_ns,
        )


def _build_cached_run(prepared) -> CachedPivotRun | None:
    if prepared is None:
        return None
    ends, ready, frozen_theta, frozen_atr, obs_val, obs_row, obs_at, scale_to_display = prepared
    result, piv_kind, piv_row, piv_conf_obs, piv_confirmed_ns = _run_detector(
        ends, ready, frozen_theta, frozen_atr, obs_val, obs_row, obs_at, scale_to_display
    )
    return CachedPivotRun(
        ends_ns=ends,
        ready=ready,
        frozen_theta=frozen_theta,
        obs_val=obs_val,
        obs_row=obs_row.astype(np.int32, copy=False),
        piv_kind=piv_kind,
        piv_row=piv_row,
        piv_conf_obs=piv_conf_obs,
        piv_confirmed_ns=piv_confirmed_ns,
        scale_to_display=scale_to_display,
        result=result,
    )


def detect_price_pivots_cached(
    ends_ns: np.ndarray,
    raw: np.ndarray,
    tick: int | float,
    frame: int,
    *,
    sensitivity: float = 0.5,
    use_wicks: bool = True,
    units_per_point: float = PX,
) -> CachedPivotRun | None:
    """Run causal fast price pivots and retain compact state for causal `provisional_at` queries."""
    prepared = _prepare_price(ends_ns, raw, tick, frame, sensitivity, use_wicks, units_per_point)
    return _build_cached_run(prepared)


def detect_series_pivots_cached(
    ends_ns: np.ndarray,
    values: np.ndarray,
    *,
    sensitivity: float = 0.5,
    scale_window: int = 900,
    min_floor: float = 0.5,
) -> CachedPivotRun | None:
    """Run causal raw derivative pivots and retain compact state for `provisional_at` queries."""
    prepared = _prepare_series(ends_ns, values, sensitivity, scale_window, min_floor)
    return _build_cached_run(prepared)


def detect_price_pivots(
    ends_ns: np.ndarray,
    raw: np.ndarray,
    tick: int | float,
    frame: int,
    *,
    sensitivity: float = 0.5,
    use_wicks: bool = True,
    units_per_point: float = PX,
) -> FastPivotResult:
    """Detect strictly causal fast price pivots using rolling `frame`-minute Wilder ATR(14)."""
    run = detect_price_pivots_cached(
        ends_ns,
        raw,
        tick,
        frame,
        sensitivity=sensitivity,
        use_wicks=use_wicks,
        units_per_point=units_per_point,
    )
    if run is None:
        return FastPivotResult(
            pivots=(),
            provisional=None,
            trend_t=np.empty(0, dtype=np.int64),
            trend_val=np.empty(0, dtype=np.float64),
        )
    return run.result


def detect_series_pivots(
    ends_ns: np.ndarray,
    values: np.ndarray,
    *,
    sensitivity: float = 0.5,
    scale_window: int = 900,
    min_floor: float = 0.5,
) -> FastPivotResult:
    """Detect strictly causal pivots directly on raw oscillator/momentum series (e.g. rsi_60)."""
    run = detect_series_pivots_cached(
        ends_ns,
        values,
        sensitivity=sensitivity,
        scale_window=scale_window,
        min_floor=min_floor,
    )
    if run is None:
        return FastPivotResult(
            pivots=(),
            provisional=None,
            trend_t=np.empty(0, dtype=np.int64),
            trend_val=np.empty(0, dtype=np.float64),
        )
    return run.result
