"""Kernels for the minute-level research panel used to explore ideas quickly.

The panel is the exploration path of the research loop (docs/project/research-loop.md). It
is built from one-second bars in a single pass and makes no claim of parity with the
verified second-by-second engine. Everything here is causal: a value at minute `i` reads
bars completed by the end of minute `i`. Labels are computed by separate functions and
stored in separate files.

Prices are in price units. Every published feature is divided by a volatility scale, a
range or a count, so it is unchanged when all prices or all sizes are multiplied by a
constant.
"""

import numpy as np
from numba import njit

MINUTE_NS = 60_000_000_000


def minute_bars(ts_ns, open_, high, low, close, volume):
    """Aggregate one contract's time-ordered one-second bars into UTC minutes.

    Returns the minute start, OHLC, volume, the number of seconds with a trade, the
    volume of seconds that closed up and down, and the sum of squared one-second close
    changes inside the minute. A second's direction is its close against its open, or
    against the previous second's close when those are equal. That is a proxy for signed
    flow, not the aggressor side.
    """
    minute = ts_ns // MINUTE_NS
    starts = np.flatnonzero(np.r_[True, minute[1:] != minute[:-1]])
    counts = np.diff(np.r_[starts, len(minute)])
    previous = np.r_[close[0], close[:-1]]
    direction = np.sign(close - open_)
    direction = np.where(direction == 0, np.sign(close - previous), direction)
    step = close - previous
    step[starts] = 0.0  # a change across a minute boundary belongs to no single minute
    return {
        "start_ns": minute[starts] * MINUTE_NS,
        "open": open_[starts],
        "high": np.maximum.reduceat(high, starts),
        "low": np.minimum.reduceat(low, starts),
        "close": close[starts + counts - 1],
        "volume": np.add.reduceat(volume, starts),
        "seconds": counts,
        "up_volume": np.add.reduceat(np.where(direction > 0, volume, 0.0), starts),
        "down_volume": np.add.reduceat(np.where(direction < 0, volume, 0.0), starts),
        "rv": np.add.reduceat(step * step, starts),
    }


@njit(cache=True)
def ew_rms(change, halflife, floor):
    """Exponentially weighted root mean square of the changes seen so far, never below
    `floor`. A missing change leaves the estimate where it was. The value at `i`
    includes change `i`."""
    out = np.empty(len(change))
    decay = 0.5 ** (1.0 / halflife)
    mean = 0.0
    weight = 0.0
    for i in range(len(change)):
        x = change[i]
        if x == x:
            mean = decay * mean + (1.0 - decay) * x * x
            weight = decay * weight + (1.0 - decay)
        if weight > 0.0:
            value = np.sqrt(mean / weight)
            out[i] = value if value > floor[i] else floor[i]
        else:
            out[i] = np.nan
    return out


@njit(cache=True)
def phase_rsi(close, era, step, period):
    """Wilder RSI of closes sampled every `step` rows, kept separately for each phase so
    that every row has the value of its own non-overlapping chain. Range 0 to 100. A
    chain starts again after a missing close and when `era` changes, which marks a
    break in the price series that no change may span."""
    n = len(close)
    out = np.full(n, np.nan)
    gain = np.zeros(step)
    loss = np.zeros(step)
    seen = np.zeros(step, np.int64)
    for i in range(step, n):
        change = close[i] - close[i - step]
        phase = i % step
        if change != change or era[i] != era[i - step]:
            seen[phase] = 0
            gain[phase] = 0.0
            loss[phase] = 0.0
            continue
        up = change if change > 0 else 0.0
        down = -change if change < 0 else 0.0
        seen[phase] += 1
        if seen[phase] <= period:
            gain[phase] += up / period
            loss[phase] += down / period
        else:
            gain[phase] = (gain[phase] * (period - 1) + up) / period
            loss[phase] = (loss[phase] * (period - 1) + down) / period
        if seen[phase] >= period:
            total = gain[phase] + loss[phase]
            out[i] = 50.0 if total == 0.0 else 100.0 * gain[phase] / total
    return out


