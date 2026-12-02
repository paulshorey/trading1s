"""Verified GC 2021 OHLCV-only replay and immutable run artifacts."""

import hashlib
import json
import tempfile
from dataclasses import asdict
from datetime import date
from pathlib import Path

import numpy as np
from strategy_core import bar_simulator as sim
from strategy_core import reference_calendar, structure_policy
from strategy_core.market import MINUTE

from .databento_common import ROOT
from .decision_view import native_seconds, session_clock, verified_source
from .feature_archive import dataset_day, fingerprint
from .gc_benchmark import GC_2021_DECISIONS, GC_2021_SEAL
from .session_pilot import digest
from .structure_archive import open_dataset, read_day


def day_tapes(source, parts, mappings, day, info, ends, keys, selected, tick):
    tapes = {}
    for symbol, delivery in keys:
        part = parts.get((day, symbol))
        if part is None or part["delivery_month"] != delivery:
            if (symbol, delivery) == selected:
                raise ValueError(f"Missing selected delivery on {day}")
            # An outstanding position cannot be marked or filled from a replacement delivery.
            rows = np.zeros((len(ends), 6), dtype=np.int64)
            rows[:, 5] = 1
            ids = np.full(len(ends), -1)
        else:
            rows, ids = native_seconds(source, part, symbol, ends, info["utc_conditions"], mappings)
            if np.any(rows[:, :4] % tick):
                raise ValueError(f"Off-grid GC price on {day}")
            rows[:, :4] //= tick
        tapes[(symbol, delivery)] = rows, ids
    return tapes


