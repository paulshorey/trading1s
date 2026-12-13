"""Frozen rule studies and chronological one-position replay on canonical decisions."""

import json
import math
import tempfile
from datetime import date
from pathlib import Path

import numpy as np
from strategy_core import conditions, second_model
from strategy_core.market import SECOND

from .feature_archive import fingerprint
from .periods import research_dates
from .second_data import Dataset
from .session_pilot import digest

EXIT_REASONS = ("stop", "target", "time", "session_end", "roll_recovery", "after_unknown")


def forward_ticks(rows, horizon, tick):
    """Same-clearing-session label. Every second of the outcome must have known coverage."""
    n = len(rows.ends)
    out = np.full(n, np.nan)
    if horizon >= n:
        return out
    gaps = np.r_[0, np.cumsum(~rows.eligible)]
    ok = (
        (gaps[horizon + 1 :] == gaps[: n - horizon])
        & (rows.raw[:-horizon, 4] > 0)
        & (rows.raw[horizon:, 4] > 0)
    )
    out[:-horizon] = np.where(ok, (rows.raw[horizon:, 3] - rows.raw[:-horizon, 3]) / tick, np.nan)
    return out


def _optional_positive(spec, key):
    value = spec.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} must be a positive finite number")
    out = float(value)
    if not math.isfinite(out) or out <= 0.0:
        raise ValueError(f"{key} must be a positive finite number")
    return out


def _close_bracket_trade(position, *, side, cost, exit_ns, exit_price, exit_reason, ambiguous):
    gross = side * (float(exit_price) - position["price"]) / position["tick"]
    net = gross - cost
    trade = {k: v for k, v in position.items() if k not in ("breakeven_trigger",)}
    exact_exit = int(exit_price) if isinstance(exit_price, (int, np.integer)) else float(exit_price)
    trade.update(
        exit_ns=int(exit_ns),
        exit_price=exact_exit,
        exit_reason=exit_reason,
        ambiguous=bool(ambiguous),
        crossed_unknown=bool(position.get("crossed_unknown", False)),
        gross_ticks=float(gross),
        net_ticks=float(net),
    )
    return trade


def _check_intrabar_bracket(position, bar, end_ns, *, side, cost):
    """Evaluate bar open then intrabar stop/target touches (shared rule) and causal break-even."""
    bar_open = int(bar[0])
    bar_high = int(bar[1])
    bar_low = int(bar[2])
    active_stop = position["active_stop_price"]
    target_px = position["target_price"]

    reason_code, fill_px, ambiguous, phase = second_model.evaluate_bracket_bar(
        side, bar_open, bar_high, bar_low, active_stop, target_px
    )
    if reason_code != second_model.EXIT_NONE:
        reason = "stop" if reason_code == second_model.EXIT_STOP else "target"
        exact_fill = round(fill_px) if isinstance(position["tick"], int) else float(fill_px)
        exit_ns = int(end_ns - SECOND) if phase == "open" else int(end_ns)
        return _close_bracket_trade(
            position,
            side=side,
            cost=cost,
            exit_ns=exit_ns,
            exit_price=exact_fill,
            exit_reason=reason,
            ambiguous=ambiguous,
        )

    be_trigger = position.get("breakeven_trigger")
    if be_trigger is not None and not position.get("breakeven_armed", False):
        reached_be = bar_high >= be_trigger if side > 0 else bar_low <= be_trigger
        if reached_be:
            position["breakeven_armed"] = True
            position["active_stop_price"] = position["price"]
    return None