@njit(cache=True)
def rolling_extremes(high, low, window):
    """Highest high and lowest low over the last `window` rows including the current one.
    Missing when any row in the window has a missing high. One pass with monotonic queues,
    so the cost does not grow with the window."""
    n = len(high)
    top = np.full(n, np.nan)
    bottom = np.full(n, np.nan)
    tops = np.empty(n, np.int64)  # rows whose highs decrease from head to tail
    bottoms = np.empty(n, np.int64)  # rows whose lows increase from head to tail
    t_head = t_tail = b_head = b_tail = 0
    missing = -1
    for i in range(n):
        if high[i] != high[i]:
            missing = i
            t_head = t_tail = b_head = b_tail = 0
            continue
        while t_tail > t_head and high[tops[t_tail - 1]] <= high[i]:
            t_tail -= 1
        tops[t_tail] = i
        t_tail += 1
        while b_tail > b_head and low[bottoms[b_tail - 1]] >= low[i]:
            b_tail -= 1
        bottoms[b_tail] = i
        b_tail += 1
        first = i - window + 1
        while tops[t_head] < first:
            t_head += 1
        while bottoms[b_head] < first:
            b_head += 1
        if first > missing and first >= 0:
            top[i] = high[tops[t_head]]
            bottom[i] = low[bottoms[b_head]]
    return top, bottom


def rolling_sum(values, window):
    """Sum of the last `window` rows including the current one; missing until full or
    when the window holds a missing value."""
    total = np.cumsum(np.where(np.isnan(values), 0.0, values))
    missing = np.cumsum(np.isnan(values))
    out = np.full(len(values), np.nan)
    out[window - 1 :] = total[window - 1 :] - np.r_[0.0, total[:-window]]
    gaps = missing[window - 1 :] - np.r_[0, missing[:-window]]
    out[window - 1 :][gaps > 0] = np.nan
    return out


@njit(cache=True)
def forward_labels(close, high, low, change, scale, group, horizon, stop, target):
    """Outcomes over the next `horizon` rows for a decision at each row's close.

    `scale` is the price distance of one unit (volatility times the square root of the
    horizon). `group` changes whenever the contract changes or coverage is unknown, and a
    label is missing when the horizon leaves the decision's group, so no label crosses a
    roll or an unknown stretch. Returns the forward move, favourable and adverse
    excursion for a long, the forward range, the log ratio of forward realized volatility
    to the decision's scale, and for each side the bracket result with stop and target
    in units: +1 target first, -1 stop first (also when one minute touches both), 0
    neither, with the realized move in units.
    """
    n = len(close)
    move = np.full(n, np.nan)
    mfe = np.full(n, np.nan)
    mae = np.full(n, np.nan)
    spread = np.full(n, np.nan)
    vol = np.full(n, np.nan)
    long_hit = np.full(n, np.nan)
    short_hit = np.full(n, np.nan)
    long_move = np.full(n, np.nan)
    short_move = np.full(n, np.nan)
    both = 0
    for i in range(n - horizon):
        unit = scale[i]
        if unit != unit or unit <= 0.0 or close[i] != close[i] or group[i + horizon] != group[i]:
            continue
        base = close[i]
        top = -np.inf
        bottom = np.inf
        squares = 0.0
        lh = 0.0
        sh = 0.0
        for j in range(i + 1, i + horizon + 1):
            if high[j] > top:
                top = high[j]
            if low[j] < bottom:
                bottom = low[j]
            squares += change[j] * change[j]
            if lh == 0.0:
                stopped = low[j] <= base - stop * unit
                reached = high[j] >= base + target * unit
                if stopped and reached:
                    both += 1
                if stopped:
                    lh = -1.0
                elif reached:
                    lh = 1.0
            if sh == 0.0:
                stopped = high[j] >= base + stop * unit
                reached = low[j] <= base - target * unit
                if stopped:
                    sh = -1.0
                elif reached:
                    sh = 1.0
        final = (close[i + horizon] - base) / unit
        move[i] = final
        mfe[i] = (top - base) / unit
        mae[i] = (base - bottom) / unit
        spread[i] = (top - bottom) / unit
        realized = np.sqrt(squares)
        vol[i] = np.log(realized / unit) if realized > 0.0 else np.nan
        long_hit[i] = lh
        short_hit[i] = sh
        long_move[i] = target if lh > 0 else (-stop if lh < 0 else final)
        short_move[i] = target if sh > 0 else (-stop if sh < 0 else -final)
    return move, mfe, mae, spread, vol, long_hit, short_hit, long_move, short_move, both