def simulate(
    data_root,
    output,
    start,
    end,
    spec,
    *,
    every_second=False,
    structure_manifest=None,
    frame_prices=False,
    calendar_manifest=None,
    calendar_policy=False,
):
    if frame_prices and structure_manifest is None:
        raise ValueError("Comparing price on every frame requires a structure dataset")
    if not date(2021, 1, 1) <= start <= end <= date(2021, 12, 31):
        raise ValueError("GC simulator requires an inclusive range within 2021")
    term, tick = reference_calendar.product_term("GC", start)
    if end.isoformat() > term["valid_through"] or spec.tick_value_cents != round(
        tick * float(term["multiplier"]) / reference_calendar.NS * 100
    ):
        raise ValueError("Expected the GC tick value")
    source = data_root / "gc-history-v4/GC-2021"
    decisions = data_root / "decision-views/GC-2021-decisions"
    seal = data_root / "delivery-features-v1/GC/datasets" / (GC_2021_SEAL + ".json")
    bundle = json.loads(seal.read_text())
    m, table, parts, mappings = verified_source(source)
    dec = json.loads((decisions / "manifest.json").read_text())
    source_id = digest(source / "manifest.json")
    if (
        digest(decisions / "manifest.json") != GC_2021_DECISIONS
        or fingerprint(bundle) != GC_2021_SEAL
        or bundle["product"] != "GC"
        or bundle["days"].keys() != m["sessions"].keys()
        or dec["sessions"].keys() != m["sessions"].keys()
        or dec["source_manifest"] != source_id
        or dec["front_sha256"] != m["front_selection_sha256"]
        or dec["latency_ns"] != 0
    ):
        raise ValueError("Incompatible GC source, decision view or annual feature seal")
    contract = dict(
        format="ohlcv-1s.gc-simulator.v1",
        product="GC",
        start=str(start),
        end=str(end),
        source_manifest=source_id,
        decisions_manifest=GC_2021_DECISIONS,
        feature_dataset=GC_2021_SEAL,
        inputs=list(sim.INPUTS),
        variants=list(sim.VARIANTS),
        assumptions=asdict(spec),
        tick_size_fixed=tick,
        terms_edition=reference_calendar.edition(),
        simulator_sha256=digest(Path(sim.__file__)),
        runner_sha256=digest(Path(__file__)),
        lock_sha256=digest(ROOT / "uv.lock"),
    )
    calendar = None
    if calendar_policy and (calendar_manifest is None or structure_manifest is not None):
        raise ValueError("The calendar policy requires clocks and the price/RSI/volume baseline")
    if calendar_manifest is not None:
        from strategy_core import calendar_features

        from .reference_clocks import ClockDataset

        calendar = ClockDataset(calendar_manifest, source_id, "GC")
        contract.update(
            calendar_dataset=calendar_manifest.parent.name,
            calendar_edition=calendar.contract["edition"],
        )
        if calendar_policy:
            contract["variants"].append(calendar_features.VARIANT)
            contract["calendar_entry_rule"] = dict(
                seconds=calendar_features.BUFFER_SECONDS, releases=calendar_features.RELEASES
            )
    structure_bundle = None
    if structure_manifest is not None:
        structure_bundle = open_dataset(structure_manifest)
        if structure_bundle["source"] != source_id:
            raise ValueError("Structure source differs from the replay")
        contract.update(
            format="ohlcv-1s.gc-structure-simulator.v1",
            structure_dataset=structure_manifest.stem,
            policy_sha256=digest(Path(structure_policy.__file__)),
            variants=list(
                structure_policy.FRAME_PRICE_VARIANTS if frame_prices else structure_policy.VARIANTS
            ),
            inputs=list(structure_policy.INPUTS)
            + (list(structure_policy.FRAME_PRICE_INPUTS) if frame_prices else []),
        )
    portfolios = {v: sim.Portfolio(spec) for v in contract["variants"]}
    daily = []
    ready_total = 0
    for row in table["sessions"]:
        day = row["trade_date"]
        if not str(start) <= day <= str(end):
            continue
        info = m["sessions"][day]
        chosen = row["selected"]
        selected = (chosen["symbol"], chosen["delivery"]) if chosen else None
        ends, features = dataset_day(seal, day)
        feature_day = json.loads((seal.parent.parent / day / "manifest.json").read_text())
        decision_day = dec["sessions"][day]
        decision_file = decisions / f"{day}.npz"
        if (
            feature_day["source_manifest"] != source_id
            or feature_day["selection"]["selected"] != chosen
            or decision_day["selected"] != chosen
            or digest(decision_file) != decision_day["sha256"]
            or not np.array_equal(ends, session_clock(info))
        ):
            raise ValueError(f"Decision or feature source, selection or clock mismatch on {day}")
        keys = {selected} if selected else set()
        for portfolio in portfolios.values():
            if portfolio.position:
                order = portfolio.position.order
                keys.add((order.symbol, order.delivery))
        tapes = day_tapes(source, parts, mappings, day, info, ends, keys, selected, tick)
        with np.load(decision_file, allow_pickle=False) as base:
            if not np.array_equal(ends, base["end_ns"]):
                raise ValueError(f"Decision clock mismatch on {day}")
            eligible = base["eligible"]
            if selected:
                bars, ids = tapes[selected]
                if (
                    not np.array_equal(bars[:, 4] > 0, base["observed"])
                    or not np.array_equal(bars[:, 5] == 0, base["coverage_known"])
                    or not np.array_equal(ids, base["instrument_id"])
                    or not np.array_equal(bars[:, 3] * tick, base["close"])
                ):
                    raise ValueError(f"Decision tape disagrees with selected native bars on {day}")
            elif eligible.any():
                raise ValueError(f"Eligible decision without selection on {day}")
        if structure_bundle is not None:
            entry = structure_bundle["days"][day]
            structure = read_day(structure_manifest.parent, entry)
            if (
                entry["selected"] != chosen
                or not np.array_equal(structure["end_ns"], ends)
                or not np.array_equal(structure["eligible"], eligible)
            ):
                raise ValueError("Structure and simulation decision disagree")
            # Compare an observed current close across all policies, including neutral minutes.
            signals, ready = structure_policy.signals(
                ends,
                eligible & structure["observed"],
                features | structure,
                frame_prices=frame_prices,
            )
        else:
            signals, ready = sim.signals(ends, eligible, features)
        if calendar is not None:
            minutes = ends % MINUTE == 0
            clocks = calendar.at(day, ends[minutes], calendar_features.RELEASES)
            if calendar_policy:
                gated = signals["price_rsi_volume"].copy()
                gated[minutes] *= calendar_features.entry_allowed(clocks)
                signals[calendar_features.VARIANT] = gated
        ready_total += ready
        results = {}
        for name, portfolio in portfolios.items():
            before = len(portfolio.trades)
            portfolio.replay(day, selected, ends, tapes, signals[name], every_second=every_second)
            portfolio.finish_day(int(ends[-1]))
            closed = portfolio.trades[before:]
            results[name] = dict(
                signals=int(np.count_nonzero(signals[name])),
                closed=len(closed),
                net_cents=sum(t["net_cents"] for t in closed),
                open_at_end=portfolio.position is not None,
            )
        daily.append(
            dict(
                day=day,
                selected=chosen,
                selection_reason=row["reason"],
                scheduled_seconds=len(ends),
                eligible_minutes=ready,
                portfolios=results,
            )
        )
    if not daily:
        raise ValueError("No GC trade dates in the specified range")
    totals = {
        name: dict(
            **sim.performance(p.trades),
            orders=dict(p.counts),
            open_position=asdict(p.position) if p.position else None,
        )
        for name, p in portfolios.items()
    }
    run_id = fingerprint(contract)
    output.mkdir(parents=True, exist_ok=True)
    final = output / run_id
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        stage = Path(tmp) / "run"
        stage.mkdir()
        control_hash = hashlib.sha256()
        with (stage / "trades.jsonl").open("w") as stream:
            for name, p in portfolios.items():
                for trade in p.trades:
                    line = json.dumps(dict(variant=name, **trade), sort_keys=True) + "\n"
                    stream.write(line)
                    if calendar and name in sim.VARIANTS:
                        control_hash.update(line.encode())
        (stage / "daily.json").write_text(json.dumps(daily, indent=2, sort_keys=True) + "\n")
        if (
            calendar
            and not structure_bundle
            and spec == sim.Assumptions()
            and (start, end) == (date(2021, 1, 1), date(2021, 12, 31))
            and source_id == "6d17f932d30857be798ccbe22670093c0e60e3925b66c384d10219872ed8f3bd"
        ):
            control_daily = [
                row | {"portfolios": {v: row["portfolios"][v] for v in sim.VARIANTS}}
                for row in daily
            ]
            encoded = (json.dumps(control_daily, indent=2, sort_keys=True) + "\n").encode()
            if (
                control_hash.hexdigest()
                != "df8e2f11647ed652b7bb211a55da18a48576db0c17d1b77d27d99038a8d9f1a6"
                or hashlib.sha256(encoded).hexdigest()
                != "c3714da2627f1957f4bb25a1165fad5b509c8269993ef6375ccbb967fabf17bc"
            ):
                raise ValueError("Calendar replay changed the published GC 2021 base control")
        summary = dict(
            run_id=run_id,
            contract=contract,
            sessions=len(daily),
            eligible_minutes=ready_total,
            portfolios=totals,
            hashes={p.name: digest(p) for p in stage.iterdir()},
        )
        (stage / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
        try:
            stage.rename(final)
        except OSError:
            if not final.is_dir() or any(
                not (final / p.name).is_file() or digest(final / p.name) != digest(p)
                for p in stage.iterdir()
            ):
                raise ValueError("Existing simulation differs from replay") from None
    return dict(
        path=str(final), sessions=len(daily), eligible_minutes=ready_total, portfolios=totals
    )
