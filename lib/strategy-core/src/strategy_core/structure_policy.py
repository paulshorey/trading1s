"""Fixed GC experiment groups on a common minute-close sample."""

import numpy as np

from .decision_structure import NAMES
from .market import MINUTE

INPUTS = (
    "1m@1s.ret_atr",
    "1h@1m.ret_atr",
    "middle_price_trend",
    "middle_opposing_breach",
    "middle_trend_invalidated",
    *("middle_agree_rsi_" + name for name in NAMES),
)
FRAME_PRICE_INPUTS = ("fast_price_trend", "slow_price_trend")
FRAME_PRICE_VARIANTS = ("price", "rsi_all", "price_all", "price_rsi_all")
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


def signals(ends, eligible, features, *, frame_prices=False):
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
    all_rsi = np.all(np.asarray(rsi) == 1, axis=0)
    if frame_prices:
        fast_price, slow_price = (features[k] for k in FRAME_PRICE_INPUTS)
        ready &= np.isfinite(fast_price + slow_price)
        price_all = (fast_price == price) & (slow_price == price)
        variants = FRAME_PRICE_VARIANTS
        filters = [True, all_rsi, price_all, all_rsi & price_all]
    else:
        variants = VARIANTS
        filters = [
            True,
            breach == 0,
            invalid == 0,
            *(x == 1 for x in rsi),
            all_rsi,
            all_rsi & (breach == 0),
            all_rsi & (invalid == 0),
        ]
    direction = np.where(ready & (price == np.sign(fast)) & (price == np.sign(slow)), price, 0)
    return {
        k: (direction * keep).astype(np.int8) for k, keep in zip(variants, filters, strict=True)
    }, int(ready.sum())
