"""Discovery and trade-ledger reader for published one-second replay runs."""

from __future__ import annotations

import hashlib
import json
import math
import re
from bisect import bisect_right
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import lru_cache
from pathlib import Path

from strategy_core import reference_calendar as rc
from strategy_core.market import PX, SECOND

from . import periods
from .databento_common import ROOT

RUNS = ROOT / "data/research/second-runs"
RUN_FORMAT = "second-rule.v1"
_PRODUCT_RE = re.compile(r"^[A-Z0-9]{1,8}$")
_REVISION_RE = re.compile(r"^[a-f0-9]{64}$")
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_HOLDOUT_NS = int(
    datetime(
        periods.HOLDOUT.year, periods.HOLDOUT.month, periods.HOLDOUT.day, tzinfo=UTC
    ).timestamp()
    * SECOND
)


def _file_identity(path: Path) -> tuple[int, int, int, int]:
    st = path.stat()
    return (st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)


def _strict_int(value, name: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"Replay run has invalid {name}")
    if minimum is not None and value < minimum:
        raise ValueError(f"Replay run has invalid {name}")
    return value


def _optional_finite_float(value, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Replay run has invalid {name}")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"Replay run has invalid {name}")
    return out


def _required_finite_float(value, name: str) -> float:
    out = _optional_finite_float(value, name)
    if out is None:
        raise ValueError(f"Replay run is missing {name}")
    return out


def _px_to_float(value, name: str) -> float | None:
    raw = _optional_finite_float(value, name)
    return None if raw is None else raw / PX


def _validate_development_range(start_raw, end_raw) -> tuple[date, date]:
    if not isinstance(start_raw, str) or not isinstance(end_raw, str):
        raise ValueError("Replay run is missing start or end date")
    start_d = date.fromisoformat(start_raw)
    end_d = date.fromisoformat(end_raw)
    periods.research_dates("development", start_d, end_d)
    return start_d, end_d


def _validate_pins(pins_raw, product: str) -> dict[str, str]:
    if not isinstance(pins_raw, dict) or not pins_raw:
        raise ValueError("Replay run is missing dataset pins")
    pins: dict[str, str] = {}
    for key, rev in pins_raw.items():
        if (
            not isinstance(key, str)
            or not _PRODUCT_RE.fullmatch(key)
            or not isinstance(rev, str)
            or not _REVISION_RE.fullmatch(rev)
        ):
            raise ValueError("Replay run has invalid dataset pins")
        pins[key] = rev
    if product not in pins:
        raise ValueError("Replay run pins omit target product")
    return pins


def _validate_exit_reasons(raw) -> dict[str, int] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("Replay run has invalid exit_reasons")
    out: dict[str, int] = {}
    for key, count in raw.items():
        if not isinstance(key, str):
            raise ValueError("Replay run has invalid exit_reasons")
        out[key] = _strict_int(count, f"exit_reasons[{key}]", minimum=0)
    return out


def _validate_run_report(
    run_dir: Path,
) -> tuple[dict, bytes, Path, date, date, dict[str, str]]:
    run_file = run_dir / "run.json"
    trades_file = run_dir / "trades.jsonl"
    if not run_file.is_file() or not trades_file.is_file():
        raise FileNotFoundError(f"Replay run not found: {run_dir.name}")
    run_bytes = run_file.read_bytes()
    report = json.loads(run_bytes.decode("utf-8"))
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
    pins = _validate_pins(spec.get("pins"), product)
    start_d, end_d = _validate_development_range(spec.get("start"), spec.get("end"))
    _strict_int(spec.get("horizon_seconds"), "horizon_seconds", minimum=1)
    side = spec.get("side", 1)
    if isinstance(side, bool) or side not in (-1, 1):
        raise ValueError("Replay run has invalid side")
    if not isinstance(spec.get("condition"), str):
        raise ValueError("Replay run is missing condition")
    return report, run_bytes, trades_file, start_d, end_d, pins


def _build_summary(run_dir: Path, report: dict, start_d: date, end_d: date, pins: dict[str, str]):
    spec = report["spec"]
    if "trades" not in report:
        raise ValueError("Replay run is missing trades")
    trades = _strict_int(report["trades"], "trades", minimum=0)
    stop_vol = _optional_finite_float(spec.get("stop_vol"), "stop_vol")
    target_vol = _optional_finite_float(spec.get("target_vol"), "target_vol")
    is_bracket = stop_vol is not None or target_vol is not None
    if is_bracket:
        if "total_trades" not in report:
            raise ValueError("Bracket replay run is missing total_trades")
        total_trades = _strict_int(report["total_trades"], "total_trades", minimum=0)
    else:
        total_trades = _strict_int(report.get("total_trades", trades), "total_trades", minimum=0)
    if "net_ticks" not in report:
        raise ValueError("Replay run is missing net_ticks")
    net_ticks = _required_finite_float(report["net_ticks"], "net_ticks")
    cost_ticks = _optional_finite_float(
        report.get("cost_ticks", spec.get("round_trip_ticks", 0.0)), "cost_ticks"
    )
    gross_ticks = _optional_finite_float(report.get("gross_ticks"), "gross_ticks")
    if gross_ticks is None and cost_ticks is not None:
        gross_ticks = net_ticks + trades * cost_ticks
    win_rate = _optional_finite_float(report.get("win_rate"), "win_rate")
    exit_reasons = _validate_exit_reasons(report.get("exit_reasons"))
    return dict(
        id=run_dir.name,
        product=spec["product"],
        condition=spec["condition"],
        start=start_d.isoformat(),
        end=end_d.isoformat(),
        horizon_seconds=int(spec["horizon_seconds"]),
        side=int(spec.get("side", 1)),
        trades=trades,
        total_trades=total_trades,
        net_ticks=net_ticks,
        gross_ticks=gross_ticks,
        win_rate=win_rate,
        exit_reasons=exit_reasons,
        stop_vol=stop_vol,
        target_vol=target_vol,
        pins=dict(pins),
    )


@dataclass(frozen=True)
class _SegmentIndex:
    by_day: dict[str, tuple[tuple[int, int], ...]]
    opens: tuple[int, ...]
    closes: tuple[int, ...]
    days: tuple[str, ...]

    def contains_on_day(self, day: str, ts_ns: int) -> bool:
        intervals = self.by_day.get(day)
        if not intervals:
            return False
        return any(lo <= ts_ns <= hi for lo, hi in intervals)

    def contains_on_or_after(self, min_day: str, ts_ns: int) -> bool:
        if not self.opens:
            return False
        idx = bisect_right(self.opens, ts_ns) - 1
        while idx >= 0 and self.opens[idx] <= ts_ns:
            if ts_ns <= self.closes[idx] and self.days[idx] >= min_day:
                return True
            if self.closes[idx] < ts_ns:
                break
            idx -= 1
        return False


def _index_segments(by_day_raw: dict[str, list[tuple[int, int]]]) -> _SegmentIndex:
    by_day: dict[str, tuple[tuple[int, int], ...]] = {}
    flat: list[tuple[int, int, str]] = []
    for day, intervals in sorted(by_day_raw.items()):
        ordered = tuple(sorted(intervals))
        by_day[day] = ordered
        for lo, hi in ordered:
            flat.append((lo, hi, day))
    flat.sort(key=lambda item: (item[0], item[1], item[2]))
    return _SegmentIndex(
        by_day=by_day,
        opens=tuple(item[0] for item in flat),
        closes=tuple(item[1] for item in flat),
        days=tuple(item[2] for item in flat),
    )


def _calendar_segments_index(product: str, start_d: date, end_d: date) -> _SegmentIndex:
    by_day: dict[str, list[tuple[int, int]]] = {}
    for seg in rc.segments(product, start_d, end_d):
        day_iso = seg.trade_date.isoformat()
        lo = int(seg.open.timestamp()) * SECOND
        hi = int(seg.close.timestamp()) * SECOND
        by_day.setdefault(day_iso, []).append((lo, hi))
    return _index_segments(by_day)


def _manifest_segments_index(
    store_root: Path,
    product: str,
    pin: str,
    start_iso: str,
    end_iso: str,
    cal_edition: str,
) -> tuple[_SegmentIndex, dict[str, str | None], bytes]:
    from .feature_archive import fingerprint
    from .second_archive import FORMAT

    manifest_path = store_root / product / f"{pin}.json"
    manifest_bytes = manifest_path.read_bytes()
    spec = json.loads(manifest_bytes.decode("utf-8"))
    if (
        not isinstance(spec, dict)
        or spec.get("format") != FORMAT
        or spec.get("product") != product
        or fingerprint(spec) != pin
    ):
        raise ValueError("Invalid decision dataset")
    if spec.get("edition") != cal_edition:
        raise ValueError("Rebuild to use the current reference calendar")
    days_map = spec.get("days")
    if not isinstance(days_map, dict):
        raise ValueError("Pinned dataset manifest is missing days")
    by_day: dict[str, list[tuple[int, int]]] = {}
    day_symbols: dict[str, str | None] = {}
    for day_iso, meta in days_map.items():
        if start_iso <= day_iso <= end_iso:
            segs = meta.get("segments")
            if not isinstance(segs, list):
                raise ValueError("Pinned dataset manifest has invalid segments")
            by_day[day_iso] = [(int(lo), int(hi)) for lo, hi in segs]
            sym = meta.get("symbol")
            day_symbols[day_iso] = sym if isinstance(sym, str) else None
    return _index_segments(by_day), day_symbols, manifest_bytes


@dataclass(frozen=True)
class _ValidatedRun:
    version: str
    summary: dict
    cost_ticks: float
    trades: tuple[dict, ...]
    equity_t: tuple[int, ...]
    equity_net_ticks: tuple[float, ...]
    trade_entry_t: tuple[int, ...]
    trade_exit_t: tuple[int, ...]
    trade_symbols: tuple[str | None, ...]


def _calendar_edition(cal_edition: str | None = None) -> str:
    if cal_edition is not None:
        return cal_edition
    from .second_data import calendar_edition

    return calendar_edition()


def _validate_trade_timestamp(
    ts_ns: int,
    *,
    day: str,
    label: str,
    same_day: bool,
    cal_index: _SegmentIndex,
    manifest_index: _SegmentIndex | None,
) -> None:
    if ts_ns >= _HOLDOUT_NS:
        raise ValueError(f"Trade {label} timestamp enters the holdout period and is not read")
    if same_day:
        if not cal_index.contains_on_day(day, ts_ns):
            raise ValueError(
                f"Trade {label} timestamp falls outside scheduled development segments"
            )
        if manifest_index is not None and not manifest_index.contains_on_day(day, ts_ns):
            raise ValueError(f"Trade {label} timestamp falls outside pinned dataset segments")
    else:
        if not cal_index.contains_on_or_after(day, ts_ns):
            raise ValueError(
                f"Trade {label} timestamp falls outside scheduled development segments"
            )
        if manifest_index is not None and not manifest_index.contains_on_or_after(day, ts_ns):
            raise ValueError(f"Trade {label} timestamp falls outside pinned dataset segments")


@lru_cache(maxsize=64)
def _load_validated_run_cached(
    run_dir_str: str,
    run_file_id: tuple[int, int, int, int],
    trades_file_id: tuple[int, int, int, int],
    store_root_str: str | None,
    manifest_file_id: tuple[int, int, int, int] | None,
    cal_edition: str,
) -> _ValidatedRun:
    del run_file_id, trades_file_id, manifest_file_id
    run_dir = Path(run_dir_str)
    report, run_bytes, trades_file, start_d, end_d, pins = _validate_run_report(run_dir)
    summary = _build_summary(run_dir, report, start_d, end_d, pins)
    spec = report["spec"]
    product = spec["product"]
    start_iso = start_d.isoformat()
    end_iso = end_d.isoformat()
    default_side = int(spec.get("side", 1))
    cost_ticks = (
        _optional_finite_float(
            report.get("cost_ticks", spec.get("round_trip_ticks", 0.0)), "cost_ticks"
        )
        or 0.0
    )

    cal_index = _calendar_segments_index(product, start_d, end_d)
    manifest_index: _SegmentIndex | None = None
    manifest_day_symbols: dict[str, str | None] | None = None
    manifest_bytes: bytes | None = None
    if store_root_str is not None:
        manifest_index, manifest_day_symbols, manifest_bytes = _manifest_segments_index(
            Path(store_root_str), product, pins[product], start_iso, end_iso, cal_edition
        )

    checked_days: set[str] = set()
    all_trades: list[dict] = []

    trades_bytes = trades_file.read_bytes()
    for raw_line in trades_bytes.decode("utf-8").splitlines():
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
            if not (start_d <= d <= end_d):
                raise ValueError("Trade clearing date falls outside replay run range")
            checked_days.add(day)

        side_raw = raw.get("side", default_side)
        if isinstance(side_raw, bool) or side_raw not in (-1, 1):
            raise ValueError("Trade entry has invalid side")
        side = int(side_raw)

        decision_ns = _strict_int(raw.get("decision_ns"), "decision_ns")
        entry_ns = _strict_int(raw.get("entry_ns"), "entry_ns")
        exit_ns = _strict_int(raw.get("exit_ns"), "exit_ns")
        if not (decision_ns <= entry_ns <= exit_ns):
            raise ValueError("Trade timestamps are not chronological")
        _validate_trade_timestamp(
            decision_ns,
            day=day,
            label="decision_ns",
            same_day=True,
            cal_index=cal_index,
            manifest_index=manifest_index,
        )
        _validate_trade_timestamp(
            entry_ns,
            day=day,
            label="entry_ns",
            same_day=True,
            cal_index=cal_index,
            manifest_index=manifest_index,
        )
        _validate_trade_timestamp(
            exit_ns,
            day=day,
            label="exit_ns",
            same_day=False,
            cal_index=cal_index,
            manifest_index=manifest_index,
        )

        net_ticks = _optional_finite_float(raw.get("net_ticks"), "net_ticks")
        gross_ticks = _optional_finite_float(raw.get("gross_ticks"), "gross_ticks")
        if gross_ticks is None and net_ticks is not None:
            gross_ticks = net_ticks + cost_ticks
        raw_entry_px = _required_finite_float(raw.get("price"), "price")
        entry_price = raw_entry_px / PX
        if "exit_price" in raw:
            exit_price = _required_finite_float(raw.get("exit_price"), "exit_price") / PX
        else:
            raw_tick = _optional_finite_float(raw.get("tick"), "tick")
            if raw_tick is not None and gross_ticks is not None:
                exit_price = (raw_entry_px + side * gross_ticks * raw_tick) / PX
            else:
                raise ValueError("Trade entry is missing exit_price")
        crossed_unknown = bool(raw.get("crossed_unknown", False))
        symbol_raw = raw.get("symbol")
        if not isinstance(symbol_raw, str) or not symbol_raw.strip():
            raise ValueError("Trade entry is missing symbol")
        if manifest_day_symbols is not None:
            expected_symbol = manifest_day_symbols.get(day)
            if not expected_symbol or symbol_raw != expected_symbol:
                raise ValueError("Trade entry symbol does not match pinned clearing date contract")
        raw_exit_reason = raw.get("exit_reason")
        if raw_exit_reason is not None and not isinstance(raw_exit_reason, str):
            raise ValueError("Trade entry has invalid exit_reason")
        exit_reason = raw_exit_reason if raw_exit_reason else None
        all_trades.append(
            dict(
                decision_t=decision_ns // SECOND,
                entry_t=entry_ns // SECOND,
                exit_t=exit_ns // SECOND,
                side=side,
                entry_price=entry_price,
                exit_price=exit_price,
                stop_price=_px_to_float(raw.get("stop_price"), "stop_price"),
                target_price=_px_to_float(raw.get("target_price"), "target_price"),
                net_ticks=net_ticks,
                gross_ticks=gross_ticks,
                exit_reason=exit_reason,
                ambiguous=bool(raw.get("ambiguous", False)),
                breakeven_armed=bool(raw.get("breakeven_armed", False)),
                crossed_unknown=crossed_unknown,
                symbol=symbol_raw,
                day=day,
            )
        )

    all_trades.sort(key=lambda t: (t["exit_t"], t["entry_t"], t["decision_t"]))
    equity_t: list[int] = []
    equity_net_ticks: list[float] = []
    trade_entry_t: list[int] = []
    trade_exit_t: list[int] = []
    trade_symbols: list[str | None] = []
    cum_net = 0.0
    verified_count = 0
    interrupted_count = 0
    for trade in all_trades:
        trade_entry_t.append(trade["entry_t"])
        trade_exit_t.append(trade["exit_t"])
        trade_symbols.append(trade["symbol"])
        if trade["crossed_unknown"]:
            interrupted_count += 1
        else:
            verified_count += 1
            if trade["net_ticks"] is None:
                raise ValueError("Verified trade entry is missing net_ticks")
            cum_net += trade["net_ticks"]
            equity_t.append(trade["exit_t"])
            equity_net_ticks.append(round(cum_net, 6))

    if len(all_trades) != summary["total_trades"]:
        raise ValueError("Trade ledger count does not match replay report")
    if verified_count != summary["trades"]:
        raise ValueError("Verified trade count does not match replay report")
    if "verified_trades" in report:
        reported_verified = _strict_int(report["verified_trades"], "verified_trades", minimum=0)
        if verified_count != reported_verified:
            raise ValueError("Verified trade count does not match replay report")
    if "coverage_interrupted_trades" in report:
        reported_interrupted = _strict_int(
            report["coverage_interrupted_trades"], "coverage_interrupted_trades", minimum=0
        )
        if interrupted_count != reported_interrupted:
            raise ValueError("Coverage-interrupted trade count does not match replay report")
    if not math.isclose(cum_net, summary["net_ticks"], rel_tol=1e-6, abs_tol=1e-4):
        raise ValueError("Verified net ticks do not match replay report")

    digest = hashlib.sha256()
    digest.update(run_bytes)
    digest.update(b"\0")
    digest.update(trades_bytes)
    if manifest_bytes is not None:
        digest.update(b"\0")
        digest.update(manifest_bytes)
    run_version = digest.hexdigest()[:16]

    return _ValidatedRun(
        version=run_version,
        summary=summary,
        cost_ticks=cost_ticks,
        trades=tuple(all_trades),
        equity_t=tuple(equity_t),
        equity_net_ticks=tuple(equity_net_ticks),
        trade_entry_t=tuple(trade_entry_t),
        trade_exit_t=tuple(trade_exit_t),
        trade_symbols=tuple(trade_symbols),
    )


@lru_cache(maxsize=128)
def _run_product_and_pin(
    run_dir_str: str, run_file_id: tuple[int, int, int, int]
) -> tuple[str, str]:
    del run_file_id
    report, _, _, _, _, pins = _validate_run_report(Path(run_dir_str))
    product = report["spec"]["product"]
    return product, pins[product]


def _load_validated_run(
    run_dir: Path,
    *,
    store_root: Path | str | None = None,
    cal_edition: str | None = None,
) -> _ValidatedRun:
    run_file = run_dir / "run.json"
    trades_file = run_dir / "trades.jsonl"
    if not run_file.is_file() or not trades_file.is_file():
        raise FileNotFoundError(f"Replay run not found: {run_dir.name}")
    run_file_id = _file_identity(run_file)
    trades_file_id = _file_identity(trades_file)

    manifest_store_str: str | None = None
    manifest_file_id: tuple[int, int, int, int] | None = None
    if store_root is not None:
        product, pin = _run_product_and_pin(str(run_dir), run_file_id)
        store_path = Path(store_root).resolve()
        candidate = store_path / product / f"{pin}.json"
        if not candidate.is_file():
            raise FileNotFoundError(f"Pinned dataset manifest not found: {product}/{pin}")
        manifest_store_str = str(store_path)
        manifest_file_id = _file_identity(candidate)

    return _load_validated_run_cached(
        str(run_dir),
        run_file_id,
        trades_file_id,
        manifest_store_str,
        manifest_file_id,
        _calendar_edition(cal_edition),
    )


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


def list_runs(
    runs_root: Path | str,
    product: str,
    *,
    store_root: Path | str | None = None,
) -> dict:
    """Discover published, ledger-validated development-period replay runs for `product`."""
    if not isinstance(product, str) or not _PRODUCT_RE.fullmatch(product):
        raise ValueError("Invalid product")
    root = Path(runs_root)
    if not root.is_dir():
        return dict(product=product, runs=[])
    resolved_root = root.resolve()
    cal_edition = _calendar_edition()
    found: list[tuple[int, str, dict]] = []
    for entry in root.iterdir():
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        if not _RUN_ID_RE.fullmatch(entry.name):
            continue
        try:
            resolved_entry = entry.resolve()
            if resolved_entry.parent != resolved_root:
                continue
            run_file = resolved_entry / "run.json"
            if not run_file.is_file():
                continue
            run_file_id = _file_identity(run_file)
            run_product, _ = _run_product_and_pin(str(resolved_entry), run_file_id)
            if run_product != product:
                continue
            validated = _load_validated_run(
                resolved_entry, store_root=store_root, cal_edition=cal_edition
            )
            mtime_ns = run_file_id[1]
            summary = dict(validated.summary)
            summary["version"] = validated.version
            summary["pins"] = dict(summary["pins"])
            if summary["exit_reasons"] is not None:
                summary["exit_reasons"] = dict(summary["exit_reasons"])
        except (FileNotFoundError, OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
            continue
        found.append((mtime_ns, resolved_entry.name, summary))
    found.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return dict(product=product, runs=[item[2] for item in found])


def load_trades(
    runs_root: Path | str,
    run_id: str,
    *,
    start: int | None = None,
    end: int | None = None,
    limit: int = 500,
    include_trades: bool = True,
    include_summary: bool = True,
    store_root: Path | str | None = None,
) -> dict:
    """Load closed trades (filtered to `(start, end]`) and/or full cumulative equity for one run."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("Invalid trade limit")
    if start is not None and end is not None and int(end) <= int(start):
        raise ValueError("Invalid trade range")
    run_dir = _resolve_run_dir(runs_root, run_id)
    validated = _load_validated_run(run_dir, store_root=store_root)
    summary = validated.summary

    start_i = int(start) if start is not None else None
    end_i = int(end) if end is not None else None
    if not include_trades:
        matched: list[dict] = []
        total_trades = len(validated.trades)
        truncated = False
    elif start_i is None and end_i is None:
        matched = [dict(t) for t in validated.trades[:limit]]
        total_trades = len(validated.trades)
        truncated = total_trades > limit
    else:
        filtered = [
            t
            for t in validated.trades
            if (start_i is None or t["exit_t"] > start_i)
            and (end_i is None or t["entry_t"] <= end_i)
        ]
        total_trades = len(filtered)
        truncated = total_trades > limit
        matched = [dict(t) for t in filtered[:limit]]

    return dict(
        run_id=run_dir.name,
        version=validated.version,
        product=summary["product"],
        condition=summary["condition"],
        run_start=summary["start"],
        run_end=summary["end"],
        start=start_i,
        end=end_i,
        side=summary["side"],
        horizon_seconds=summary["horizon_seconds"],
        pins=dict(summary["pins"]),
        total_trades=total_trades,
        truncated=truncated,
        trades=matched,
        equity_t=list(validated.equity_t) if include_summary else [],
        equity_net_ticks=list(validated.equity_net_ticks) if include_summary else [],
        trade_entry_t=list(validated.trade_entry_t) if include_summary else [],
        trade_exit_t=list(validated.trade_exit_t) if include_summary else [],
        trade_symbols=list(validated.trade_symbols) if include_summary else [],
    )