@njit(cache=True)
def phase_atr(high, low, close, era, step, period, floor):
    """Wilder average true range of `step`-row candles, kept separately for each phase as
    `phase_rsi` keeps its chains, and never below `floor` at that row. `high` and `low` are
    each candle's extremes over the `step` rows ending at the row, missing when any of those
    rows is. A phase starts again after a missing candle and when `era` changes between it
    and the same phase's previous candle, so no true range spans an unmeasured roll gap."""
    n = len(close)
    out = np.full(n, np.nan)
    atr = np.zeros(step)
    count = np.zeros(step, np.int64)
    prev = np.full(step, np.nan)
    for i in range(n):
        p = i % step
        if high[i] != high[i] or low[i] != low[i] or close[i] != close[i]:
            atr[p] = 0.0
            count[p] = 0
            prev[p] = np.nan
            continue
        tr = high[i] - low[i]
        if prev[p] == prev[p]:
            if era[i] == era[i - step]:
                tr = max(high[i], prev[p]) - min(low[i], prev[p])
            else:
                atr[p] = 0.0
                count[p] = 0
        prev[p] = close[i]
        count[p] += 1
        if count[p] <= period:
            atr[p] += tr / period
        else:
            atr[p] = (atr[p] * (period - 1) + tr) / period
        if count[p] >= period:
            out[i] = atr[p] if atr[p] > floor[i] else floor[i]
    return out


def close_pivots(value, observed, scale, ends, precision, chunk=1 << 18):
    """Confirmed pivots of one minute series with the engine's swing detector
    (`native_pivots.ClosePivots`): a high is confirmed by the first observed value at least
    one `scale` below it, with the threshold frozen from the row before the high was set.

    The detector compares fixed-point values, as the engine does: `value` and `scale` are
    multiplied by `precision` and the values rounded, so a reversal of exactly one
    threshold confirms whatever the price unit. A missing value ends the segment and
    publishes an unknown record, so nothing before a break is compared with anything after
    it. Rows are fed in chunks that carry the detector's state, which bounds its buffers.

    Returns the high and the low records (`native_pivots.RECORD`, levels back in the
    value's unit) in time order, unknown records included. A record is known from its
    `asof_ns`, the end of the minute that confirmed it."""
    from .native_pivots import RECORD, ClosePivots

    fixed = np.rint(np.asarray(value, np.float64) * precision)
    threshold = np.asarray(scale, np.float64) * precision
    observed = np.asarray(observed, bool)
    ends = np.asarray(ends, np.int64)
    detector = ClosePivots(1, 0.0, precision)
    found = {"high": [], "low": []}
    for first in range(0, len(fixed), chunk):
        part = slice(first, first + chunk)
        rows = np.arange(first, min(first + chunk, len(fixed)), dtype=np.int64)
        result = detector.advance(fixed[part], observed[part], threshold[part], rows, ends[part])
        for side in found:
            found[side].append(result[side])
    return tuple(
        np.concatenate(found[side]) if found[side] else np.empty(0, RECORD)
        for side in ("high", "low")
    )


def pivot_state(high, low, ends):
    """The latest known high and low record at each minute end, and the structure they make.

    Returns the two as-of records and `trend`: +1 after a higher high and a higher low, -1
    after a lower high and a lower low, 0 for any other known pair, missing until both
    comparisons exist. `leg` is +1 when the latest confirmation was a low (the series has
    turned up since it) and -1 when it was a high."""
    from .native_pivots import asof

    top, bottom = asof(high, ends), asof(low, ends)

    def classes(records):
        cls = records["classification"].astype(np.float64)
        return np.where(cls == 2, np.nan, cls)

    up, down = classes(top), classes(bottom)
    trend = np.where(np.isfinite(up + down), np.where(up == down, up, 0.0), np.nan)
    t_high, t_low = top["confirmed_ns"], bottom["confirmed_ns"]
    leg = np.where(np.maximum(t_high, t_low) < 0, np.nan, np.where(t_low > t_high, 1.0, -1.0))
    return top, bottom, trend, leg
