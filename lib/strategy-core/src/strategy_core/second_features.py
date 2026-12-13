"""Delivery-local features. Every emission is the end of one scheduled trading second."""

from dataclasses import dataclass

import numpy as np
from numba import njit

from . import kernels
from .decision_structure import invalidation, trend
from .features import Unit
from .market import PX, SECOND
from .native_pivots import RECORD, RSI_FLOOR, RSI_PRECISION, ClosePivots, asof
from .native_windows import EMPTY, GAP, VALID, WARMUP

FRAMES = (1, 15, 60)
MOMENTUM = (5, 15, 60)
PERIOD = 14
DECAY = 0.5 ** (1 / 1380)


@dataclass(frozen=True)
class Input:
    unit: Unit
    description: str
    readiness: str


def inventory():
    features = {}
    for minutes in FRAMES:
        candle = f"{minutes}-minute"
        features[f"rsi_{minutes}"] = Input(
            Unit.INDEX, f"Wilder RSI(14) of {candle} closes", "15 valid same-phase closes"
        )
        features[f"ret_atr_{minutes}"] = Input(
            Unit.ATR,
            f"{candle} close change divided by tick-floored Wilder ATR(14)",
            "14 valid same-phase ranges and a previous close",
        )
        features[f"range_atr_{minutes}"] = Input(
            Unit.ATR, f"{candle} range in ATRs", "14 valid same-phase ranges"
        )
        for name, unit, description in (
            ("price_high_class", Unit.RATIO, "Classification of the confirmed price high"),
            ("price_low_class", Unit.RATIO, "Classification of the confirmed price low"),
            ("consolidating", Unit.FLAG, "A lower price high and higher price low"),
            (
                "pivot_scale_ratio",
                Unit.RATIO,
                "Newest price pivot threshold over the opposite threshold",
            ),
            ("price_trend", Unit.RATIO, "Direction of confirmed highs and lows"),
            ("opposing_breach", Unit.FLAG, "Observed close breached the opposing level"),
            ("trend_invalidated", Unit.FLAG, "Persistent invalidation of the active trend"),
            ("support_distance", Unit.ATR, "Directional distance to confirmed support in ATRs"),
        ):
            features[f"{name}_{minutes}"] = Input(
                unit, description + f" on the {candle} frame", "Confirmed classified price pivots"
            )
        for name, description in (
            ("rsi_trend", "Direction of confirmed RSI highs and lows"),
            ("rsi_high_class", "Classification of the confirmed RSI high"),
            ("rsi_low_class", "Classification of the confirmed RSI low"),
        ):
            features[f"{name}_{minutes}"] = Input(
                Unit.RATIO,
                f"{description} on the {candle} frame",
                "Confirmed classified RSI pivots",
            )
        for side in ("high", "low"):
            features[f"{side}_agreement_{minutes}"] = Input(
                Unit.RATIO,
                f"Price and RSI {side} classification product on the {candle} frame",
                f"Confirmed classified price and RSI {side}s",
            )
        for name, description, readiness in (
            (
                "bull_div_low",
                "Bullish low divergence (lower price low, higher RSI low)",
                "Confirmed classified price and RSI lows",
            ),
            (
                "hidden_bull_div_low",
                "Hidden bullish low divergence (higher price low, lower RSI low)",
                "Confirmed classified price and RSI lows",
            ),
            (
                "bear_div_high",
                "Bearish high divergence (higher price high, lower RSI high)",
                "Confirmed classified price and RSI highs",
            ),
            (
                "hidden_bear_div_high",
                "Hidden bearish high divergence (lower price high, higher RSI high)",
                "Confirmed classified price and RSI highs",
            ),
        ):
            features[f"{name}_{minutes}"] = Input(
                Unit.FLAG, f"{description} on the {candle} frame", readiness
            )
        for series_name, series_label in (("price", "price"), ("rsi", "RSI")):
            for side in ("high", "low"):
                features[f"seconds_since_{series_name}_{side}_{minutes}"] = Input(
                    Unit.SECONDS,
                    f"Seconds since latest confirmed {series_label} {side} on the {candle} frame",
                    f"Confirmed {series_label} {side}",
                )
        for side in ("high", "low"):
            features[f"rsi_{side}_level_{minutes}"] = Input(
                Unit.INDEX,
                f"Level of the latest confirmed RSI {side} on the {candle} frame",
                f"Confirmed RSI {side}",
            )
            features[f"rsi_{side}_delta_{minutes}"] = Input(
                Unit.RSI_POINTS,
                f"Delta between latest and previous confirmed RSI {side}s on the {candle} frame",
                f"Two confirmed RSI {side}s in the same segment",
            )
            features[f"price_{side}_delta_atr_{minutes}"] = Input(
                Unit.ATR,
                f"Delta between latest and previous confirmed price {side}s in ATRs"
                f" on the {candle} frame",
                f"Two confirmed price {side}s in the same segment and ready ATR",
            )
        for comparison, side in (("above", "high"), ("below", "low")):
            features[f"close_{comparison}_{side}_{minutes}"] = Input(
                Unit.FLAG,
                f"Observed close {comparison} the confirmed {side} on the {candle} frame",
                f"Valid candle, observed close and a confirmed {side}",
            )
        features[f"relative_volume_{minutes}"] = Input(
            Unit.RATIO,
            f"{candle} volume over the prior session at the same scheduled offset",
            "Covered prior-session window with positive volume",
        )
        features[f"volume_confirmed_direction_{minutes}"] = Input(
            Unit.RATIO,
            f"{candle} price trend confirmed by relative volume above one",
            "Price trend and relative volume ready",
        )
        features[f"rsi_change_{minutes}"] = Input(
            Unit.RSI_POINTS,
            "Same-phase change in Wilder RSI",
            "Two consecutive ready same-phase RSI values",
        )
    for minutes in MOMENTUM:
        features[f"mom_{minutes}"] = Input(
            Unit.ATR,
            f"Change over {minutes} scheduled minutes in volatility units",
            "Valid endpoints, covered interval and initialized minute volatility",
        )
    features["vol_ticks"] = Input(
        Unit.RATIO,
        "Same-phase one-minute RMS volatility in ticks",
        "Two valid same-phase minute closes",
    )
    features["volume_prior_20"] = Input(
        Unit.RATIO,
        "Previous session volume divided by the mean of the previous 20 sessions",
        "20 completed covered sessions with positive mean volume",
    )
    for window in MOMENTUM:
        features[f"flow_{window}"] = Input(
            Unit.RATIO,
            f"Candle-direction volume imbalance over {window} minutes",
            "Covered interval with directional volume",
        )
    features["activity_5"] = Input(
        Unit.RATIO,
        "Share of the previous 300 seconds with a print",
        "300 covered scheduled seconds",
    )
    for days in (1, 5, 20):
        features[f"mom_d{days}"] = Input(
            Unit.ATR,
            f"Change from the close {days} clearing dates ago in daily volatility units",
            f"{days} covered prior clearing dates and initialized daily volatility",
        )
    for key, label in (
        ("prev_high", "prior clearing-date high"),
        ("prev_low", "prior clearing-date low"),
        ("from_open", "current clearing-date open"),
    ):
        features[key] = Input(
            Unit.ATR,
            f"Distance from the {label} in daily volatility units",
            "Known level and volatility from completed clearing dates",
        )
    return features


