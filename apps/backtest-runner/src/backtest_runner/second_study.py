"""Frozen rule studies and chronological one-position replay on canonical decisions."""

import json
import tempfile
from datetime import date
from pathlib import Path

import numpy as np
from strategy_core import conditions
from strategy_core.market import SECOND

from .feature_archive import fingerprint
from .periods import research_dates
from .second_data import Dataset
from .session_pilot import digest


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
        self.required = sorted(set(self.inputs) | set(conditions.names(self.clauses)))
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
        match, defined = conditions.evaluate(self.clauses, rows.values.__getitem__)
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
    totals = dict(scheduled=0, base_eligible=0, ready=0, matched=0, examples=0)
    missing = {k: 0 for k in required}
    modes = {
        "spec": strategy.spec,
        "required": required,
        "mode": "replay" if replay else "study",
        "format": "second-rule.v1",
        "pricing": "next second open (one-second order validity)"
        if replay
        else "close-to-close ticks",
    }
    modes["reader_code"] = digest(Path(__file__).with_name("second_data.py"))
    modes["study_code"] = digest(Path(__file__))
    modes["condition_code"] = digest(Path(conditions.__file__))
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
            # Entry and exit are assumed at a later observed bar open.
            printed = (rows.raw[:, 4] > 0) & (rows.raw[:, 5] == 0)
            at = np.flatnonzero(printed)
            if position and position["delivery"] != meta["delivery"]:
                recovered = meta["first_other_opens"].get(position["delivery"])
                if recovered:
                    i, price = recovered
                    net = side * (price - position["price"]) / position["tick"] - cost
                    ledger.append(
                        dict(**position, exit_ns=int(rows.ends[i] - SECOND), net_ticks=net)
                    )
                    position = None
                    at = at[at > i]
            for i in at:
                if position:
                    if position["delivery"] != meta["delivery"]:
                        continue
                    if (
                        day != position["day"]
                        or ordinal[i] >= position["due"]
                        or meta["status"] != "active"
                    ):
                        change = int(rows.raw[i, 0]) - position["price"]
                        pnl = side * change / position["tick"] - cost
                        ledger.append(
                            dict(**position, exit_ns=int(rows.ends[i] - SECOND), net_ticks=pnl)
                        )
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
            report.update(
                trades=len(ledger),
                net_ticks=sum(t["net_ticks"] for t in ledger),
                outstanding=position,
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
