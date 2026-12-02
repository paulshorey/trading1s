"""Reproducible GC development-year continuous-feature comparisons."""

import json
import tempfile
from dataclasses import asdict
from pathlib import Path

import numpy as np
from strategy_core import bar_simulator, decision_structure
from strategy_core import continuous_policy as policy
from strategy_core.market import MINUTE, PX

from . import bar_simulation, gc_development
from .databento_common import ROOT
from .decision_view import build_view, native_seconds, session_clock, verified_source
from .feature_archive import fingerprint, schema
from .session_pilot import build_edition, digest


def write_json(path, value):
    path.write_text(json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n")


def source_edition(year, root):
    edition = gc_development.annual_edition(year)
    days = sorted(edition["sessions"])
    path = root / "sources" / f"GC-{days[0]}_{days[-1]}" / "manifest.json"
    if path.exists():
        stored = json.loads(path.read_text())["reference"]
        # The previous GC comparison predates the calendar extension. Retain its
        # edition only when every dated GC fact and selection assumption matches.
        original = "74844dfae599e31b49b4eb0a34b268c2ff55df6ab2a9894465a1df9ea0708322"
        if stored == (edition | {"calendar_edition": original}):
            return stored
    return edition


def prepare(year, root):
    edition = source_edition(year, root)
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "edition.json"
        write_json(path, edition)
        source = build_edition(path, root / "sources")
    decisions = build_view(Path(source["path"]), root / "decisions")
    return dict(source=source, decisions=decisions, calendar_edition=edition["calendar_edition"])


def annual_inputs(root, year):
    edition = source_edition(year, root)
    days = sorted(edition["sessions"])
    name = f"GC-{days[0]}_{days[-1]}"
    source = root / "sources" / name
    decisions = root / "decisions" / (name + "-decisions")
    meta, front, parts, mappings = verified_source(source)
    index = json.loads((decisions / "manifest.json").read_text())
    identity = dict(
        source=digest(source / "manifest.json"),
        decisions=digest(decisions / "manifest.json"),
        calendar=edition["calendar_edition"],
    )
    if (
        meta.get("reference") != edition
        or index["source_manifest"] != identity["source"]
        or index["front_sha256"] != meta["front_selection_sha256"]
        or index["latency_ns"] != 0
        or sorted(index["sessions"]) != days
        or index["version"] != 1
    ):
        raise ValueError("Incompatible source, reference calendar or decision edition")
    return source, decisions, meta, front, parts, mappings, index, identity


def replay_year(inputs, settings, *, every_second=False):
    source, decisions, meta, front, parts, mappings, index, _ = inputs
    ref = meta["reference"]
    tick = ref["tick_size_fixed"]
    cents = round(tick / PX * ref["multiplier"] * 100)
    specs = {
        cost: bar_simulator.Assumptions(tick_value_cents=cents, slippage_ticks=m, fee_cents=250 * m)
        for cost, m in (("base", 1), ("stress", 2))
    }
    portfolios = {
        (cost, s.name): bar_simulator.Portfolio(spec)
        for cost, spec in specs.items()
        for s in settings
    }
    last_use = {}
    for row in front["sessions"]:
        chosen = row["selected"]
        if chosen:
            last_use[chosen["symbol"], chosen["delivery"]] = row["trade_date"]
    states = {}
    day_results, all_rows, labels = [], [], []
    for choice in front["sessions"]:
        day, chosen = choice["trade_date"], choice["selected"]
        selected = (chosen["symbol"], chosen["delivery"]) if chosen else None
        info = meta["sessions"][day]
        ends = session_clock(info)
        minute = np.flatnonzero(ends % MINUTE == 0)
        values = None
        for key, until in last_use.items():
            symbol, delivery = key
            part = parts.get((day, symbol))
            if day > until or part is None or part["delivery_month"] != delivery:
                states.pop(key, None)
                continue
            dense, ids = native_seconds(
                source, part, symbol, ends, info["utc_conditions"], mappings
            )
            if key not in states:
                states[key] = policy.DeliveryHistory(tick)
            features = states[key].consume(dense, ends, info["first_ordinal"], minute)
            if key == selected:
                values = features
                selected_close, selected_ids = dense[:, 3], ids
        entry = index["sessions"][day]
        path = decisions / (day + ".npz")
        if entry["selected"] != chosen or digest(path) != entry["sha256"]:
            raise ValueError(f"Unexpected selection or decision file on {day}")
        with np.load(path, allow_pickle=False) as z:
            base = {
                k: z[k]
                for k in (
                    "end_ns",
                    "slot_ordinal",
                    "close",
                    "eligible",
                    "observed",
                    "instrument_id",
                )
            }
        if not np.array_equal(ends, base["end_ns"]) or (
            selected
            and (
                values is None
                or not np.array_equal(selected_close, base["close"])
                or not np.array_equal(selected_ids, base["instrument_id"])
            )
        ):
            raise ValueError(f"Decision clock or native tape mismatch on {day}")
        rows, indices = policy.feature_rows(base, minute, values)
        keys = {selected} if selected else set()
        for p in portfolios.values():
            if p.position:
                keys.add((p.position.order.symbol, p.position.order.delivery))
        tapes = bar_simulation.day_tapes(
            source, parts, mappings, day, info, ends, keys, selected, tick
        )
        report = dict(
            day=day,
            selected=chosen,
            selection_reason=choice["reason"],
            common_minutes=len(rows),
            signals={},
            base={},
            stress={},
        )
        for s in settings:
            signal = np.zeros(len(ends), dtype="i1")
            signal[indices] = s.evaluate(rows)[0]
            report["signals"][s.name] = int(np.count_nonzero(signal))
            for cost in specs:
                p = portfolios[cost, s.name]
                before = len(p.trades)
                p.replay(day, selected, ends, tapes, signal, every_second=every_second)
                p.finish_day(int(ends[-1]))
                report[cost][s.name] = sum(t["net_cents"] for t in p.trades[before:])
        # Outcome screening happens after all entries, fills and exits for this date.
        horizon_file = decisions / (day + ".horizons.npy")
        if digest(horizon_file) != entry["horizon_sha256"]:
            raise ValueError(f"Unexpected horizon file on {day}")
        flags = np.load(horizon_file, allow_pickle=False)[
            :, index["horizons"].index(policy.HORIZON)
        ]
        label = policy.forward_ticks(base, indices, flags, tick)
        report["labeled_common_minutes"] = int(np.isfinite(label).sum())
        day_results.append(report)
        all_rows.append(rows)
        labels.append(label)
    return day_results, np.concatenate(all_rows), np.concatenate(labels), portfolios, specs


def compare(root, output, years, distance="both", rsi_change="both", *, every_second=False):
    if not years or len(set(years)) != len(years):
        raise ValueError("Supply one or more distinct development years")
    settings = policy.variants(distance, rsi_change)
    builders = schema()["builders"] | {
        mod.__name__: digest(Path(mod.__file__))
        for mod in (gc_development, decision_structure, policy, bar_simulator, bar_simulation)
    }
    contract = dict(
        format="gc-continuous-comparison.v1",
        years={},
        switches=[asdict(s) for s in settings],
        columns=dict(policy.INPUTS),
        horizon=policy.HORIZON,
        bootstrap_seed=policy.SEED,
        bootstrap_draws=policy.BOOTSTRAP_DRAWS,
        builders=builders,
        runner=digest(Path(__file__)),
        lock=digest(ROOT / "uv.lock"),
    )
    all_days, diagnostics, portfolios, views, outcomes, trades = {}, {}, {}, [], [], {}
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        stage = Path(tmp) / "run"
        stage.mkdir()
        with (stage / "trades.jsonl").open("w") as ledger:
            for year in sorted(years):
                inputs = annual_inputs(root, year)
                days, rows, labels, books, specs = replay_year(
                    inputs, settings, every_second=every_second
                )
                contract["years"][str(year)] = inputs[-1] | {
                    "costs": {k: asdict(v) for k, v in specs.items()}
                }
                np.save(stage / f"decisions-{year}.npy", rows, allow_pickle=False)
                np.save(stage / f"labels-{year}.npy", labels, allow_pickle=False)
                all_days[year] = days
                diagnostics[str(year)] = policy.diagnostics(rows, labels, settings)
                portfolios[str(year)] = {}
                for (cost, name), book in books.items():
                    k = cost + "." + name
                    trades.setdefault(k, []).extend(book.trades)
                    portfolios[str(year)][k] = policy.performance(book.trades, len(rows)) | {
                        "open_position": asdict(book.position) if book.position else None
                    }
                    for trade in book.trades:
                        ledger.write(
                            json.dumps(
                                dict(year=year, cost=cost, variant=name, **trade), sort_keys=True
                            )
                            + "\n"
                        )
                views.append(rows)
                outcomes.append(labels)
        common = sum(len(rows) for rows in views)
        diagnostics["pooled"] = policy.diagnostics(
            np.concatenate(views), np.concatenate(outcomes), settings
        )
        portfolios["pooled"] = {k: policy.performance(ts, common) for k, ts in trades.items()}
        write_json(stage / "daily.json", all_days)
        paired = policy.contrasts(all_days, settings)
        result = dict(
            contract=contract,
            common_minutes=common,
            diagnostics=diagnostics,
            portfolios=portfolios,
            contrasts=paired,
            weekly_sensitivity=policy.contrasts(all_days, settings, weekly=True),
            replication=policy.replicated_comparisons(paired, years),
            hashes={p.name: digest(p) for p in stage.iterdir()},
        )
        write_json(stage / "summary.json", result)
        final = output / fingerprint(contract)
        try:
            stage.rename(final)
        except OSError:
            if (
                not final.is_dir()
                or any(
                    not (final / p.name).is_file() or digest(final / p.name) != digest(p)
                    for p in stage.iterdir()
                )
                or set(p.name for p in final.iterdir()) != set(p.name for p in stage.iterdir())
            ):
                raise ValueError("Existing experiment publication differs") from None
    return dict(path=str(final), common_minutes=common)