@njit(cache=True)
def candles(rows, width):
    """Exact OHLCV, linear time even for the 3,600-second window."""
    n = len(rows)
    out = np.zeros((n, 6), np.int64)
    highs = np.empty(n, np.int64)
    lows = np.empty(n, np.int64)
    high_start = high_end = low_start = low_end = 0
    first = 0
    last = -1
    gap = -width
    volume = 0
    for i in range(n):
        expired = i - width
        if expired >= 0:
            volume -= rows[expired, 4]
        first = max(first, expired + 1)
        if high_start < high_end and highs[high_start] <= expired:
            high_start += 1
        if low_start < low_end and lows[low_start] <= expired:
            low_start += 1
        if rows[i, 5]:
            gap = i
        if rows[i, 4]:
            last = i
            volume += rows[i, 4]
            while high_end > high_start and rows[highs[high_end - 1], 1] <= rows[i, 1]:
                high_end -= 1
            highs[high_end] = i
            high_end += 1
            while low_end > low_start and rows[lows[low_end - 1], 2] >= rows[i, 2]:
                low_end -= 1
            lows[low_end] = i
            low_end += 1
        while first <= i and rows[first, 4] == 0:
            first += 1
        if i + 1 < width:
            out[i, 5] = WARMUP
            continue
        out[i, 4] = volume
        if gap > expired or first > i:
            out[i, 5] = GAP if gap > expired else EMPTY
            continue
        out[i, 0] = rows[first, 0]
        out[i, 1] = rows[highs[high_start], 1]
        out[i, 2] = rows[lows[low_start], 2]
        out[i, 3] = rows[last, 3]
    return out


