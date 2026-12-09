"""Frozen rule studies and chronological one-position replay on canonical decisions."""

import json
import tempfile
from pathlib import Path

import numpy as np
from strategy_core import conditions
from strategy_core.market import SECOND

from .feature_archive import fingerprint
from .second_data import Dataset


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


def run(root, spec_path, output, *, replay):
    spec = json.loads(spec_path.read_text())
    product = spec["product"]
    data = Dataset(root, product, spec["pins"])
    clauses = conditions.parse(spec["condition"])
    required = sorted(set(spec["inputs"]) | set(conditions.names(clauses)))
    if set(required) - data.spec["features"].keys():
        raise ValueError("Strategy names an unknown input")
    horizon = spec["horizon_seconds"]
    stride = spec.get("sample_seconds", 1)
    side = spec.get("side", 1)
    cost = spec.get("round_trip_ticks", 0)
    if (
        not all(type(v) is int and v > 0 for v in (stride, horizon))
        or side not in (-1, 1)
        or not np.isfinite(cost)
        or cost < 0
    ):
        raise ValueError("Invalid cadence, horizon, side or cost")
    start, end = spec["start"], spec["end"]
    if start not in data.spec["days"] or end not in data.spec["days"] or end < start:
        raise ValueError("Dates outside the pinned dataset")
    totals = dict(scheduled=0, base_eligible=0, ready=0, matched=0, examples=0)
    missing = {k: 0 for k in required}
    modes = {
        "spec": spec,
        "required": required,
        "mode": "replay" if replay else "study",
        "format": "second-rule.v1",
        "pricing": "next second open (one-second order validity)"
        if replay
        else "close-to-close ticks",
    }
    from .session_pilot import digest

    modes["reader_code"] = digest(Path(__file__).with_name("second_data.py"))
    modes["study_code"] = digest(Path(__file__))
    target = output / fingerprint(modes)
    output.mkdir(parents=True, exist_ok=True)
    position = None
    ledger = []
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        stage = Path(tmp) / "run"
        stage.mkdir()
        for day, meta in data.spec["days"].items():
            if not start <= day <= end:
                continue
            rows = data.day(day, required)
            ready = rows.ready(required)
            match, _ = conditions.evaluate(clauses, rows.values.__getitem__)
            ordinal = meta["first"] + np.arange(len(ready))
            signal = ready & match & (ordinal % stride == 0)
            totals["scheduled"] += len(ready)
            totals["base_eligible"] += int(rows.eligible.sum())
            totals["ready"] += int(ready.sum())
            totals["matched"] += int(signal.sum())
            for k in required:
                missing[k] += int((rows.eligible & ~np.isfinite(rows.values[k])).sum())
            if not replay:
                labels = forward_ticks(rows, horizon, meta["tick"])
                keep = signal & np.isfinite(labels)
                totals["examples"] += int(keep.sum())
                np.savez_compressed(
                    stage / (day + ".npz"),
                    end_ns=rows.ends[keep],
                    **{k: rows.values[k][keep] for k in required},
                )
                np.save(stage / (day + ".labels.npy"), labels[keep] * side)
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
                        pnl = side * (int(rows.raw[i, 0]) - position["price"]) / meta["tick"] - cost
                        ledger.append(
                            dict(**position, exit_ns=int(rows.ends[i] - SECOND), net_ticks=pnl)
                        )
                        position = None
                    continue
                if (
                    i
                    and signal[i - 1]
                    and i + horizon < len(ready)
                    and ready[i - 1]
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
