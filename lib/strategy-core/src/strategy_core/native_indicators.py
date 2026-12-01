"""Wilder indicators over one delivery's completed same-phase native windows."""

import numpy as np

from . import kernels
from .features import FeatureSpec, Unit
from .market import PX
from .native_windows import VALID, bulk
from .timeframes import SLOTS

PERIOD = 14
FEATURES = (
    FeatureSpec("rsi", Unit.INDEX, "Wilder RSI of same-phase closes"),
    FeatureSpec("ret_atr", Unit.ATR, "Same-phase close change over one-tick-floored ATR"),
)
COLUMNS = ("rsi", "atr_price", "ret_atr")


class NativeIndicators:
    """One timeframe, carried across contiguous chunks on the scheduled-second clock."""

    STATE = ("next_ordinal", "tail", "latest", "latest_end", "rsi", "atr", "change_prev")

    def __init__(self, frame, tick_size):
        if tick_size <= 0:
            raise ValueError("Expected a positive fixed-point tick size")
        self.step = frame.seconds
        self.tick_size = tick_size
        self.next_ordinal = -1
        self.tail = np.empty((0, 6), dtype=np.int64)
        self.latest = np.full(len(COLUMNS), np.nan)
        self.latest_end = -1
        self.rsi = kernels.PhaseState(SLOTS, prev="nan", gain="zero", loss="zero", count="count")
        self.atr = kernels.PhaseState(SLOTS, prev="nan", atr="zero", count="count")
        self.change_prev = np.full(SLOTS, np.nan)

    def emissions(self, windows, ordinals):
        values = self._fixed_emissions(windows, ordinals)
        values[:, 1] /= PX
        return values

    def _fixed_emissions(self, windows, ordinals):
        phase = (ordinals // self.step) % SLOTS
        valid = windows[:, 5] == VALID
        high, low, close = windows[:, 1:4].astype(np.float64).T
        values = np.empty((len(windows), len(COLUMNS)))
        rsi, atr, change = values.T
        r, a = self.rsi, self.atr
        kernels.wilder_rsi(close, valid, phase, PERIOD, r.prev, r.gain, r.loss, r.count, rsi, True)
        kernels.wilder_atr(
            high, low, close, valid, phase, PERIOD, a.prev, a.atr, a.count, atr, True
        )
        kernels.phase_change(close, valid, phase, self.change_prev, change)
        change /= np.maximum(atr, self.tick_size)
        return values

    def completed(self, rows, ends, first):
        """Return offsets, windows, indicators with fixed-point ATR, and observed-step flags."""
        if len(rows) != len(ends) or not len(rows):
            raise ValueError("Invalid indicator chunk length")
        if self.next_ordinal == -1:
            if (first - 1) % self.step:
                raise ValueError("Start the delivery at a step boundary")
        elif first != self.next_ordinal:
            raise ValueError("Nonconsecutive indicator chunk")
        self.next_ordinal = first + len(rows)
        joined = np.concatenate((self.tail, rows))
        start = first - len(self.tail)
        complete = len(joined) // self.step * self.step
        offsets = np.arange((-first) % self.step, len(rows), self.step)
        ordinals = offsets + first
        values = np.empty((0, len(COLUMNS)))
        windows = np.empty((0, 6), dtype=np.int64)
        observed = np.empty(0, dtype=bool)
        if len(offsets):
            windows = bulk(joined[:complete], start, self.step)
            windows = windows[-len(offsets) :]
            values = self._fixed_emissions(windows, ordinals)
            observed = (
                joined[complete - len(offsets) * self.step : complete, 4]
                .reshape(-1, self.step)
                .any(axis=1)
            )
        # Keep enough complete groups for the next rolling window plus any partial step.
        self.tail = joined[max(0, complete - (SLOTS - 1) * self.step) :].copy()
        return offsets, windows, values, observed

    def update(self, rows, ends, first, *, join=True):
        """Consume any nonempty chunk; optionally join emissions to each second."""
        offsets, _, values, _ = self.completed(rows, ends, first)
        values[:, 1] /= PX
        result = None
        if join:
            source = np.searchsorted(offsets, np.arange(len(rows)), side="right")
            result = (
                np.vstack((self.latest, values))[source],
                np.r_[self.latest_end, ends[offsets]][source],
            )
        if len(values):
            self.latest = values[-1].copy()
            self.latest_end = ends[offsets[-1]]
        return result