@njit(cache=True)
def volatility(changes, phases, mean, weight):
    out = np.full(len(changes), np.nan)
    for i, x in enumerate(changes):
        p = phases[i]
        if np.isfinite(x):
            mean[p] = DECAY * mean[p] + (1 - DECAY) * x * x
            weight[p] = DECAY * weight[p] + (1 - DECAY)
            out[i] = np.sqrt(mean[p] / weight[p])
    return out


def _asof_deltas(opening, events, prev_level, ends, scale_factor=1.0):
    """Latest (level - previous_level) at each end, plus the updated previous level.

    When `scale_factor != 1.0` (e.g. `PX` for fixed-point price pivots), levels are
    recovered to exact integer native units before subtraction to avoid float64 ULP
    drift across price rescaling.
    """

    def _level(val):
        f = float(val)
        if scale_factor == 1.0 or not np.isfinite(f):
            return f
        return float(np.rint(f * scale_factor))

    curr = _level(opening["level"][0])
    prev = float(prev_level)
    m = len(events)
    ts = np.empty(m + 1, dtype=np.int64)
    deltas = np.empty(m + 1, dtype=np.float64)
    ts[0] = opening["asof_ns"][0]
    deltas[0] = curr - prev
    for i in range(m):
        ts[i + 1] = events["asof_ns"][i]
        if events["confirmed_ns"][i] < 0:
            prev = np.nan
            curr = np.nan
            deltas[i + 1] = np.nan
        else:
            prev = curr
            curr = _level(events["level"][i])
            deltas[i + 1] = curr - prev
    idx = ts.searchsorted(ends, side="right")
    return np.concatenate(([np.nan], deltas))[idx], prev


def _confirmed_records(records):
    mask = (records["asof_ns"] >= 0) & (records["confirmed_ns"] >= 0)
    return records[mask].copy() if mask.any() else np.empty(0, dtype=RECORD)


def _recency_seconds(side, ends):
    confirmed = side["confirmed_ns"] >= 0
    elapsed = (ends - np.where(confirmed, side["confirmed_ns"], ends)) / SECOND
    return np.where(confirmed, elapsed, np.nan)


