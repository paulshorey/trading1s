"""One-contract OHLCV policy and execution replay. Price arguments use integer ticks."""

from collections import Counter
from dataclasses import asdict, dataclass

import numpy as np

from .market import MINUTE, SECOND

VARIANTS = ("price", "price_rsi", "price_volume", "price_rsi_volume")
INPUTS = (
    "1h@1m.ret_atr",
    "10m@10s.price_high_class",
    "10m@10s.price_low_class",
    "1m@1s.ret_atr",
    "10m@10s.rsi_high_class",
    "10m@10s.rsi_low_class",
    "1m@1s.relative_volume",
)


def signals(ends, eligible, features):
    """All policies see the same finite minute-close sample. Zero means no entry."""
    indices = np.flatnonzero(eligible & (ends % MINUTE == 0))
    values = np.column_stack([features[key][indices] for key in INPUTS])
    ready = np.isfinite(values).all(axis=1)
    indices = indices[ready]
    slow, high, low, fast, rsi_high, rsi_low, volume = values[ready].T
    aligned = (high == low) & (high == np.sign(slow)) & (high == np.sign(fast))
    direction = np.where(aligned, high, 0).astype(np.int8)
    rsi = (rsi_high == direction) & (rsi_low == direction)
    rising_volume = volume > 1
    result = {}
    for variant, signal in zip(
        VARIANTS,
        (direction, direction * rsi, direction * rising_volume, direction * rsi * rising_volume),
        strict=True,
    ):
        out = np.zeros(len(ends), dtype=np.int8)
        out[indices] = signal
        result[variant] = out
    return result, len(indices)


@dataclass(frozen=True)
class Assumptions:
    tick_value_cents: int = 1000
    slippage_ticks: int = 1
    fee_cents: int = 250
    latency_seconds: int = 1
    order_life_seconds: int = 10
    hold_seconds: int = 300
    stop_ticks: int = 10
    target_ticks: int = 20

    def __post_init__(self):
        if (
            min(self.fee_cents, self.slippage_ticks) < 0
            or min(
                self.tick_value_cents,
                self.hold_seconds,
                self.stop_ticks,
                self.target_ticks,
                self.latency_seconds,
            )
            <= 0
            or self.order_life_seconds <= self.latency_seconds
        ):
            raise ValueError("Invalid cost, bracket, holding period or order lifetime")


@dataclass(frozen=True)
class Order:
    day: str
    symbol: str
    delivery: str
    signal_ns: int
    side: int


@dataclass
class Position:
    order: Order
    bar_start_ns: int
    reference_ticks: int
    entry_ticks: int
    instrument_id: int
    crossed_unknown: bool = False
    front_exit: bool = False


def bracket(side, entry, op, high, low, spec):
    """Return a modeled trigger reference, reason, phase and possible alternate reference."""
    stop = entry - side * spec.stop_ticks
    target = entry + side * spec.target_ticks
    if side * (op - stop) <= 0:
        return op, "stop", "open", None
    if side * (op - target) >= 0:
        return op, "target", "open", None
    adverse, favorable = (low, high) if side == 1 else (high, low)
    stop_hit = side * (adverse - stop) <= 0
    target_hit = side * (favorable - target) >= 0
    if stop_hit:
        return stop, "stop", "intrabar", target if target_hit else None
    if target_hit:
        return target, "target", "intrabar", None
    return None


