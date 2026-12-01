"""Decision-time features for one delivery. Each row is a completed timeframe emission."""

import numpy as np

from .features import Unit
from .market import PX, SECOND
from .native_pivots import NativePivots, asof
from .native_windows import EMPTY, VALID

# Raw ATR accompanies the matrix for audit; only named and normalized columns enter models.
FEATURES = (
    ("rsi", Unit.INDEX),
    ("ret_atr", Unit.ATR),
    ("price_high_class", Unit.RATIO),
    ("price_low_class", Unit.RATIO),
    ("rsi_high_class", Unit.RATIO),
    ("rsi_low_class", Unit.RATIO),
    ("consolidating", Unit.FLAG),
    ("pivot_scale_ratio", Unit.RATIO),
    ("high_agreement", Unit.RATIO),
    ("low_agreement", Unit.RATIO),
    ("relative_volume", Unit.RATIO),
    ("volume_confirmed_direction", Unit.RATIO),
)
CLOCKS = (
    ("since_segment_open", Unit.SECONDS),
    ("until_segment_close", Unit.SECONDS),
    ("since_fomc", Unit.SECONDS),
    ("until_fomc", Unit.SECONDS),
)


def clock_rows(ends, intervals, calendar_known_at, releases):
    """Seconds on the UTC clock. Release records are (known_at, scheduled_at)."""
    opens, closes = np.asarray(intervals, dtype=np.int64).T
    pos = np.searchsorted(closes, ends)
    if np.any(pos >= len(closes)) or np.any(ends <= opens[pos]):
        raise ValueError("Clock outside scheduled interval")
    out = np.full((len(ends), len(CLOCKS)), np.nan)
    out[:, 0] = (ends - opens[pos]) / SECOND
    if calendar_known_at is not None:
        out[:, 1] = np.where(ends >= calendar_known_at, (closes[pos] - ends) / SECOND, np.nan)
    for known, at in releases:
        since = np.where((ends >= known) & (ends >= at), (ends - at) / SECOND, np.nan)
        until = np.where((ends >= known) & (ends <= at), (at - ends) / SECOND, np.nan)
        out[:, 2] = np.fmin(out[:, 2], since)
        out[:, 3] = np.fmin(out[:, 3], until)
    return out


class DeliveryFrame:
    STATE = ("pivots", "volume_baseline", "latest", "latest_end", "latest_atr")

    def __init__(self, frame, tick):
        self.pivots = NativePivots(frame, tick)
        self.volume_baseline = np.empty(0)
        self.latest = np.full(len(FEATURES), np.nan)
        self.latest_end = -1
        self.latest_atr = np.nan

    def chunk(self, rows, ends, first, session_first):
        stream = self.pivots
        offsets, windows, values, observed = stream.indicators.completed(rows, ends, first)
        at = ends[offsets]
        out = np.full((len(at), len(FEATURES)), np.nan)
        volume = np.full(len(at), np.nan)
        atr = values[:, 1] / PX
        if not len(at):
            return at, out, atr, volume, {}
        ordinals = (first + offsets) // stream.frame.seconds
        seeds = stream.opening(at[0])
        changes = stream.advance(windows, values, observed, ordinals, at)
        sides = []
        for k in ("price_high", "price_low", "rsi_high", "rsi_low"):
            sides.append(asof(np.concatenate((seeds[k], changes[k])), at))
        out[:, 0] = values[:, 0]
        out[:, 1] = values[:, 2]
        for col, side in enumerate(sides, 2):
            cls = side["classification"]
            out[:, col] = np.where(cls == 2, np.nan, cls)
        ph, pl, rh, rl = out[:, 2:6].T
        out[:, 6] = np.where(np.isfinite(ph + pl), (ph < 0) & (pl > 0), np.nan)
        high, low = sides[:2]
        recent_high = high["confirmed_ns"] > low["confirmed_ns"]
        hscale, lscale = high["threshold"], low["threshold"]
        out[:, 7] = np.where(recent_high, hscale / lscale, lscale / hscale)
        out[:, 8] = ph * rh
        out[:, 9] = pl * rl
        usable = np.isin(windows[:, 5], (VALID, EMPTY))
        volume[usable] = windows[usable, 4]
        idx = (first + offsets - session_first) // stream.frame.seconds
        valid = idx < len(self.volume_baseline)
        if valid.any():
            denom = self.volume_baseline[idx[valid]]
            out[valid, 10] = volume[valid] / np.where(denom > 0, denom, np.nan)
        rel = out[:, 10]
        direction = np.where(ph == pl, ph, 0)
        out[:, 11] = np.where(np.isfinite(ph + pl + rel), direction * (rel > 1), np.nan)
        self.latest = out[-1].copy()
        self.latest_end = int(at[-1])
        self.latest_atr = float(atr[-1])
        return at, out, atr, volume, changes

    def session(self, rows, ends, first, chunk_size=8192):
        # A seed makes as-of joining to the first seconds of a session self-contained.
        pieces = [
            (np.array([self.latest_end]), self.latest[None, :].copy(), np.array([self.latest_atr]))
        ]
        timelines = {k: [v] for k, v in self.pivots.opening(ends[0]).items()}
        volumes = []
        for i in range(0, len(ends), chunk_size):
            at, features, atr, volume, changes = self.chunk(
                rows[i : i + chunk_size], ends[i : i + chunk_size], first + i, first
            )
            pieces.append((at, features, atr))
            volumes.append(volume)
            for k, v in changes.items():
                timelines[k].append(v)
        self.volume_baseline = np.concatenate(volumes)
        times, matrix, atrs = (np.concatenate(col) for col in zip(*pieces, strict=True))
        return dict(
            end_ns=times,
            features=matrix,
            atr_price=atrs,
            **{k: np.concatenate(v) for k, v in timelines.items()},
        )