class Frame:
    STATE = (
        "rsi",
        "atr",
        "previous",
        "pivots",
        "latch",
        "rsi_pivots",
        "rsi_tail",
        "rsi_bars",
        "rsi_scale",
        "previous_rsi",
        "prior_volume",
        "session_volume",
        "prev_pivot_level",
    )

    def __init__(self, width, tick):
        self.width = width
        self.rsi = kernels.PhaseState(width, prev="nan", gain="zero", loss="zero", count="count")
        self.atr = kernels.PhaseState(width, prev="nan", atr="zero", count="count")
        self.previous = np.full(width, np.nan)
        self.pivots = ClosePivots(1, tick, PX)
        self.rsi_pivots = ClosePivots(1, RSI_FLOOR * RSI_PRECISION * width, RSI_PRECISION * width)
        self.rsi_tail = np.empty(0)
        self.rsi_bars = np.empty((0, 6), np.int64)
        self.rsi_scale = kernels.PhaseState(width, prev="nan", atr="zero", count="count")
        self.previous_rsi = np.full(width, np.nan)
        self.prior_volume = np.empty(0)
        self.session_volume = np.empty(0)
        self.latch = np.array([0, -1, -1], dtype=np.int64)
        self.prev_pivot_level = np.full(4, np.nan, dtype=np.float64)
        self.last_pivots = {}

    def advance(self, bars, ordinals, ends, raw, tick):
        valid = bars[:, 5] == VALID
        phase = ordinals % self.width
        hi, lo, close = bars[:, 1:4].astype(float).T
        rsi, atr, change = np.empty((3, len(ends)))
        s = self.rsi
        kernels.wilder_rsi(close, valid, phase, PERIOD, s.prev, s.gain, s.loss, s.count, rsi, True)
        s = self.atr
        kernels.wilder_atr(hi, lo, close, valid, phase, PERIOD, s.prev, s.atr, s.count, atr, True)
        kernels.phase_change(close, valid, phase, self.previous, change)
        scale = np.maximum(atr, tick)
        opening = {k: v.copy() for k, v in self.pivots.latest.items()}
        printed = (raw[:, 4] > 0) & (raw[:, 5] == 0)
        events = self.pivots.advance(np.where(valid, close, np.nan), printed, atr, ordinals, ends)
        sides = {k: asof(np.concatenate((opening[k], v)), ends) for k, v in events.items()}
        high, low = sides["high"], sides["low"]

        def classification(side):
            return np.where(side["classification"] == 2, np.nan, side["classification"])

        ph, pl = classification(high), classification(low)
        direction = trend(ph, pl)
        # Sum rounded RSI over all phases. Integer prefix sums preserve chunk parity.
        chain = np.r_[self.rsi_tail, np.rint(rsi * RSI_PRECISION)]
        sums = np.r_[np.int64(0), np.cumsum(np.nan_to_num(chain).astype(np.int64))]
        gaps = np.r_[0, np.cumsum(~np.isfinite(chain))]
        scaled = np.full(len(chain), np.nan)
        if len(chain) >= self.width:
            scaled[self.width - 1 :] = np.where(
                gaps[self.width :] == gaps[: -self.width],
                sums[self.width :] - sums[: -self.width],
                np.nan,
            )
        self.rsi_tail = chain[-(self.width - 1) :].copy()
        current = scaled[-len(ends) :]
        history = np.zeros((len(ends), 6), np.int64)
        history[:, :4] = np.nan_to_num(current).astype(np.int64)[:, None]
        history[:, 4] = np.isfinite(current)
        history[:, 5] = ~np.isfinite(current)
        extended = np.concatenate((self.rsi_bars, history))
        rbar = candles(extended, self.width)[-len(ends) :]
        self.rsi_bars = extended[-(self.width - 1) :].copy()
        osc_atr = np.empty(len(ends))
        s = self.rsi_scale
        kernels.wilder_atr(
            rbar[:, 1],
            rbar[:, 2],
            current,
            rbar[:, 5] == VALID,
            phase,
            PERIOD,
            s.prev,
            s.atr,
            s.count,
            osc_atr,
            True,
        )
        seeds = {k: v.copy() for k, v in self.rsi_pivots.latest.items()}
        osc = self.rsi_pivots.advance(current, np.isfinite(current), osc_atr, ordinals, ends)
        rsi_sides = {k: asof(np.concatenate((seeds[k], osc[k])), ends) for k in ("high", "low")}
        rhigh, rlow = rsi_sides["high"], rsi_sides["low"]
        rh, rl = classification(rhigh), classification(rlow)
        price_high_delta, self.prev_pivot_level[0] = _asof_deltas(
            opening["high"], events["high"], self.prev_pivot_level[0], ends, PX
        )
        price_low_delta, self.prev_pivot_level[1] = _asof_deltas(
            opening["low"], events["low"], self.prev_pivot_level[1], ends, PX
        )
        rsi_high_delta, self.prev_pivot_level[2] = _asof_deltas(
            seeds["high"], osc["high"], self.prev_pivot_level[2], ends
        )
        rsi_low_delta, self.prev_pivot_level[3] = _asof_deltas(
            seeds["low"], osc["low"], self.prev_pivot_level[3], ends
        )
        self.last_pivots = {
            "price_high": _confirmed_records(events["high"]),
            "price_low": _confirmed_records(events["low"]),
            "rsi_high": _confirmed_records(osc["high"]),
            "rsi_low": _confirmed_records(osc["low"]),
        }
        osc_change = np.empty(len(ends))
        kernels.phase_change(rsi, np.isfinite(rsi), phase, self.previous_rsi, osc_change)
        start = len(self.session_volume)
        volume = np.where(np.isin(bars[:, 5], (VALID, EMPTY)), bars[:, 4], np.nan)
        rel = np.full(len(ends), np.nan)
        denominator = self.prior_volume[start : start + len(ends)]
        rel[: len(denominator)] = volume[: len(denominator)] / np.where(
            denominator > 0, denominator, np.nan
        )
        self.session_volume = np.r_[self.session_volume, volume]
        hscale, lscale = high["threshold"], low["threshold"]
        ratio = np.where(
            high["confirmed_ns"] > low["confirmed_ns"], hscale / lscale, lscale / hscale
        )
        support = np.where(
            direction == 1, low["level"], np.where(direction == -1, high["level"], np.nan)
        )
        distance = direction * (close - support * PX) / scale
        breach = np.where(printed & np.isfinite(distance), (distance < 0).astype(float), np.nan)
        held = invalidation(
            ends,
            valid,
            printed,
            direction,
            breach,
            high["confirmed_ns"],
            low["confirmed_ns"],
            self.latch,
        )
        return dict(
            rsi=rsi,
            ret_atr=change / scale,
            range_atr=(hi - lo) / scale,
            rsi_trend=trend(rh, rl),
            rsi_change=osc_change,
            price_high_class=ph,
            price_low_class=pl,
            rsi_high_class=rh,
            rsi_low_class=rl,
            high_agreement=ph * rh,
            low_agreement=pl * rl,
            bull_div_low=np.where(np.isfinite(pl + rl), (pl == -1) & (rl == 1), np.nan),
            hidden_bull_div_low=np.where(np.isfinite(pl + rl), (pl == 1) & (rl == -1), np.nan),
            bear_div_high=np.where(np.isfinite(ph + rh), (ph == 1) & (rh == -1), np.nan),
            hidden_bear_div_high=np.where(np.isfinite(ph + rh), (ph == -1) & (rh == 1), np.nan),
            seconds_since_price_high=_recency_seconds(high, ends),
            seconds_since_price_low=_recency_seconds(low, ends),
            seconds_since_rsi_high=_recency_seconds(rhigh, ends),
            seconds_since_rsi_low=_recency_seconds(rlow, ends),
            rsi_high_level=rhigh["level"],
            rsi_low_level=rlow["level"],
            rsi_high_delta=rsi_high_delta,
            rsi_low_delta=rsi_low_delta,
            price_high_delta_atr=price_high_delta / scale,
            price_low_delta_atr=price_low_delta / scale,
            consolidating=np.where(np.isfinite(ph + pl), (ph < 0) & (pl > 0), np.nan),
            pivot_scale_ratio=ratio,
            relative_volume=rel,
            volume_confirmed_direction=np.where(np.isfinite(rel), direction * (rel > 1), np.nan),
            close_above_high=np.where(
                valid & printed & np.isfinite(high["level"]), close > high["level"] * PX, np.nan
            ),
            close_below_low=np.where(
                valid & printed & np.isfinite(low["level"]), close < low["level"] * PX, np.nan
            ),
            price_trend=direction,
            opposing_breach=breach,
            trend_invalidated=held,
            support_distance=distance,
        ), change


