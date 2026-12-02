"""Frozen two-factor GC policy and continuous signal-strength comparison."""

from dataclasses import dataclass
from datetime import date
from itertools import product

import numpy as np
import pandas as pd

from . import bar_simulator
from .decision_structure import FEATURE_INDEX, StructureFrame
from .delivery_features import DeliveryFrame
from .features import Unit
from .market import SECOND
from .native_windows import FRAMES

HORIZON = 300
INPUTS = {
    "fast_return": Unit.ATR,
    "slow_return": Unit.ATR,
    "price_trend": Unit.RATIO,
    "support_distance": Unit.ATR,
    "rsi_change": Unit.RSI_POINTS,
}
ROW = np.dtype([("end_ns", "i8"), ("instrument_id", "i8"), *((k, "f8") for k in INPUTS)])
BOOTSTRAP_DRAWS = 10_000
SEED = 2020


@dataclass(frozen=True)
class Switches:
    distance: bool
    rsi_change: bool

    @property
    def name(self):
        if self.distance and self.rsi_change:
            return "both"
        if self.distance:
            return "distance"
        return "rsi_change" if self.rsi_change else "control"

    def evaluate(self, rows):
        trend = rows["price_trend"]
        fast, slow = rows["fast_return"], rows["slow_return"]
        side = np.where((trend == np.sign(fast)) & (trend == np.sign(slow)), trend, 0).astype("i1")
        strength = np.minimum(abs(fast), abs(slow))
        score = strength / (1 + strength)
        gate = np.ones(len(rows), dtype=bool)
        if self.distance:
            clearance = rows["support_distance"]
            gate &= clearance >= 1
            score += clearance / (1 + abs(clearance))
        if self.rsi_change:
            momentum = trend * rows["rsi_change"]
            gate &= momentum > 0
            score += momentum / (10 + abs(momentum))
        return side * gate, score


def variants(distance="both", rsi_change="both"):
    choices = {"off": (False,), "on": (True,), "both": (False, True)}
    return [Switches(d, r) for d, r in product(choices[distance], choices[rsi_change])]


def spearman(x, y):
    if len(x) < 2 or np.ptp(x) == 0 or np.ptp(y) == 0:
        return None
    return float(np.corrcoef(pd.Series(x).rank(), pd.Series(y).rank())[0, 1])


def diagnostics(rows, forward, settings):
    side, _ = Switches(False, False).evaluate(rows)
    labeled = np.isfinite(forward) & (side != 0)
    result = {}
    for name, group in (
        ("all", labeled),
        ("long", labeled & (side == 1)),
        ("short", labeled & (side == -1)),
    ):
        signed = forward[group] * side[group]
        values = rows[group]
        result[name] = dict(
            count=len(values),
            mean_signed_ticks=float(signed.mean()) if len(signed) else None,
            distance_rho=spearman(values["support_distance"], signed),
            momentum_rho=spearman(values["rsi_change"] * side[group], signed),
            score_rho={s.name: spearman(s.evaluate(values)[1], signed) for s in settings},
        )
    return result


def contrasts(year_days, settings, *, weekly=False):
    """Paired net dollars per common minute, with date resampling stratified by year."""
    rng = np.random.default_rng(SEED)
    years = sorted(year_days)
    weights = {}
    groups = {}
    for year in years:
        days = year_days[year]
        if weekly:
            weeks = [date.fromisoformat(day["day"]).isocalendar()[:2] for day in days]
            _, groups[year] = np.unique(weeks, axis=0, return_inverse=True)
        else:
            groups[year] = np.arange(len(days))
        n = int(groups[year].max()) + 1
        weights[year] = rng.multinomial(n, np.full(n, 1 / n), size=BOOTSTRAP_DRAWS)
    output = {}
    names = {setting.name for setting in settings}
    for enabled, disabled in (
        ("distance", "control"),
        ("rsi_change", "control"),
        ("both", "control"),
        ("both", "distance"),
        ("both", "rsi_change"),
    ):
        if enabled not in names or disabled not in names:
            continue
        for cost in ("base", "stress"):
            pair = {}
            total_n = total_gain = 0
            pooled_n = np.zeros(BOOTSTRAP_DRAWS)
            pooled_gain = np.zeros(BOOTSTRAP_DRAWS)
            for year in years:
                days = year_days[year]
                n = np.array([day["common_minutes"] for day in days])
                gain = np.array([(day[cost][enabled] - day[cost][disabled]) / 100 for day in days])
                block = groups[year]
                boot_n = weights[year] @ np.bincount(block, weights=n)
                boot_gain = weights[year] @ np.bincount(block, weights=gain)
                pair[str(year)] = interval(n.sum(), gain.sum(), boot_n, boot_gain)
                total_n += n.sum()
                total_gain += gain.sum()
                pooled_n += boot_n
                pooled_gain += boot_gain
            pair["pooled"] = interval(total_n, total_gain, pooled_n, pooled_gain)
            output[f"{cost}.{enabled}-{disabled}"] = pair
    return output


