"""Retrospective, two-sided sustained-move labels. Never a decision feature."""

import math
from dataclasses import dataclass

import numpy as np
from numba import njit

from .market import SECOND
from .second_model import horizon_vol_scale


@dataclass(frozen=True)
class MoveSpec:
    horizon: int = 300
    reach: int = 120
    target_vol: float = 1.5
    min_ticks: int = 4
    adverse: float = 0.25
    retain: float = 0.5

    def __post_init__(self):
        if not all(type(n) is int and n > 0 for n in (self.horizon, self.reach, self.min_ticks)):
            raise ValueError("Horizon, reach and minimum ticks must be positive integers")
        if self.reach >= self.horizon:
            raise ValueError("Reach must be shorter than the full horizon")
        if not math.isfinite(self.target_vol) or self.target_vol <= 0:
            raise ValueError("Target volatility multiple must be finite and positive")
        if not (0 <= self.adverse < 1 and 0 < self.retain <= 1):
            raise ValueError("Require 0 <= adverse < 1 and 0 < retain <= 1")


@njit(cache=True)
def _paths(raw, indices, targets, tick, reach, horizon):
    n = len(indices)
    side = np.zeros(n, np.int8)
    delay = np.zeros(n, np.int64)
    adverse = np.full(n, np.nan)
    peak = np.full(n, np.nan)
    retained = np.full(n, np.nan)
    for k, i in enumerate(indices):
        start = raw[i, 3]
        low = high = start
        for j in range(i + 1, i + reach + 1):
            if raw[j, 4] == 0:
                continue
            low = min(low, raw[j, 2])
            high = max(high, raw[j, 1])
            change = raw[j, 3] - start
            if abs(change) / tick < targets[k]:
                continue
            # A move through the opposite target would already violate the
            # initial adverse limit, so only the first direction can qualify.
            direction = 1 if change > 0 else -1
            side[k] = direction
            delay[k] = j - i
            adverse[k] = (start - low if direction == 1 else high - start) / tick
            best = abs(change)
            floor = 1.0
            for t in range(j + 1, i + horizon + 1):
                if raw[t, 4] == 0:
                    continue
                # Test against *previous* closes. The order of the high and
                # low within this second is unknown.
                worst = raw[t, 2] if direction == 1 else raw[t, 1]
                floor = min(floor, direction * (worst - start) / best)
                best = max(best, direction * (raw[t, 3] - start))
            peak[k] = best / tick
            retained[k] = floor
            break
    return side, delay, adverse, peak, retained


def sustained_moves(raw, ends, eligible, vol_ticks, tick, spec):
    """Return decision indices and settled labels for one selected delivery-date.

    A missing label is censored, never a negative example. Decision selection
    is independent of future data and of any indicators under investigation.
    """
    if (
        tick <= 0
        or raw.shape != (len(ends), 6)
        or any(np.shape(x) != (len(ends),) for x in (eligible, vol_ticks))
    ):
        raise ValueError("Expected a positive tick and aligned one-second rows")
    scale = horizon_vol_scale(vol_ticks, spec.horizon)
    covered = eligible & (raw[:, 5] == 0)
    printed = raw[:, 4] > 0
    decisions = np.flatnonzero(covered & printed & np.isfinite(scale))
    h = spec.horizon
    i = decisions[decisions < len(ends) - h]
    gaps = np.r_[0, np.cumsum(~covered)]
    i = i[printed[i + h] & (gaps[i + h + 1] == gaps[i]) & (ends[i + h] - ends[i] == h * SECOND)]
    targets = np.maximum(spec.min_ticks, np.ceil(spec.target_vol * scale[i]))
    if not np.isfinite(targets).all():
        raise ValueError("Target exceeds numeric range")
    side, delay, adverse, peak, retained = _paths(raw, i, targets, tick, spec.reach, h)
    held = (adverse <= spec.adverse * targets) & (retained >= spec.retain)
    label = np.where(held, side, np.int8(0))
    return decisions, dict(
        end_ns=ends[i],
        horizon_end_ns=ends[i + h],
        target_ticks=targets,
        first_side=side,
        reach_seconds=delay,
        adverse_ticks=adverse,
        peak_close_ticks=peak,
        min_retained=retained,
        change_ticks=(raw[i + h, 3] - raw[i, 3]) / tick,
        label=label,
    )


def review_indices(labels):
    """Earliest success, then skip its open-left outcome window, in either direction."""
    until = -1
    for k in np.flatnonzero(labels["label"]):
        if labels["end_ns"][k] >= until:
            yield k
            until = labels["horizon_end_ns"][k]


def counts(labels, match=None, defined=None):
    """Descriptive counts on settled outcomes, keeping unknown conditions separate."""

    def tally(group):
        return dict(rows=len(group), up=int((group == 1).sum()), down=int((group == -1).sum()))

    result = tally(labels)
    if match is not None:
        for key, mask in (("match", defined & match), ("other", defined & ~match)):
            result.update({f"{key}_{k}": v for k, v in tally(labels[mask]).items()})
        result["undefined"] = int((~defined).sum())
    return result
