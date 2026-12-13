"""Discovery and trade-ledger reader for published one-second replay runs."""

from __future__ import annotations

import json
import math
import re
from datetime import date
from pathlib import Path

from strategy_core.market import PX, SECOND

from . import periods
from .databento_common import ROOT

RUNS = ROOT / "data/research/second-runs"
RUN_FORMAT = "second-rule.v1"
_PRODUCT_RE = re.compile(r"^[A-Z0-9]{1,8}$")
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _finite_float(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _px_to_float(value) -> float | None:
    raw = _finite_float(value)
    return None if raw is None else raw / PX


def _validate_development_range(start_raw, end_raw) -> tuple[str, str]:
    if not isinstance(start_raw, str) or not isinstance(end_raw, str):
        raise ValueError("Replay run is missing start or end date")
    start_d = date.fromisoformat(start_raw)
    end_d = date.fromisoformat(end_raw)
    periods.research_dates("development", start_d, end_d)
    return start_d.isoformat(), end_d.isoformat()


def _validate_run_dir(run_dir: Path) -> tuple[dict, Path]:
    run_file = run_dir / "run.json"
    trades_file = run_dir / "trades.jsonl"
    if not run_file.is_file() or not trades_file.is_file():
        raise FileNotFoundError(f"Replay run not found: {run_dir.name}")
    report = json.loads(run_file.read_text())
    if not isinstance(report, dict):
        raise ValueError("Invalid replay run metadata")
    if report.get("format") != RUN_FORMAT or report.get("mode") != "replay":
        raise ValueError("Run is not a published second-replay run")
    spec = report.get("spec")
    if not isinstance(spec, dict):
        raise ValueError("Replay run is missing strategy spec")
    product = spec.get("product")
    if not isinstance(product, str) or not _PRODUCT_RE.fullmatch(product):
        raise ValueError("Replay run has invalid product")
    _validate_development_range(spec.get("start"), spec.get("end"))
    horizon = spec.get("horizon_seconds")
    if isinstance(horizon, bool) or not isinstance(horizon, int) or horizon <= 0:
        raise ValueError("Replay run has invalid horizon_seconds")
    side = spec.get("side", 1)
    if isinstance(side, bool) or side not in (-1, 1):
        raise ValueError("Replay run has invalid side")
    if not isinstance(spec.get("condition"), str):
        raise ValueError("Replay run is missing condition")
    return report, trades_file


def _run_summary(run_dir: Path, report: dict) -> dict:
    spec = report["spec"]
    trades = int(report.get("trades", 0))
    net_ticks = _finite_float(report.get("net_ticks"))
    cost_ticks = _finite_float(report.get("cost_ticks", spec.get("round_trip_ticks", 0.0)))
    gross_ticks = _finite_float(report.get("gross_ticks"))
    if gross_ticks is None and net_ticks is not None and cost_ticks is not None:
        gross_ticks = net_ticks + trades * cost_ticks
    exit_reasons = report.get("exit_reasons")
    pins = spec.get("pins")
    return dict(
        id=run_dir.name,
        product=spec["product"],
        condition=spec["condition"],
        start=spec["start"],
        end=spec["end"],
        horizon_seconds=int(spec["horizon_seconds"]),
        side=int(spec.get("side", 1)),
        trades=trades,
        total_trades=int(report.get("total_trades", trades)),
        net_ticks=net_ticks,
        gross_ticks=gross_ticks,
        win_rate=_finite_float(report.get("win_rate")),
        exit_reasons=dict(exit_reasons) if isinstance(exit_reasons, dict) else None,
        stop_vol=_finite_float(spec.get("stop_vol")),
        target_vol=_finite_float(spec.get("target_vol")),
        pins=dict(pins) if isinstance(pins, dict) else {},
    )


def list_runs(runs_root: Path | str, product: str) -> dict:
    """Discover published development-period replay runs for `product`, newest first."""
    if not isinstance(product, str) or not _PRODUCT_RE.fullmatch(product):
        raise ValueError("Invalid product")
    root = Path(runs_root)
    if not root.is_dir():
        return dict(product=product, runs=[])
    found: list[tuple[int, str, dict]] = []
    for entry in root.iterdir():
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        if not _RUN_ID_RE.fullmatch(entry.name):
            continue
        try:
            report, _ = _validate_run_dir(entry)
        except (FileNotFoundError, OSError, ValueError, json.JSONDecodeError):
            continue
        if report["spec"]["product"] != product:
            continue
        mtime_ns = (entry / "run.json").stat().st_mtime_ns
        found.append((mtime_ns, entry.name, _run_summary(entry, report)))
    found.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return dict(product=product, runs=[item[2] for item in found])


def _resolve_run_dir(runs_root: Path | str, run_id: str) -> Path:
    if not isinstance(run_id, str) or not _RUN_ID_RE.fullmatch(run_id) or run_id in (".", ".."):
        raise ValueError("Invalid replay run id")
    root = Path(runs_root).resolve()
    run_dir = (root / run_id).resolve()
    if run_dir.parent != root:
        raise ValueError("Invalid replay run id")
    if not run_dir.is_dir():
        raise FileNotFoundError(f"Replay run not found: {run_id}")
    return run_dir


def load_trades(
    runs_root: Path | str,
    run_id: str,
    *,
    start: int | None = None,
    end: int | None = None,
    limit: int = 500,
) -> dict:
    """Load closed trades (filtered to `(start, end]`) and full cumulative equity for one run."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("Invalid trade limit")
    if start is not None and end is not None and int(end) <= int(start):
        raise ValueError("Invalid trade range")
    run_dir = _resolve_run_dir(runs_root, run_id)
    report, trades_file = _validate_run_dir(run_dir)
    spec = report["spec"]
    default_side = int(spec.get("side", 1))
    cost_ticks = _finite_float(report.get("cost_ticks", spec.get("round_trip_ticks", 0.0))) or 0.0

    checked_days: set[str] = set()
    all_trades: list[dict] = []
    equity_t: list[int] = []
    equity_net_ticks: list[float] = []
    trade_entry_t: list[int] = []
    trade_exit_t: list[int] = []
    cum_net = 0.0

    with trades_file.open() as stream:
        for raw_line in stream:
            line = raw_line.strip()
            if not line:
                continue
            raw = json.loads(line)
            if not isinstance(raw, dict):
                raise ValueError("Malformed trade entry")
            day = raw.get("day")
            if not isinstance(day, str):
                raise ValueError("Trade entry is missing clearing date")
            if day not in checked_days:
                d = date.fromisoformat(day)
                periods.research_dates("development", d, d)
                checked_days.add(day)
            side = int(raw.get("side", default_side))
            decision_t = int(raw["decision_ns"]) // SECOND
            entry_t = int(raw["entry_ns"]) // SECOND
            exit_t = int(raw["exit_ns"]) // SECOND
            net_ticks = _finite_float(raw.get("net_ticks"))
            gross_ticks = _finite_float(raw.get("gross_ticks"))
            if gross_ticks is None and net_ticks is not None:
                gross_ticks = net_ticks + cost_ticks
            raw_entry_px = raw.get("price")
            entry_price = _px_to_float(raw_entry_px)
            if "exit_price" in raw:
                exit_price = _px_to_float(raw.get("exit_price"))
            elif (
                raw_entry_px is not None and raw.get("tick") is not None and gross_ticks is not None
            ):
                exit_price = _px_to_float(raw_entry_px + side * gross_ticks * raw["tick"])
            else:
                exit_price = None
            crossed_unknown = bool(raw.get("crossed_unknown", False))
            trade = dict(
                decision_t=decision_t,
                entry_t=entry_t,
                exit_t=exit_t,
                side=side,
                entry_price=entry_price,
                exit_price=exit_price,
                stop_price=_px_to_float(raw.get("stop_price")),
                target_price=_px_to_float(raw.get("target_price")),
                net_ticks=net_ticks,
                gross_ticks=gross_ticks,
                exit_reason=str(raw.get("exit_reason", "time")),
                ambiguous=bool(raw.get("ambiguous", False)),
                crossed_unknown=crossed_unknown,
                symbol=raw.get("symbol"),
                day=day,
            )
            all_trades.append(trade)

    all_trades.sort(key=lambda t: (t["exit_t"], t["entry_t"], t["decision_t"]))
    for trade in all_trades:
        trade_entry_t.append(trade["entry_t"])
        trade_exit_t.append(trade["exit_t"])
        if not trade["crossed_unknown"] and trade["net_ticks"] is not None:
            cum_net += trade["net_ticks"]
            equity_t.append(trade["exit_t"])
            equity_net_ticks.append(round(cum_net, 6))

    start_i = int(start) if start is not None else None
    end_i = int(end) if end is not None else None
    if start_i is None and end_i is None:
        matched = all_trades
    else:
        matched = [
            t
            for t in all_trades
            if (start_i is None or t["exit_t"] > start_i)
            and (end_i is None or t["entry_t"] <= end_i)
        ]

    total_trades = len(matched)
    truncated = total_trades > limit
    return dict(
        run_id=run_dir.name,
        product=spec["product"],
        condition=spec["condition"],
        start=start_i,
        end=end_i,
        side=default_side,
        horizon_seconds=int(spec["horizon_seconds"]),
        pins=dict(spec.get("pins") or {}),
        total_trades=total_trades,
        truncated=truncated,
        trades=matched[:limit],
        equity_t=equity_t,
        equity_net_ticks=equity_net_ticks,
        trade_entry_t=trade_entry_t,
        trade_exit_t=trade_exit_t,
    )