def replicated_comparisons(paired, years):
    """Report the predeclared improvement criterion only when there are multiple years."""
    results = {}
    for label, base in paired.items():
        cost, comparison = label.split(".")
        if cost != "base":
            continue
        stress = paired["stress." + comparison]
        passed = {}
        for year in map(str, years):
            lower = base[year]["ci95"]
            stressed = stress[year]["dollars_per_common_minute"]
            passed[year] = bool(lower and lower[0] > 0 and stressed is not None and stressed > 0)
        results[comparison] = dict(
            years=passed, replicated=all(passed.values()) if len(passed) > 1 else None
        )
    return results


def interval(n, gain, boot_n, boot_gain):
    valid = boot_n > 0
    return dict(
        dollars_per_common_minute=float(gain / n) if n else None,
        ci95=np.percentile(boot_gain[valid] / boot_n[valid], [2.5, 97.5]).tolist()
        if valid.any()
        else None,
    )


class DeliveryHistory:
    def __init__(self, tick):
        self.streams = [DeliveryFrame(frame, tick) for frame in FRAMES]
        self.structure = StructureFrame()
        self.tick = tick

    def consume(self, dense, ends, first, minute, *, chunk_size=8192):
        # Every observed delivery session advances all frames, even before the front roll.
        returns = []
        for stream, frame in zip(self.streams, FRAMES, strict=True):
            data = stream.session(dense, ends, first, chunk_size=chunk_size)
            if frame == FRAMES[1]:
                middle = self.structure.day(
                    frame,
                    {frame.name + "." + key: value for key, value in data.items()},
                    ends,
                    dense[:, 3],
                    dense[:, 5] == 0,
                    dense[:, 4] > 0,
                    self.tick,
                )
            else:
                pos = data["end_ns"].searchsorted(ends[minute], side="right") - 1
                returns.append(data["features"][pos, FEATURE_INDEX["ret_atr"]])
        return (
            returns[0],
            returns[1],
            middle["price_trend"][minute],
            middle["support_distance_atr"][minute],
            middle["rsi_change_points"][minute],
        )


def feature_rows(base, minute, values):
    if values is None:
        if base["eligible"].any():
            raise ValueError("Eligible rows without a selected delivery")
        return np.empty(0, ROW), minute[:0]
    use = base["eligible"][minute] & base["observed"][minute]
    use &= np.isfinite(np.stack(values)).all(axis=0) & (abs(values[2]) == 1)
    indices = minute[use]
    rows = np.empty(len(indices), ROW)
    rows["end_ns"] = base["end_ns"][indices]
    rows["instrument_id"] = base["instrument_id"][indices]
    for key, array in zip(INPUTS, values, strict=True):
        rows[key] = array[use]
    return rows, indices


def forward_ticks(base, indices, flags, tick):
    labeled = np.full(len(indices), np.nan)
    ok = flags[indices] == 0
    start = indices[ok]
    end = start + HORIZON
    if (
        np.any(end >= len(base["end_ns"]))
        or np.any(base["slot_ordinal"][end] - base["slot_ordinal"][start] != HORIZON)
        or not np.all(base["observed"][start] & base["observed"][end])
    ):
        raise ValueError("Horizon flags disagree with same-session native endpoint observations")
    # Exclude a dated identity transition even if a future vendor uses one alias on both sides.
    changes = np.r_[0, np.cumsum(np.diff(base["instrument_id"]) != 0)]
    same = changes[end] == changes[start]
    move = base["close"][end] - base["close"][start]
    if np.any(move % tick):
        raise ValueError("Off-grid target close")
    labeled[np.flatnonzero(ok)[same]] = move[same] // tick
    return labeled


def performance(trades, common):
    stats = bar_simulator.performance(trades)
    sides = {}
    for sign, name in ((1, "long"), (-1, "short")):
        chosen = [t for t in trades if t["side"] == sign]
        sides[name] = dict(trades=len(chosen), net_cents=sum(t["net_cents"] for t in chosen))
    return dict(
        **stats,
        sides=sides,
        cross_date_trades=sum(t["day"] != t["exit_day"] for t in trades),
        entry_to_exit_bar_seconds=sum(
            (t["exit_bar_start_ns"] - t["entry_bar_start_ns"]) // SECOND for t in trades
        ),
        net_dollars_per_common_minute=stats["net_cents"] / (100 * common) if common else None,
        net_dollars_per_trade=stats["net_cents"] / (100 * len(trades)) if trades else None,
    )
