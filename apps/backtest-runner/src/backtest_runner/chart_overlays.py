"""Calendar events and simulated trade ledgers drawn over a signal chart."""

import json
import re
from datetime import UTC, date, datetime, timedelta
from functools import cached_property
from pathlib import Path

from strategy_core import reference_calendar as rc
from strategy_core.market import PX, SECOND

from .session_pilot import digest
from .signal_chart import OPEN_BEFORE, Memo, identity

EVENT_LIMIT = 600
# Overlays end where the dates open for review end, like the sessions they are drawn on.
OPEN_UNTIL = int(datetime.fromisoformat(OPEN_BEFORE).replace(tzinfo=UTC).timestamp()) - 1
LAST_OPEN_DAY = (date.fromisoformat(OPEN_BEFORE) - timedelta(days=1)).isoformat()
OUTRIGHT = re.compile(r"([A-Z0-9]+?)[FGHJKMNQUVXZ][0-9]{1,2}")


def events(product, start, end, limit=EVENT_LIMIT):
    """Occurrences in [start, end] UTC seconds for the events that apply to a product.

    A wide range holds more occurrences than a chart can label, so the rarest event types
    are kept first and the rest are reported by count only. Nothing after the dates open for
    review is returned."""
    end = min(end, OPEN_UNTIL)
    if start > end:
        return dict(edition=rc.edition(), types={}, events=[], omitted={})
    first = datetime.fromtimestamp(start, UTC).date() - timedelta(days=1)
    final = datetime.fromtimestamp(end, UTC).date() + timedelta(days=1)
    found, types = {}, {}
    for event, kind in rc.event_types().items():
        span = rc.coverage(event)
        if span is None or not rc.applies(event, product):
            continue
        lo, hi = max(span[0], first), min(span[1], final)
        rows = []
        if lo <= hi:
            for item in rc.occurrences(event, lo, hi):
                at = int(item.at.timestamp())
                if start <= at <= end:
                    rows.append([at, event, item.status, item.local.isoformat(timespec="minutes")])
        if rows:
            found[event] = rows
            types[event] = dict(
                category=kind["category"],
                description=kind["description"],
                venue=kind["venue"],
                zone=kind["zone"],
            )
    kept, omitted, total = [], {}, 0
    for event, rows in sorted(found.items(), key=lambda item: (len(item[1]), item[0])):
        if total + len(rows) <= limit:
            kept.extend(rows)
            total += len(rows)
        else:
            omitted[event] = len(rows)
    return dict(edition=rc.edition(), types=types, events=sorted(kept), omitted=omitted)


def product_of(symbol):
    match = OUTRIGHT.fullmatch(symbol)
    return match.group(1) if match else None


def _portfolios(node, prefix=()):
    """Summary statistics by portfolio name, summed over any grouping by year."""
    if not isinstance(node, dict):
        return
    if "trades" in node and "net_cents" in node:
        yield prefix[-1], node
        return
    for key, value in node.items():
        yield from _portfolios(value, (*prefix, key))


def _summary_totals(summary):
    """Portfolio totals as published. A comparison that also writes a pooled group already
    sums its years there, so only that group is read."""
    portfolios = summary.get("portfolios")
    if isinstance(portfolios, dict) and isinstance(portfolios.get("pooled"), dict):
        portfolios = portfolios["pooled"]
    variants = {}
    for name, stats in _portfolios(portfolios):
        entry = variants.setdefault(name, dict(trades=0, net_cents=0, net_wins=0))
        for key in entry:
            entry[key] += stats.get(key, 0)
    return variants


def _variant(trade):
    return f"{trade['cost']}.{trade['variant']}" if "cost" in trade else trade["variant"]


def _open(trade):
    return trade["day"] < OPEN_BEFORE and trade["exit_day"] < OPEN_BEFORE


def _inputs(contract):
    """Input names as a list. A comparison records its columns as a name-to-unit mapping."""
    found = contract.get("inputs") or contract.get("columns")
    if isinstance(found, dict):
        return [f"{name} ({unit})" for name, unit in found.items()]
    return list(found) if isinstance(found, list) else None