class Strategy:
    def __init__(self, root, spec_path):
        spec = self.spec = json.loads(spec_path.read_text())
        start, end = spec["start"], spec["end"]
        research_dates("development", date.fromisoformat(start), date.fromisoformat(end))
        self.data = Dataset(root, spec["product"], spec["pins"])
        days = self.data.spec["days"]
        if start not in days or end not in days:
            raise ValueError("Dates outside the pinned dataset")
        self.days = {day: days[day] for day in sorted(days) if start <= day <= end}
        self.clauses = conditions.parse(spec["condition"])
        self.inputs = spec["inputs"]
        if not isinstance(self.inputs, list) or len(self.inputs) != len(set(self.inputs)):
            raise ValueError("Inputs must be an ordered list with distinct names")
        self.stop_vol = _optional_positive(spec, "stop_vol")
        self.target_vol = _optional_positive(spec, "target_vol")
        self.breakeven_vol = _optional_positive(spec, "breakeven_vol")
        if self.breakeven_vol is not None and self.stop_vol is None:
            raise ValueError("breakeven_vol requires stop_vol")
        self.has_brackets = self.stop_vol is not None or self.target_vol is not None
        req = set(self.inputs) | set(conditions.names(self.clauses))
        if self.has_brackets:
            req.add("vol_ticks")
        self.required = sorted(req)
        if set(self.required) - self.data.spec["features"].keys():
            raise ValueError("Strategy names an unknown input")
        self.horizon = spec["horizon_seconds"]
        self.stride = spec.get("sample_seconds", 1)
        self.side = spec.get("side", 1)
        self.cost = spec.get("round_trip_ticks", 0)
        if (
            not all(type(v) is int and v > 0 for v in (self.stride, self.horizon))
            or self.side not in (-1, 1)
            or not np.isfinite(self.cost)
            or self.cost < 0
        ):
            raise ValueError("Invalid cadence, horizon, side or cost")

    def decisions(self, day):
        rows = self.data.day(day, self.required)
        match, defined = conditions.evaluate(
            self.clauses, rows.values.__getitem__, eligible=rows.eligible
        )
        ready = rows.ready(self.required) & defined
        ordinal = self.days[day]["first"] + np.arange(len(ready))
        signal = ready & match & (ordinal % self.stride == 0)
        return rows, ready, ordinal, signal

    def examples(self, day, rows, signal):
        labels = forward_ticks(rows, self.horizon, self.days[day]["tick"])
        keep = signal & np.isfinite(labels)
        return keep, labels[keep] * self.side