class Delivery:
    """One contract's resumable state; a missing contract partition starts a fresh instance."""

    STATE = (
        "next_ordinal",
        "tail",
        "close_tail",
        "mean",
        "weight",
        "volumes",
        "daily_bars",
        "daily_scale",
        "session_bar",
        "session_open_known",
        "minute",
        "quarter",
        "hour",
    )

    def __init__(self, tick):
        self.tick = tick
        self.next_ordinal = -1
        self.tail = np.empty((0, 6), np.int64)
        self.close_tail = np.empty(0)
        self.mean, self.weight = np.zeros((2, 60))
        self.volumes = np.empty(0, np.int64)
        self.daily_bars = np.empty((0, 4))
        self.daily_scale = np.zeros(2)
        self.session_bar = np.full(4, np.nan)
        self.session_open_known = True
        self.minute, self.quarter, self.hour = (Frame(m * 60, tick) for m in FRAMES)
        self.last_pivots = {}

    def advance(self, rows, ends, first):
        n = len(rows)
        if n == 0 or len(ends) != n or self.next_ordinal not in (-1, first):
            raise ValueError("Expected consecutive scheduled seconds for one delivery")
        ordinals = np.arange(first, first + n, dtype=np.int64)
        self.next_ordinal = first + n
        joined = np.concatenate((self.tail, rows))
        out = {}
        windows = {}
        last_pivots = {}
        for minutes, state in zip(FRAMES, (self.minute, self.quarter, self.hour), strict=True):
            bars = candles(joined[-(n + state.width - 1) :], state.width)[-n:]
            windows[minutes] = bars
            values, change = state.advance(bars, ordinals, ends, rows, self.tick)
            out.update({f"{k}_{minutes}": v for k, v in values.items()})
            last_pivots.update({f"{k}_{minutes}": v for k, v in state.last_pivots.items()})
            if minutes == 1:
                sigma = np.maximum(
                    self.tick * 0.1, volatility(change, ordinals % 60, self.mean, self.weight)
                )
                out["vol_ticks"] = sigma / self.tick
        self.last_pivots = last_pivots
        closes = np.where(windows[1][:, 5] == VALID, windows[1][:, 3], np.nan)
        history = np.r_[self.close_tail, closes]
        for minutes in MOMENTUM:
            width = minutes * 60
            back = np.full(n, np.nan)
            start = max(0, width - len(self.close_tail))
            if start < n:
                offset = len(self.close_tail) + start - width
                back[start:] = history[offset : offset + n - start]
            covered = (
                candles(joined[-(n + width - 1) :], width)[-n:, 5] == VALID
                if minutes == 5
                else windows[minutes][:, 5] == VALID
            )
            out[f"mom_{minutes}"] = np.where(
                covered, (closes - back) / (sigma * np.sqrt(minutes)), np.nan
            )
        direction = np.sign(joined[:, 3] - joined[:, 0])
        for minutes in MOMENTUM:
            width = minutes * 60
            # Zero-range candles have no assigned direction. These are volume proxies.
            signed = np.r_[0, np.cumsum(direction * joined[:, 4])]
            total = np.r_[0, np.cumsum(np.abs(direction) * joined[:, 4])]
            missing = np.r_[0, np.cumsum(joined[:, 5] != 0)]
            at = np.arange(len(joined) - n + 1, len(joined) + 1)
            prev = np.maximum(0, at - width)
            denom = total[at] - total[prev]
            complete = (at >= width) & (missing[at] == missing[prev])
            out[f"flow_{minutes}"] = (signed[at] - signed[prev]) / np.where(
                complete & (denom > 0), denom, np.nan
            )
            if minutes == 5:
                count = np.r_[0, np.cumsum(joined[:, 4] > 0)]
                out["activity_5"] = np.where(complete, (count[at] - count[prev]) / width, np.nan)
        printed = np.flatnonzero((rows[:, 4] > 0) & (rows[:, 5] == 0))
        opened = np.full(n, self.session_bar[0])
        if np.isnan(self.session_bar[0]):
            through = printed[0] if len(printed) else n
            self.session_open_known &= not rows[:through, 5].any()
        if len(printed):
            first_print, last_print = printed[0], printed[-1]
            if self.session_open_known and np.isnan(self.session_bar[0]):
                self.session_bar[0] = rows[first_print, 0]
                opened[first_print:] = self.session_bar[0]
            self.session_bar[1] = np.fmax(self.session_bar[1], rows[printed, 1].max())
            self.session_bar[2] = np.fmin(self.session_bar[2], rows[printed, 2].min())
            self.session_bar[3] = rows[last_print, 3]
        weight = self.daily_scale[1]
        daily_sigma = (
            max(self.tick * 0.1, np.sqrt(self.daily_scale[0] / weight)) if weight else np.nan
        )
        for days in (1, 5, 20):
            previous = self.daily_bars[-days, 3] if len(self.daily_bars) >= days else np.nan
            out[f"mom_d{days}"] = (closes - previous) / (daily_sigma * np.sqrt(days))
        for k, column in (("prev_high", 1), ("prev_low", 2)):
            level = self.daily_bars[-1, column] if len(self.daily_bars) else np.nan
            out[k] = (closes - level) / daily_sigma
        out["from_open"] = (closes - opened) / daily_sigma
        self.close_tail = history[-3600:].copy()
        self.tail = joined[-3599:].copy()
        avg = self.volumes.mean() if len(self.volumes) == 20 else 0
        out["volume_prior_20"] = np.full(n, self.volumes[-1] / avg if avg else np.nan)
        return out, {k: windows[k] for k in (1, 60)}

    def close_session(self, volume, covered):
        for frame in (self.minute, self.quarter, self.hour):
            frame.prior_volume = frame.session_volume
            frame.session_volume = np.empty(0)
        if covered and np.isfinite(self.session_bar[3]):
            if len(self.daily_bars):
                delta = self.session_bar[3] - self.daily_bars[-1, 3]
                decay = 0.5 ** (1 / 20)
                self.daily_scale = decay * self.daily_scale + (1 - decay) * np.array(
                    [delta * delta, 1]
                )
            self.daily_bars = np.vstack((self.daily_bars, self.session_bar))[-20:]
        else:
            self.daily_bars = np.empty((0, 4))
            self.daily_scale[:] = 0
        self.session_bar[:] = np.nan
        self.session_open_known = True
        self.volumes = (
            np.r_[self.volumes, np.int64(volume)][-20:] if covered else np.empty(0, np.int64)
        )
