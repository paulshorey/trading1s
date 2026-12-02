"""Decision-time structure over completed native delivery emissions."""

import numpy as np
from numba import njit

from .delivery_features import FEATURES
from .features import Unit
from .market import MINUTE, PX
from .native_pivots import asof
from .native_windows import FRAMES
from .timeframes import SLOTS

NAMES = ("fast", "middle", "slow")
FLOATS = ("support_distance_atr", "rsi_change_points")
FIELDS = {
    "price_trend": Unit.RATIO,
    "rsi_trend": Unit.RATIO,
    **{"agree_rsi_" + name: Unit.RATIO for name in NAMES},
    "close_above_high": Unit.FLAG,
    "close_below_low": Unit.FLAG,
    "opposing_breach": Unit.FLAG,
    "trend_invalidated": Unit.FLAG,
    "support_distance_atr": Unit.ATR,
    "rsi_change_points": Unit.RSI_POINTS,
}
COLUMNS = {f"{name}_{field}": unit for name in NAMES for field, unit in FIELDS.items()}
FEATURE_INDEX = {field: i for i, (field, _) in enumerate(FEATURES)}


def trend(high, low):
    return np.where(np.isfinite(high + low), np.where(high == low, high, 0), np.nan)


@njit(cache=True)
def invalidation(ends, known, observed, direction, breach, high_time, low_time, state):
    """Maintain one delivery/frame latch. A pair confirmed after a breach rearms it."""
    out = np.full(len(ends), np.nan)
    side, broken, gap = state
    for i in range(len(ends)):
        if not known[i] or high_time[i] < 0 or low_time[i] < 0:
            side, broken = 0, -1
            if not known[i]:
                gap = ends[i]
            continue
        # After unknown coverage we cannot assume an intervening level held.
        if min(high_time[i], low_time[i]) <= gap:
            continue
        if direction[i] != 1 and direction[i] != -1:
            continue
        if side != direction[i]:
            side, broken = int(direction[i]), -1
        if min(high_time[i], low_time[i]) > broken:
            broken = -1
        if observed[i] and breach[i] == 1 and broken < 0:
            broken = ends[i]
        out[i] = broken >= 0
    state[:] = (side, broken, gap)
    return out


class StructureFrame:
    def __init__(self):
        self.last_rsi = np.full(SLOTS, np.nan)
        self.last_change = np.nan
        self.latch = np.array([0, -1, -1], dtype=np.int64)

    def day(self, frame, data, ends, close, known, observed, tick):
        prefix = frame.name + "."
        times = data[prefix + "end_ns"]
        # Entry zero is yesterday's as-of seed, not another emission.
        indices = times.searchsorted(ends, side="right") - 1
        if np.any(indices < 0):
            raise ValueError("Missing delivery emission seed")
        emissions = data[prefix + "features"]
        rsi = emissions[1:, FEATURE_INDEX["rsi"]]
        history = np.r_[self.last_rsi, rsi]
        change = np.r_[self.last_change, rsi - history[: len(rsi)]][indices]
        self.last_rsi = history[-SLOTS:].copy()
        if len(rsi):
            self.last_change = rsi[-1] - history[len(rsi) - 1]

        def values(key):
            return emissions[:, FEATURE_INDEX[key]][indices]

        price = trend(values("price_high_class"), values("price_low_class"))
        oscillator = trend(values("rsi_high_class"), values("rsi_low_class"))
        high = asof(data[prefix + "price_high"], ends)
        low = asof(data[prefix + "price_low"], ends)
        printed = known & observed
        above = np.where(printed & np.isfinite(high["level"]), close > high["level"], np.nan)
        below = np.where(printed & np.isfinite(low["level"]), close < low["level"], np.nan)
        breach = np.where(price == 1, below, np.where(price == -1, above, np.nan))
        held = invalidation(
            ends,
            known,
            observed,
            price,
            breach,
            high["confirmed_ns"],
            low["confirmed_ns"],
            self.latch,
        )
        support = np.where(price == 1, low["level"], np.where(price == -1, high["level"], np.nan))
        atr = np.maximum(data[prefix + "atr_price"][indices] * PX, tick)
        return dict(
            price_trend=price,
            rsi_trend=oscillator,
            close_above_high=above,
            close_below_low=below,
            opposing_breach=breach,
            trend_invalidated=held,
            support_distance_atr=np.where(printed, price * (close - support) / atr, np.nan),
            rsi_change_points=change,
        )


def structure_day(states, data, ends, close, known, observed, eligible, tick):
    frames = {
        name: state.day(frame, data, ends, close, known, observed, tick)
        for name, frame, state in zip(NAMES, FRAMES, states, strict=True)
    }
    for fields in frames.values():
        for name, other in frames.items():
            fields["agree_rsi_" + name] = fields["price_trend"] * other["rsi_trend"]
    return {
        f"{name}_{field}": np.where(eligible, fields[field], np.nan)
        for name, fields in frames.items()
        for field in FIELDS
    }


VARIANTS = (
    "price",
    "no_breach",
    "valid_structure",
    "rsi_fast",
    "rsi_middle",
    "rsi_slow",
    "rsi_all",
    "rsi_all_no_breach",
    "rsi_all_valid",
)


def signals(ends, eligible, features):
    """Frozen minute-entry opportunity set. A neutral middle trend is a known non-entry."""
    price = features["middle_price_trend"]
    fast, slow = (features[k + ".ret_atr"] for k in ("1m@1s", "1h@1m"))
    rsi = [features[f"middle_agree_rsi_{name}"] for name in NAMES]
    breach, invalid = (
        features["middle_" + name] for name in ("opposing_breach", "trend_invalidated")
    )
    ready = (
        eligible
        & (ends % MINUTE == 0)
        & np.isfinite(price + fast + slow)
        & np.isfinite(np.sum(rsi, axis=0))
        & ((price == 0) | np.isfinite(breach + invalid))
    )
    direction = np.where(ready & (price == np.sign(fast)) & (price == np.sign(slow)), price, 0)
    all_rsi = np.all(np.asarray(rsi) == 1, axis=0)
    filters = [
        True,
        breach == 0,
        invalid == 0,
        *(x == 1 for x in rsi),
        all_rsi,
        all_rsi & (breach == 0),
        all_rsi & (invalid == 0),
    ]
    return {
        k: (direction * keep).astype(np.int8) for k, keep in zip(VARIANTS, filters, strict=True)
    }, int(ready.sum())