class Portfolio:
    def __init__(self, spec):
        self.spec = spec
        self.pending = None
        self.position = None
        self.counts = Counter()
        self.trades = []

    def cancel(self, reason):
        if self.pending is not None:
            self.counts[reason] += 1
            self.pending = None

    def fill_exit(self, day, start, iid, ref, reason, phase, alternate):
        p = self.position
        spec = self.spec
        side = p.order.side
        exit_ticks = ref - side * spec.slippage_ticks
        gross = side * (ref - p.reference_ticks) * spec.tick_value_cents
        fees = 2 * spec.fee_cents
        slip = 2 * spec.slippage_ticks * spec.tick_value_cents
        net = gross - slip - fees
        self.trades.append(
            dict(
                **asdict(p.order),
                entry_bar_start_ns=p.bar_start_ns,
                entry_instrument_id=p.instrument_id,
                exit_instrument_id=iid,
                exit_day=day,
                exit_bar_start_ns=start,
                exit_phase=phase,
                exit_reason=reason,
                entry_reference_ticks=p.reference_ticks,
                entry_ticks=p.entry_ticks,
                exit_reference_ticks=ref,
                exit_ticks=exit_ticks,
                gross_cents=gross,
                fees_cents=fees,
                slippage_cents=slip,
                net_cents=net,
                crossed_unknown=p.crossed_unknown,
                ambiguous=alternate is not None,
                alternate_net_cents=net
                if alternate is None
                else net + side * (alternate - ref) * spec.tick_value_cents,
            )
        )
        self.position = None

    def market(self, day, start, row, iid):
        # Process the observed bar before the strategy can see its completed close.
        spec = self.spec
        order = self.pending
        if order and start >= order.signal_ns + spec.order_life_seconds * SECOND:
            self.cancel("expired")
        if row[5]:
            self.cancel("cancelled_unknown")
            if self.position:
                self.position.crossed_unknown = True
            return
        if not row[4]:
            return
        op = int(row[0])
        if self.pending and start >= self.pending.signal_ns + spec.latency_seconds * SECOND:
            self.position = Position(
                self.pending, start, op, op + self.pending.side * spec.slippage_ticks, iid
            )
            self.pending = None
            self.counts["entries"] += 1
        p = self.position
        if p is None:
            return
        if p.crossed_unknown:
            reason = "after_unknown"
        elif p.front_exit:
            reason = "front_change"
        elif start >= p.bar_start_ns + spec.hold_seconds * SECOND:
            reason = "time"
        else:
            hit = bracket(p.order.side, p.entry_ticks, op, int(row[1]), int(row[2]), spec)
            if hit:
                self.fill_exit(day, start, iid, *hit)
            return
        self.fill_exit(day, start, iid, op, reason, "open", None)

    def replay(self, day, selected, ends, tapes, signal, *, every_second=False):
        """Continue over any chunk; the caller closes the entry book at the trade-date boundary."""
        if self.position:
            order = self.position.order
            self.position.front_exit |= (order.symbol, order.delivery) != selected
        if every_second:
            events = range(len(ends))
        else:
            active = signal != 0
            for rows, _ in tapes.values():
                active |= rows[:, 4] != 0
                active |= np.r_[True, rows[1:, 5] != rows[:-1, 5]]
            events = np.flatnonzero(active)
        for i in events:
            end = int(ends[i])
            key = selected
            if self.position:
                key = (self.position.order.symbol, self.position.order.delivery)
            if key is not None and (self.position or self.pending):
                rows, ids = tapes[key]
                self.market(day, end - SECOND, rows[i], int(ids[i]))
            if signal[i] and self.position is None and self.pending is None:
                self.pending = Order(day, *selected, end, int(signal[i]))
                self.counts["orders"] += 1

    def finish_day(self, end):
        if self.pending and end >= self.pending.signal_ns + self.spec.order_life_seconds * SECOND:
            self.cancel("expired")
        self.cancel("cancelled_session")


def performance(trades):
    gross = sum(t["gross_cents"] for t in trades)
    fees = sum(t["fees_cents"] for t in trades)
    slip = sum(t["slippage_cents"] for t in trades)
    equity = peak = drawdown = 0
    for trade in trades:
        equity += trade["net_cents"]
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    return dict(
        trades=len(trades),
        longs=sum(t["side"] == 1 for t in trades),
        net_wins=sum(t["net_cents"] > 0 for t in trades),
        gross_cents=gross,
        fees_cents=fees,
        slippage_cents=slip,
        net_cents=equity,
        closed_trade_max_drawdown_cents=drawdown,
        ambiguous_trades=sum(t["ambiguous"] for t in trades),
        target_first_net_cents=sum(t["alternate_net_cents"] for t in trades),
        coverage_interrupted_trades=sum(t["crossed_unknown"] for t in trades),
    )
