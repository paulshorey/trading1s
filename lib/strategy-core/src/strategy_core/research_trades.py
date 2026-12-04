"""Sequential trades for exploration studies: one position at a time, no overlap."""

import numpy as np
from numba import njit


@njit(cache=True)
def bracket_trades(
    first, high, low, close, entry, base, unit, rows, side, horizon, stop, target, gaps
):
    """Each decision's bracket trade: its result in units, how it ended, its last row and
    how far the stop's minute opened beyond the stop.

    The stop and target sit `stop` and `target` units from `base`, the decision close, on
    the trade's side. `entry` is the price paid and may differ from `base`. The rows after
    the decision are read in order and the first to touch a level ends the trade there. A
    row that touches both counts as the stop. With neither touched, the trade ends at
    the close `horizon` rows on. An entry already at or beyond either level is closed at
    once at the entry price: result 0, ending on the next row. The ending is +1 for the
    target, -1 for the stop and 0 otherwise.

    `first` holds each row's first price. When the row that stops a trade opened beyond
    the stop, the distance is returned in units as the gap. With `gaps` the stop then
    fills at that first price, the worse of the two. Otherwise it fills at its level.
    """
    n = len(rows)
    result = np.empty(n)
    ending = np.zeros(n, np.int8)
    last = np.empty(n, np.int64)
    gap = np.zeros(n)
    for k in range(n):
        i = rows[k]
        way = 1.0 if side[k] > 0 else -1.0
        stop_level = base[k] - way * stop * unit[k]
        target_level = base[k] + way * target * unit[k]
        paid = entry[k]
        if way * (paid - stop_level) <= 0.0 or way * (target_level - paid) <= 0.0:
            result[k] = 0.0
            last[k] = i + 1
            continue
        final = i + horizon
        price = close[final]
        for j in range(i + 1, i + horizon + 1):
            if way > 0:
                stopped = low[j] <= stop_level
                reached = high[j] >= target_level
            else:
                stopped = high[j] >= stop_level
                reached = low[j] <= target_level
            if stopped or reached:
                ending[k] = -1 if stopped else 1
                price = stop_level if stopped else target_level
                if stopped and way * (stop_level - first[j]) > 0.0:
                    gap[k] = way * (stop_level - first[j]) / unit[k]
                    if gaps:
                        price = first[j]
                final = j
                break
        result[k] = way * (price - paid) / unit[k]
        last[k] = final
    return result, ending, last, gap


def sequential(rows, exits):
    """Keep the trades a single position could take: each starts after the previous one
    has ended. `rows` are decision rows in time order and `exits` their ending rows."""
    kept = np.zeros(len(rows), bool)
    busy = -1
    for k in range(len(rows)):
        if rows[k] > busy:
            kept[k] = True
            busy = exits[k]
    return kept


def drawdown(results):
    """Largest fall of the running total from an earlier peak."""
    if not len(results):
        return 0.0
    total = np.cumsum(results)
    return float(np.max(np.maximum.accumulate(np.maximum(total, 0.0)) - total))
