"""Confirmed close-based pivots for one native delivery and timeframe."""

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from . import kernels, swings
from .native_indicators import PERIOD, NativeIndicators
from .native_windows import VALID
from .timeframes import SLOTS

RSI_FLOOR = 0.25
RSI_PRECISION = 1_000_000
RSI_SCALE = SLOTS * RSI_PRECISION
RECORD = np.dtype(
    [
        ("asof_ns", "i8"),
        ("extreme_ns", "i8"),
        ("confirmed_ns", "i8"),
        ("level", "f8"),
        ("threshold", "f8"),
        ("classification", "i1"),
    ]
)
UNKNOWN = (-1, -1, -1, np.nan, np.nan, 2)


def asof(timeline, ends):
    """Latest confirmed side at each end, including missing state before the first record."""
    blank = np.array([UNKNOWN], dtype=RECORD)
    return np.concatenate((blank, timeline))[timeline["asof_ns"].searchsorted(ends, side="right")]


class ClosePivots:
    """One chronological additive series. Each side publishes confirmations and resets."""

    STATE = ("detector", "previous_scale", "active", "latest")

    def __init__(self, step, floor, units_per_point=1):
        self.detector = swings.Detector(swings.ADDITIVE, 1, step)
        self.floor = floor
        self.units_per_point = units_per_point
        self.previous_scale = np.nan
        self.active = False
        self.latest = {side: np.array([UNKNOWN], dtype=RECORD) for side in ("high", "low")}

    def advance(self, values, observed, ranges, ordinals, ends):
        # Both detector series use an integer grid. Wilder seeding can put a
        # mathematically integral range a few ULPs above an exact reversal.
        nearest = np.rint(ranges)
        integral = np.abs(ranges - nearest) <= PERIOD * np.spacing(ranges)
        scale = np.maximum(np.where(integral, nearest, ranges), self.floor)
        frozen = np.r_[self.previous_scale, scale[:-1]]
        self.previous_scale = scale[-1]
        ready = np.isfinite(values) & np.isfinite(scale) & np.isfinite(frozen)
        rows = dict(
            missing=~ready,
            theta=frozen,
            atr=frozen,
            group=ordinals,
            pub=ordinals,
            emit=np.zeros(len(ends), bool),
        )
        where = np.flatnonzero(ready & observed)
        zero = np.zeros(len(where), np.int64)
        obs = dict(value=values[where], row=where, at=ends[where], size=zero, side=zero)
        _, events, metrics = self.detector.advance(obs, rows)
        resets = ends[~ready & np.r_[self.active, ready[:-1]]]
        self.active = bool(ready[-1])
        result = {}
        for side, kind in (("high", swings.HIGH), ("low", swings.LOW)):
            mask = events[:, swings.E_KIND] == kind
            e = events[mask]
            records = np.empty(len(e) + len(resets), dtype=RECORD)
            records[:] = UNKNOWN
            records["asof_ns"][: len(resets)] = resets
            pivots = records[len(resets) :]
            pivots["asof_ns"] = pivots["confirmed_ns"] = e[:, swings.E_AT]
            pivots["extreme_ns"] = e[:, swings.E_EXT_AT]
            pivots["level"] = metrics[mask, swings.X_LEVEL] / self.units_per_point
            pivots["threshold"] = metrics[mask, swings.X_THETA] / self.units_per_point
            cls = e[:, swings.E_CLS]
            pivots["classification"] = np.where(cls == swings.NONE, 2, cls)
            records.sort(order="asof_ns")
            if len(records):
                self.latest[side] = records[-1:].copy()
            result[side] = records
        return result


class NativePivots:
    STATE = ("indicators", "price", "rsi", "ring", "tail", "scale")

    def __init__(self, frame, tick_size):
        self.frame = frame
        self.indicators = NativeIndicators(frame, tick_size)
        self.price = ClosePivots(frame.seconds, tick_size)
        self.rsi = ClosePivots(frame.seconds, RSI_FLOOR * RSI_SCALE, RSI_SCALE)
        self.ring = np.full(SLOTS - 1, np.nan)
        self.tail = self.ring.copy()
        self.scale = kernels.PhaseState(SLOTS, prev="nan", atr="zero", count="count")

    def update(self, rows, ends, first):
        offsets, windows, indicators, observed = self.indicators.completed(rows, ends, first)
        if not len(offsets):
            return {}
        return self.advance(
            windows, indicators, observed, (first + offsets) // self.frame.seconds, ends[offsets]
        )

    def advance(self, windows, indicators, observed, ordinals, at):
        closes = np.where(windows[:, 5] == VALID, windows[:, 3], np.nan)
        price = self.price.advance(closes, observed, indicators[:, 1], ordinals, at)
        full = np.r_[self.ring, np.rint(indicators[:, 0] * RSI_PRECISION)]
        scaled_mean = sliding_window_view(full, SLOTS).sum(axis=1)
        self.ring = full[-(SLOTS - 1) :].copy()
        full = np.r_[self.tail, scaled_mean]
        history = sliding_window_view(full, SLOTS)
        hi, lo = history.max(axis=1), history.min(axis=1)
        self.tail = full[-(SLOTS - 1) :].copy()
        atr = np.empty(len(at))
        s = self.scale
        kernels.wilder_atr(
            hi,
            lo,
            scaled_mean,
            np.isfinite(hi),
            ordinals % SLOTS,
            PERIOD,
            s.prev,
            s.atr,
            s.count,
            atr,
            True,
        )
        rsi = self.rsi.advance(scaled_mean, np.ones(len(at), bool), atr, ordinals, at)
        return {
            **{"price_" + k: v for k, v in price.items()},
            **{"rsi_" + k: v for k, v in rsi.items()},
        }

    def opening(self, at):
        """Seed each session's timeline from its own delivery's prior state."""
        out = {}
        for name, series in (("price", self.price), ("rsi", self.rsi)):
            for side, record in series.latest.items():
                seed = record.copy()
                seed["asof_ns"] = at
                out[name + "_" + side] = seed
        return out