class Ledgers:
    """Published simulator runs under the research data root."""

    def __init__(self, root: Path):
        self.root = root
        self.parsed = Memo(3)

    @cached_property
    def runs(self):
        found = {}
        paths = [*self.root.glob("*/*/summary.json"), *self.root.glob("*/runs/*/summary.json")]
        for path in sorted(paths):
            trades = path.with_name("trades.jsonl")
            if not trades.is_file():
                continue
            summary = json.loads(path.read_text())
            contract = summary.get("contract", {})
            with trades.open() as stream:
                line = stream.readline()
            if not line:
                continue
            sample = json.loads(line)
            product = contract.get("product") or product_of(sample["symbol"])
            years = contract.get("years")
            span = (
                [f"{min(years)}-01-01", f"{max(years)}-12-31"]
                if years
                else [contract.get("start"), contract.get("end")]
            )
            if span[0] is not None and span[0] >= OPEN_BEFORE:
                continue  # Wholly after the dates open for review.
            if span[1] is not None and span[1] < OPEN_BEFORE:
                variants = _summary_totals(summary)
            else:
                # Published totals would include later dates, so count the open rows instead.
                expected = summary.get("hashes", {}).get("trades.jsonl")
                if expected and digest(trades) != expected:
                    raise ValueError("Trade ledger checksum mismatch")
                variants = self._open_totals(trades)
                if not variants:
                    continue
                span = [span[0], LAST_OPEN_DAY]
            relative = path.parent.relative_to(self.root)
            found[path.parent.name] = dict(
                id=path.parent.name,
                family=relative.parts[0],
                format=contract.get("format"),
                product=product,
                span=span,
                assumptions=contract.get("assumptions"),
                inputs=_inputs(contract),
                tick_size_fixed=contract.get("tick_size_fixed"),
                variants=variants,
                path=path.parent,
                trades_sha256=summary.get("hashes", {}).get("trades.jsonl"),
            )
        return found

    @staticmethod
    def _open_totals(path):
        variants = {}
        with path.open() as stream:
            for line in stream:
                trade = json.loads(line)
                if not _open(trade):
                    continue
                entry = variants.setdefault(
                    _variant(trade), dict(trades=0, net_cents=0, net_wins=0)
                )
                entry["trades"] += 1
                entry["net_cents"] += trade["net_cents"]
                entry["net_wins"] += trade["net_cents"] > 0
        return variants

    def catalog(self, product):
        return [
            {k: v for k, v in run.items() if k not in ("path", "trades_sha256")}
            for run in self.runs.values()
            if run["product"] == product
        ]

    def _parse(self, run):
        path = run["path"] / "trades.jsonl"
        if run["trades_sha256"] and digest(path) != run["trades_sha256"]:
            raise ValueError("Trade ledger checksum mismatch")
        tick = run["tick_size_fixed"]
        variants = {}
        with path.open() as stream:
            for line in stream:
                trade = json.loads(line)
                if not _open(trade):
                    continue
                if tick is None:
                    tick = rc.product_term(run["product"], date.fromisoformat(trade["day"]))[1]
                variants.setdefault(_variant(trade), []).append(trade)
        return tick, variants

    def trades(self, run_id, variant):
        """One portfolio's closed trades as columns, ordered by entry."""
        run = self.runs.get(run_id)
        if run is None:
            raise ValueError("Choose a published simulation run")
        # A ledger replaced on disk is read and verified again.
        key = (run_id, identity(run["path"] / "trades.jsonl"))
        tick, variants = self.parsed.get(key, lambda: self._parse(run))
        listed = run["variants"]
        if variant not in variants and variant not in listed:
            raise ValueError(f"Choose a portfolio from {sorted(variants.keys() | listed.keys())}")
        # A listed portfolio without open rows is an empty ledger, not an error.
        rows = sorted(variants.get(variant, []), key=lambda t: t["entry_bar_start_ns"])
        price = None if tick is None else tick / PX  # unknown only without rows

        def column(key, convert=lambda value: value):
            return [convert(row[key]) for row in rows]

        def seconds(value):
            return value // SECOND

        def dollars(value):
            return value / 100

        def ticks(value):
            return round(value * price, 9)

        return dict(
            run=run_id,
            variant=variant,
            tick=price,
            assumptions=run["assumptions"],
            signal=column("signal_ns", seconds),
            entry=column("entry_bar_start_ns", seconds),
            exit=column("exit_bar_start_ns", seconds),
            side=column("side"),
            entry_price=column("entry_ticks", ticks),
            entry_reference=column("entry_reference_ticks", ticks),
            exit_price=column("exit_ticks", ticks),
            exit_reference=column("exit_reference_ticks", ticks),
            net=column("net_cents", dollars),
            gross=column("gross_cents", dollars),
            reason=column("exit_reason"),
            phase=column("exit_phase"),
            symbol=column("symbol"),
            day=column("day"),
            ambiguous=column("ambiguous", int),
            crossed_unknown=column("crossed_unknown", int),
        )
