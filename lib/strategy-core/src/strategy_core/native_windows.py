"""Exact integer OHLCV on a dense scheduled-second clock; zero volume denotes no print.

Rows contain open, high, low, close, volume and an unknown-coverage flag. A result
row adds status in the final column (VALID, EMPTY, GAP or WARMUP). Only VALID prices
are meaningful. Volume on a GAP is partial; warm-up results are blank.
"""

from collections import deque

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from .timeframes import FAST, MIDDLE, SLOW

FRAMES = (FAST, MIDDLE, SLOW)
VALID, EMPTY, GAP, WARMUP = range(4)


def bulk(rows, first, step):
    """Aggregate aligned groups of scheduled seconds, then slide 60 groups."""
    if (first - 1) % step or len(rows) % step:
        raise ValueError("Input must contain complete step groups")
    groups = rows.reshape(-1, step, 6)
    traded = groups[:, :, 4] > 0
    n = len(groups)
    out = np.zeros((n, 6), dtype=np.int64)
    out[:, 5] = WARMUP
    if n < 60:
        return out
    idx = np.arange(n)
    starts = groups[idx, traded.argmax(axis=1), 0]
    ends = groups[idx, step - 1 - traded[:, ::-1].argmax(axis=1), 3]
    has = traded.any(axis=1)
    info = np.iinfo(np.int64)
    highs = np.where(traded, groups[:, :, 1], info.min).max(axis=1)
    lows = np.where(traded, groups[:, :, 2], info.max).min(axis=1)

    def windows(values):
        return sliding_window_view(values, 60)

    observed = windows(has)
    result = out[59:]
    result[:, 0] = starts[np.arange(n - 59) + observed.argmax(axis=1)]
    result[:, 1] = windows(highs).max(axis=1)
    result[:, 2] = windows(lows).min(axis=1)
    result[:, 3] = ends[np.arange(59, n) - observed[:, ::-1].argmax(axis=1)]
    result[:, 4] = windows(groups[:, :, 4].sum(axis=1)).sum(axis=1)
    missing = windows(groups[:, :, 5].any(axis=1)).any(axis=1)
    result[:, 5] = np.where(missing, GAP, np.where(observed.any(axis=1), VALID, EMPTY))
    result[result[:, 5] != VALID, :4] = 0
    return out


class LiveWindow:
    """Consume a single completed second per call. Keep only observations in the window."""

    def __init__(self, step):
        self.step = step
        self.width = step * 60
        self.seen = 0
        self.bars = deque()
        self.highs = deque()
        self.lows = deque()
        self.volume = 0
        self.last_gap = -self.width
        self.last = None

    def update(self, ordinal, row):
        if self.last is not None and ordinal != self.last + 1:
            raise ValueError("Nonconsecutive slot ordinal")
        self.last = ordinal
        self.seen += 1
        if row[5]:
            self.last_gap = ordinal
        cutoff = ordinal - self.width
        if self.bars and self.bars[0][0] <= cutoff:
            self.volume -= self.bars.popleft()[3]
        for queue in (self.highs, self.lows):
            if queue and queue[0][0] <= cutoff:
                queue.popleft()
        volume = row[4]
        if volume:
            self.volume += volume
            self.bars.append((ordinal, row[0], row[3], volume))
            while self.highs and self.highs[-1][1] <= row[1]:
                self.highs.pop()
            while self.lows and self.lows[-1][1] >= row[2]:
                self.lows.pop()
            self.highs.append((ordinal, row[1]))
            self.lows.append((ordinal, row[2]))
        if ordinal % self.step:
            return None
        if self.seen < self.width:
            return (0, 0, 0, 0, 0, WARMUP)
        if self.last_gap > cutoff or not self.bars:
            return (0, 0, 0, 0, self.volume, GAP if self.last_gap > cutoff else EMPTY)
        return (
            self.bars[0][1],
            self.highs[0][1],
            self.lows[0][1],
            self.bars[-1][2],
            self.volume,
            VALID,
        )