def run(root, spec_path, output, *, replay):
    strategy = Strategy(root, spec_path)
    required = strategy.required
    horizon, side, cost = strategy.horizon, strategy.side, strategy.cost
    use_brackets = bool(replay and strategy.has_brackets)
    totals = dict(scheduled=0, base_eligible=0, ready=0, matched=0, examples=0)
    missing = {k: 0 for k in required}
    if not replay:
        pricing = "close-to-close ticks"
    elif use_brackets:
        pricing = "next second open with volatility-scaled brackets"
    else:
        pricing = "next second open (one-second order validity)"
    modes = {
        "spec": strategy.spec,
        "required": required,
        "mode": "replay" if replay else "study",
        "format": "second-rule.v1",
        "pricing": pricing,
    }
    modes["reader_code"] = digest(Path(__file__).with_name("second_data.py"))
    modes["study_code"] = digest(Path(__file__))
    modes["condition_code"] = digest(Path(conditions.__file__))
    if use_brackets:
        modes["model_code"] = digest(Path(second_model.__file__))
    target = output / fingerprint(modes)
    output.mkdir(parents=True, exist_ok=True)
    position = None
    ledger = []
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        stage = Path(tmp) / "run"
        stage.mkdir()
        for day, meta in strategy.days.items():
            rows, ready, ordinal, signal = strategy.decisions(day)
            totals["scheduled"] += len(ready)
            totals["base_eligible"] += int(rows.eligible.sum())
            totals["ready"] += int(ready.sum())
            totals["matched"] += int(signal.sum())
            for k in required:
                missing[k] += int((rows.eligible & ~np.isfinite(rows.values[k])).sum())
            if not replay:
                keep, labels = strategy.examples(day, rows, signal)
                totals["examples"] += int(keep.sum())
                np.savez_compressed(
                    stage / (day + ".npz"),
                    end_ns=rows.ends[keep],
                    **{k: rows.values[k][keep] for k in required},
                )
                np.save(stage / (day + ".labels.npy"), labels)
                continue
            # Intraday holding policy. Never transfer an open position to a new contract.
            # Entry and exit are assumed at a later observed bar open (plus intrabar bracket
            # stop/target exits when bracket parameters are configured).
            printed = (rows.raw[:, 4] > 0) & (rows.raw[:, 5] == 0)
            if use_brackets:
                unknown = rows.raw[:, 5] != 0
                unknown_start = (
                    unknown & np.r_[True, ~unknown[:-1]]
                    if len(unknown)
                    else np.zeros(0, dtype=bool)
                )
                at = np.flatnonzero(printed | unknown_start)
            else:
                at = np.flatnonzero(printed)
            if position and position["delivery"] != meta["delivery"]:
                # `first_other_opens` proves a recovery print for the held delivery, not
                # uninterrupted coverage before it; conservatively mark bracket roll-overs
                # as coverage-interrupted so unverified P&L never enters verified totals.
                if use_brackets:
                    position["crossed_unknown"] = True
                recovered = meta["first_other_opens"].get(position["delivery"])
                if recovered:
                    i, price = recovered
                    if use_brackets:
                        ledger.append(
                            _close_bracket_trade(
                                position,
                                side=side,
                                cost=cost,
                                exit_ns=int(rows.ends[i] - SECOND),
                                exit_price=int(price),
                                exit_reason="roll_recovery",
                                ambiguous=False,
                            )
                        )
                    else:
                        net = side * (price - position["price"]) / position["tick"] - cost
                        ledger.append(
                            dict(**position, exit_ns=int(rows.ends[i] - SECOND), net_ticks=net)
                        )
                    position = None
                    at = at[at > i]
            for i in at:
                if use_brackets and rows.raw[i, 5] != 0:
                    if position and position["delivery"] == meta["delivery"]:
                        position["crossed_unknown"] = True
                    continue
                if position:
                    if position["delivery"] != meta["delivery"]:
                        continue
                    session_changed = day != position["day"] or meta["status"] != "active"
                    time_expired = ordinal[i] >= position["due"]
                    interrupted = (
                        bool(position.get("crossed_unknown", False)) if use_brackets else False
                    )
                    if session_changed or time_expired or interrupted:
                        if use_brackets:
                            reason = (
                                "session_end"
                                if session_changed
                                else ("time" if time_expired else "after_unknown")
                            )
                            ledger.append(
                                _close_bracket_trade(
                                    position,
                                    side=side,
                                    cost=cost,
                                    exit_ns=int(rows.ends[i] - SECOND),
                                    exit_price=int(rows.raw[i, 0]),
                                    exit_reason=reason,
                                    ambiguous=False,
                                )
                            )
                        else:
                            change = int(rows.raw[i, 0]) - position["price"]
                            pnl = side * change / position["tick"] - cost
                            ledger.append(
                                dict(**position, exit_ns=int(rows.ends[i] - SECOND), net_ticks=pnl)
                            )
                        position = None
                        continue
                    if use_brackets:
                        closed = _check_intrabar_bracket(
                            position, rows.raw[i], rows.ends[i], side=side, cost=cost
                        )
                        if closed is not None:
                            ledger.append(closed)
                            position = None
                    continue
                if (
                    i
                    and signal[i - 1]
                    and i + horizon < len(ready)
                    and rows.ends[i] - rows.ends[i - 1] == SECOND
                    and rows.eligible[i]
                ):
                    request = i - 1
                    if use_brackets:
                        vol = float(rows.values["vol_ticks"][request])
                        if not math.isfinite(vol) or vol <= 0.0:
                            continue
                        entry_px = int(rows.raw[i, 0])
                        tick = meta["tick"]
                        stop_dist, target_dist = second_model.bracket_distances_ticks(
                            vol, horizon, strategy.stop_vol, strategy.target_vol
                        )
                        stop_px = (
                            entry_px - side * stop_dist * tick if stop_dist is not None else None
                        )
                        target_px = (
                            entry_px + side * target_dist * tick
                            if target_dist is not None
                            else None
                        )
                        position = dict(
                            symbol=meta["symbol"],
                            delivery=meta["delivery"],
                            tick=tick,
                            day=day,
                            decision_ns=int(rows.ends[request]),
                            entry_ns=int(rows.ends[i] - SECOND),
                            price=entry_px,
                            due=int(ordinal[i] + horizon),
                            stop_price=stop_px,
                            target_price=target_px,
                            active_stop_price=stop_px,
                            crossed_unknown=False,
                        )
                        if strategy.breakeven_vol is not None:
                            be_dist = second_model.breakeven_distance_ticks(
                                vol, horizon, strategy.breakeven_vol
                            )
                            position["breakeven_trigger"] = entry_px + side * be_dist * tick
                            position["breakeven_armed"] = False
                        closed = _check_intrabar_bracket(
                            position, rows.raw[i], rows.ends[i], side=side, cost=cost
                        )
                        if closed is not None:
                            ledger.append(closed)
                            position = None
                    else:
                        position = dict(
                            symbol=meta["symbol"],
                            delivery=meta["delivery"],
                            tick=meta["tick"],
                            day=day,
                            decision_ns=int(rows.ends[request]),
                            entry_ns=int(rows.ends[i] - SECOND),
                            price=int(rows.raw[i, 0]),
                            due=int(ordinal[i] + horizon),
                        )
        report = dict(**modes, counts=totals, missing_by_input=missing)
        if replay:
            outstanding = (
                {k: v for k, v in position.items() if k != "breakeven_trigger"}
                if position is not None and use_brackets
                else position
            )
            if use_brackets:
                verified = [t for t in ledger if not t["crossed_unknown"]]
                interrupted = [t for t in ledger if t["crossed_unknown"]]
                report.update(
                    trades=len(verified),
                    verified_trades=len(verified),
                    total_trades=len(ledger),
                    gross_ticks=float(sum(t["gross_ticks"] for t in verified)),
                    net_ticks=float(sum(t["net_ticks"] for t in verified)),
                    win_rate=(
                        float(sum(1 for t in verified if t["net_ticks"] > 0) / len(verified))
                        if verified
                        else None
                    ),
                    exit_reasons={
                        reason: sum(1 for t in ledger if t["exit_reason"] == reason)
                        for reason in EXIT_REASONS
                    },
                    verified_exit_reasons={
                        reason: sum(1 for t in verified if t["exit_reason"] == reason)
                        for reason in EXIT_REASONS
                    },
                    ambiguous_count=sum(1 for t in verified if t["ambiguous"]),
                    coverage_interrupted_trades=len(interrupted),
                    coverage_interrupted_gross_ticks=float(
                        sum(t["gross_ticks"] for t in interrupted)
                    ),
                    coverage_interrupted_net_ticks=float(sum(t["net_ticks"] for t in interrupted)),
                    outstanding=outstanding,
                    cost_ticks=cost,
                )
            else:
                report.update(
                    trades=len(ledger),
                    net_ticks=sum(t["net_ticks"] for t in ledger),
                    outstanding=outstanding,
                    cost_ticks=cost,
                )
            (stage / "trades.jsonl").write_text("".join(json.dumps(t) + "\n" for t in ledger))
        (stage / "run.json").write_text(json.dumps(report, sort_keys=True, indent=2) + "\n")
        try:
            stage.rename(target)
        except OSError:
            if not target.is_dir() or {p.name: digest(p) for p in stage.iterdir()} != {
                p.name: digest(p) for p in target.iterdir()
            }:
                raise ValueError("Conflicting frozen run") from None
    return target / "run.json"
