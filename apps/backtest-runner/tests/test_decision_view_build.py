import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from backtest_runner import decision_view as view
from backtest_runner.databento_common import to_ns
from strategy_core.decision_view import HorizonFlag
from strategy_core.market import SECOND
from strategy_core.native_windows import FRAMES, GAP, WARMUP


@pytest.fixture
def decision_source(tmp_path, monkeypatch):
    # These deliberately short synthetic days exercise indicator and selection paths.
    # Full calendar/source agreement is tested separately using real resolver segments.
    from backtest_runner import reference_clocks

    monkeypatch.setattr(reference_clocks, "checked_segments", lambda product, days: ([], {}))
    source = tmp_path / "source"
    source.mkdir()
    payload = source / "payload"
    payload.write_bytes(b"mapping fixture")
    dates = ["2021-01-04", "2021-01-05", "2021-01-06", "2021-01-07", "2021-01-08", "2021-01-11"]
    selection_reasons = (
        (None, "no_prior_session"),
        (0, "initialize"),
        (1, "roll"),
        (1, "retain"),
        (None, "incomplete_prior_coverage"),
        (1, "retain"),
    )
    symbols = ["GCG1", "GCJ1"]
    deliveries = ["2021-02-01", "2021-04-01"]
    mapping = {
        s: [dict(start_date=date(2021, 1, 4), end_date=date(2021, 1, 12), symbol=str(i + 1))]
        for i, s in enumerate(symbols)
    }
    monkeypatch.setattr(view, "jobs", lambda: [dict(job_id="id", product="GC", file=str(payload))])
    monkeypatch.setattr(view, "open_job", lambda _: SimpleNamespace(mappings=mapping))
    sessions, parts, selections = {}, [], []
    dtype = [
        (k, "i8") for k in ("ts_event", "open", "high", "low", "close", "volume", "instrument_id")
    ]
    first = 1
    for i, (day, (delivery_index, reason)) in enumerate(zip(dates, selection_reasons, strict=True)):
        start = to_ns(day)
        seconds = 1800 if i == 1 else 3600
        sessions[day] = dict(
            first_ordinal=first,
            scheduled_seconds=seconds,
            intervals=[[start, start + seconds * SECOND]],
            utc_conditions={day: "degraded" if i == 3 else "available"},
        )
        first += seconds
        choice = None
        if delivery_index is not None:
            choice = dict(
                symbol=symbols[delivery_index],
                delivery=deliveries[delivery_index],
                instrument_id=delivery_index + 1,
            )
        selections.append(dict(trade_date=day, open_ns=start, selected=choice, reason=reason))
        for j, symbol in enumerate(symbols):
            price = 100 * (j + 1) + i
            records = np.array(
                [
                    (start + k * SECOND, price, price, price, price, 1, j + 1)
                    for k in (0, seconds - 1)
                ],
                dtype=dtype,
            )
            path = source / f"{day}-{symbol}.npy"
            np.save(path, records)
            parts.append(
                dict(
                    trade_date=day,
                    symbol=symbol,
                    delivery_month=deliveries[j],
                    path=path.name,
                    sha256=view.digest(path),
                )
            )
    front = source / "front-selection.json"
    front.write_text(json.dumps(dict(product="GC", sessions=selections)))
    manifest = dict(
        version=4,
        month="2021",
        front_selection_sha256=view.digest(front),
        sessions=sessions,
        partitions=parts,
        source_files={"payload": "sha256:" + view.digest(payload)},
        job_id="id",
    )
    (source / "manifest.json").write_text(json.dumps(manifest))
    return source, dates, manifest


def test_build_warms_incoming_delivery_and_separates_horizons(tmp_path, decision_source):
    source, dates, _ = decision_source
    output = tmp_path / "out"
    result = view.build_view(source, output)
    assert result["rows"] == 19_800 and result["rolls"] == 1
    assert view.build_view(source, output) == result
    folder = output / "GC-2021-decisions"
    with np.load(folder / f"{dates[2]}.npz") as rolled:
        assert rolled["eligible"][0] and rolled["roll"][0]
        assert rolled["1h@1m"][0].tolist() == [200, 201, 200, 201, 3, 0]
        assert rolled["1h@1m_end_ns"][0] == to_ns(dates[1]) + 1800 * SECOND
        assert rolled["1m@1s"][0, 3] == 202
        assert not rolled["observed"][1] and rolled["coverage_known"][1]
    for day in (dates[0], dates[4]):
        with np.load(folder / f"{day}.npz") as abstained:
            assert not abstained["eligible"].any() and (abstained["instrument_id"] == -1).all()
    with np.load(folder / f"{dates[3]}.npz") as degraded:
        assert degraded["observed"][0]
        assert not degraded["coverage_known"].any() and not degraded["eligible"].any()
        assert all(degraded[frame.name][59, 5] == GAP for frame in FRAMES)
    with np.load(folder / f"{dates[5]}.npz") as resumed:
        assert resumed["eligible"][0] and not resumed["roll"].any()
        assert resumed["1h@1m"][0].tolist() == [204, 204, 204, 204, 2, 0]
        assert resumed["1h@1m_end_ns"][0] == to_ns(dates[4]) + 3600 * SECOND
    masks = np.load(folder / f"{dates[1]}.horizons.npy")
    assert masks[-1, 0] & HorizonFlag.ROLL
    assert masks[-1, 0] & HorizonFlag.SESSION_CHANGE
    degraded_masks = np.load(folder / f"{dates[3]}.horizons.npy")
    assert degraded_masks[0, 0] & HorizonFlag.GAP
    last_masks = np.load(folder / f"{dates[-1]}.horizons.npy")
    assert (last_masks[-1] == HorizonFlag.END_OF_DATA).all()
    (folder / f"{dates[1]}.horizons.npy").write_bytes(b"damage")
    with pytest.raises(ValueError, match="Existing decision view differs"):
        view.build_view(source, output)


def test_build_distinguishes_missing_history_from_missing_selection(tmp_path, decision_source):
    source, dates, manifest = decision_source
    manifest_path = source / "manifest.json"
    manifest["partitions"] = [
        p for p in manifest["partitions"] if (p["trade_date"], p["symbol"]) != (dates[4], "GCJ1")
    ]
    manifest_path.write_text(json.dumps(manifest))
    output = tmp_path / "out"
    view.build_view(source, output)
    with np.load(output / "GC-2021-decisions" / f"{dates[5]}.npz") as resumed:
        assert not resumed["eligible"][0] and not resumed["roll"].any()
        assert resumed["1h@1m_end_ns"][0] == -1
        assert resumed["1h@1m"][59, 5] == WARMUP

    manifest["partitions"] = [
        p for p in manifest["partitions"] if (p["trade_date"], p["symbol"]) != (dates[5], "GCJ1")
    ]
    manifest_path.write_text(json.dumps(manifest))
    output = tmp_path / "failed"
    with pytest.raises(ValueError, match="Unclassified missing selected partition"):
        view.build_view(source, output)
    assert not (output / "GC-2021-decisions").exists()


def test_indicator_sidecar_warms_unselected_delivery_and_retries(tmp_path, decision_source):
    from backtest_runner.indicator_view import build_indicators

    source, dates, manifest = decision_source
    # Give each incoming phase sufficient pre-selection observations.
    for part in manifest["partitions"]:
        path = source / part["path"]
        records = np.load(path)
        template = records[0]
        expanded = np.repeat(
            records[:1], 1 + (records[-1]["ts_event"] - template["ts_event"]) // (10 * SECOND)
        )
        expanded["ts_event"] += np.arange(len(expanded)) * 10 * SECOND
        for k in ("open", "high", "low", "close"):
            expanded[k] += np.arange(len(expanded)) * (1 if part["symbol"] == "GCJ1" else -1)
        np.save(path, expanded)
        part["sha256"] = view.digest(path)
    (source / "manifest.json").write_text(json.dumps(manifest))
    out = tmp_path / "views"
    decisions = Path(view.build_view(source, out)["path"])
    built = build_indicators(source, decisions, out)
    assert build_indicators(source, decisions, out) == built
    folder = Path(built["path"])
    with np.load(folder / f"{dates[0]}.npz") as abstain:
        assert np.isnan(abstain["1m@1s"]).all()
    with np.load(folder / f"{dates[2]}.npz") as roll:
        assert np.isfinite(roll["1m@1s"][0]).all()
        assert 0 < roll["1m@1s"][0, 0] < 100
    with np.load(folder / f"{dates[3]}.npz") as gap:
        assert np.isnan(gap["1m@1s"]).all()
        assert not gap["eligible"].any()
    (folder / f"{dates[0]}.npz").write_bytes(b"damage")
    with pytest.raises(ValueError, match="Existing indicator view differs"):
        build_indicators(source, decisions, out)


def test_native_pivot_archive_includes_unselected_deliveries(tmp_path, decision_source):
    from backtest_runner.pivot_view import build_pivots

    source, dates, _ = decision_source
    out = tmp_path / "pivots"
    result = build_pivots(source, out)
    folder = Path(result["path"])
    meta = json.loads((folder / "manifest.json").read_text())
    assert meta["sessions"][dates[0]]["selected"] is None
    assert set(meta["sessions"][dates[0]]["files"]) == {"GCG1", "GCJ1"}
    assert meta["sessions"][dates[2]]["selected"]["symbol"] == "GCJ1"
    assert build_pivots(source, out) == result
    path = folder / dates[0] / "GCJ1.npz"
    with np.load(path) as data:
        assert len(data.files) == 12
        assert data["1m@1s.price_high"]["confirmed_ns"][0] == -1
    path.write_bytes(b"damage")
    with pytest.raises(ValueError, match="Existing pivot view differs"):
        build_pivots(source, out)


def test_feature_archive_checkpoint_resumes_and_rejects_corruption(tmp_path, decision_source):
    from backtest_runner.feature_archive import build_features, dataset_day, decision_features

    source, dates, _ = decision_source
    first = tmp_path / "whole"
    second = tmp_path / "retry"
    build_features([source], first)
    build_features([source], second, dates[1])
    built = build_features([source], second)
    assert built["sessions"] == 6
    for day in dates:
        a, b = (out / "GC" / day for out in (first, second))
        assert (a / "manifest.json").read_bytes() == (b / "manifest.json").read_bytes()
        ends, features = decision_features(b)
        assert all(len(v) == len(ends) for v in features.values())
        if day == dates[0]:
            assert np.isnan(features["1m@1s.rsi"]).all()
        assert not any("atr_price" in key for key in features)
    sealed = Path(built["dataset"])
    ends, result = dataset_day(sealed, dates[-1])
    assert len(result) == 40 and len(ends) == 3600
    invalid = tmp_path / "tick.json"
    invalid.write_text('{"format":"MBP-1"}')
    with pytest.raises(ValueError, match="native dataset"):
        dataset_day(invalid, dates[-1])
    bad = second / "GC" / dates[1] / "checkpoint.npz"
    bad.write_bytes(b"damaged")
    with pytest.raises(ValueError, match="checksum mismatch"):
        build_features([source], second)


def test_v5_joins_shards_with_checked_front_and_source(tmp_path, decision_source):
    from backtest_runner import feature_archive, indicator_view
    from backtest_runner.gc_roll import front_table

    source, dates, original = decision_source
    d0, d1 = dates[:2]
    mappings = view.open_job({}).mappings

    # Split a bounded edition into independently built session sources.
    def shard(day, previous):
        folder = tmp_path / day
        folder.mkdir()
        session = original["sessions"][day]
        parts = [dict(p, volume=2) for p in original["partitions"] if p["trade_date"] == day]
        edition = dict(
            product="GC",
            source="test",
            calendar_source="test",
            tick_size_fixed=1,
            multiplier=100,
            known_at="2020-01-01",
            first_ordinal=session["first_ordinal"],
            sessions={day: session["intervals"]},
            observed_delivery_months={},
            settlement="cash",
            deliveries={
                p["symbol"]: dict(
                    source="fixture",
                    listed=d0,
                    exclude_from="2021-02-01",
                    last_trade="2021-02-01",
                    delivery_month=p["delivery_month"],
                )
                for p in parts
            },
        )
        if previous:
            edition.update(
                previous_trade_date=previous,
                previous_close=original["sessions"][previous]["intervals"][-1][1],
            )
        sessions = {day: session}
        table = front_table(sessions, parts, mappings, edition=edition)
        (folder / "front-selection.json").write_text(json.dumps(table))
        for p in parts:
            (folder / p["path"]).hardlink_to(source / p["path"])
        manifest = dict(
            original,
            version=5,
            month=day,
            product="GC",
            reference=edition,
            sessions=sessions,
            partitions=parts,
            front_selection_sha256=view.digest(folder / "front-selection.json"),
        )
        (folder / "manifest.json").write_text(json.dumps(manifest))
        return folder

    a, b = shard(d0, None), shard(d1, d0)
    decisions = Path(view.build_view(b, tmp_path / "dec")["path"])
    indicators = Path(indicator_view.build_indicators(b, decisions, tmp_path / "ind")["path"])
    spec = json.loads((indicators / "manifest.json").read_text())
    assert spec["source_period"] == d1 and spec["period"] == indicator_view.PERIOD
    out = tmp_path / "combined"
    feature_archive.build_features([a], out)
    joined = feature_archive.build_features([a, b], out)
    meta = json.loads((out / "GC" / d1 / "manifest.json").read_text())
    assert meta["selection"]["selected"]["symbol"] == "GCG1"
    with pytest.raises(ValueError, match="Decision or horizon source"):
        feature_archive.dataset_day(Path(joined["dataset"]), d1, decisions=decisions)
    uninterrupted = feature_archive.build_features([a, b], tmp_path / "fresh")
    assert uninterrupted["head"] == joined["head"]
    path = b / "manifest.json"
    m = json.loads(path.read_text())
    m["reference"].update(previous_trade_date="2021-01-03", previous_close="2021-01-03T01:00Z")
    path.write_text(json.dumps(m))
    with pytest.raises(ValueError, match="preceding trade date"):
        feature_archive.build_features([a, b], out)
    pair = {day: original["sessions"][day] for day in (d0, d1)}
    prior_parts = json.loads((a / "manifest.json").read_text())["partitions"]
    bad_mapping = {**mappings, "GCG1": []}
    row = front_table(
        pair, prior_parts, mappings, edition=m["reference"], previous_mappings=bad_mapping
    )["sessions"][-1]
    assert row["selected"] is None and row["reason"] == "incomplete_prior_mapping"


def test_simulator_requires_matching_decisions_but_no_outcome_files(
    tmp_path, decision_source, monkeypatch
):
    from backtest_runner import bar_simulation as runner
    from backtest_runner.feature_archive import build_features
    from strategy_core.bar_simulator import Assumptions
    from strategy_core.market import PRODUCTS

    source, dates, manifest = decision_source
    for part in manifest["partitions"]:
        path = source / part["path"]
        rows = np.load(path)
        for field in ("open", "high", "low", "close"):
            rows[field] *= PRODUCTS["GC"].tick_size
        np.save(path, rows)
        part["sha256"] = view.digest(path)
    (source / "manifest.json").write_text(json.dumps(manifest))
    published = tmp_path / "gc-history-v4" / "GC-2021"
    published.parent.mkdir()
    published.symlink_to(source, target_is_directory=True)
    decisions = Path(view.build_view(source, tmp_path / "decision-views")["path"])
    seal = Path(build_features([source], tmp_path / "delivery-features-v1")["dataset"])
    monkeypatch.setattr(runner, "GC_2021_SEAL", seal.stem)
    monkeypatch.setattr(runner, "GC_2021_DECISIONS", view.digest(decisions / "manifest.json"))
    for path in decisions.glob("*.horizons.npy"):
        path.unlink()
    args = (
        tmp_path,
        tmp_path / "runs",
        date.fromisoformat(dates[0]),
        date.fromisoformat(dates[-1]),
        Assumptions(),
    )
    result = runner.simulate(*args)
    assert result["sessions"] == len(dates) and runner.simulate(*args, every_second=True) == result
    (decisions / (dates[-1] + ".npz")).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="Decision or feature source"):
        runner.simulate(*args)


def test_signal_window_matches_delivery_and_asof_clock(tmp_path, decision_source):
    from backtest_runner.feature_archive import build_features
    from backtest_runner.signal_chart import ChartArchive
    from strategy_core.market import PX

    source, days, _ = decision_source
    published = tmp_path / "gc-history-v4/GC-2021"
    published.parent.mkdir()
    published.symlink_to(source)
    build_features([source], tmp_path / "delivery-features-test")
    chart = ChartArchive(tmp_path)
    assert chart.catalog() == {"GC": days}
    timeline = chart.timeline("GC")
    assert [s["front"] for s in timeline["sessions"]] == [
        None,
        "GCG1",
        "GCJ1",
        "GCJ1",
        None,
        "GCJ1",
    ]
    session = timeline["sessions"][2]
    ((start, end),) = session["segments"]
    middle = chart.window("GC", "front", start, end, 10)
    assert middle["sessions"] == [dict(day=days[2], symbol="GCJ1", rows=360)]
    assert middle["t"] == list(range(start + 10, end + 1, 10))
    # Two prints in the session: buckets between them stay empty and are never carried.
    assert middle["c"][0] == middle["o"][0] == pytest.approx(202 / PX)
    assert middle["c"][1:-1] == [None] * 358 and middle["v"][0] == middle["v"][-1] == 1
    assert middle["quality"] == [0, *[1] * 358, 0]
    assert chart.selection("GC", days[2])["selection"]["reason"] == "roll"

    fine = chart.window("GC", "front", start + 2, start + 5, 1)
    assert fine["t"] == [start + 3, start + 4, start + 5] and fine["c"] == [None] * 3
    # First seconds use the actual previous session's completed middle and slow emissions.
    previous = to_ns(days[1]) // SECOND + 1800
    assert fine["frames"]["10m@10s"]["age"][0] == start + 3 - previous
    assert fine["frames"]["1h@1m"]["age"][0] == start + 3 - previous
    assert fine["frames"]["1m@1s"]["age"] == [0, 0, 0]
    assert set(fine["frames"]["1m@1s"]) >= {"rsi", "price_trend", "price_high_level", "atr"}

    # A day without a selected front shows nothing in front mode and any outright by name.
    ((first, _),) = timeline["sessions"][0]["segments"]
    assert chart.window("GC", "front", first, first + 60, 1)["t"] == []
    assert len(chart.window("GC", "GCG1", first, first + 60, 1)["t"]) == 60
    assert chart.window("GC", "../unknown", start, end, 10)["t"] == []
    with pytest.raises(ValueError, match="Choose a resolution"):
        chart.window("GC", "front", start, end, 7)
    with pytest.raises(ValueError, match="Zoom in"):
        chart.window("GC", "front", first, end, 1)

    ((degraded, _),) = timeline["sessions"][3]["segments"]
    blank = chart.window("GC", "GCJ1", degraded, degraded + 60, 1)
    assert set(blank["quality"]) == {2}
    assert all(set(frame["rsi"]) == {None} for frame in blank["frames"].values())

    (tmp_path / "delivery-features-test/GC" / days[2] / "GCJ1.npz").write_bytes(b"bad")
    with pytest.raises(ValueError, match="checksum mismatch"):
        chart.window("GC", "front", start, end, 10)


def test_signal_window_keeps_segments_apart_at_every_resolution(tmp_path, decision_source):
    from backtest_runner.feature_archive import build_features
    from backtest_runner.signal_chart import ChartArchive

    source, days, manifest = decision_source
    day, symbol = days[-1], "GCJ1"
    early_open = to_ns("2021-01-09")
    early_close = early_open + 23 * 3600 * SECOND
    late_open = to_ns(day)
    late_close = late_open + 20 * 3600 * SECOND
    info = manifest["sessions"][day]
    info.update(
        intervals=[[early_open, early_close], [late_open, late_close]],
        scheduled_seconds=43 * 3600,
        utc_conditions={"2021-01-09": "available", day: "available"},
    )
    part = next(
        p for p in manifest["partitions"] if (p["trade_date"], p["symbol"]) == (day, symbol)
    )
    path = source / part["path"]
    bars = np.load(path)
    early = bars[:1].copy()
    early["ts_event"] = early_open
    bars["ts_event"][0] += SECOND
    np.save(path, np.concatenate((early, bars)))
    part["sha256"] = view.digest(path)
    front = source / "front-selection.json"
    table = json.loads(front.read_text())
    table["sessions"][-1]["open_ns"] = early_open
    front.write_text(json.dumps(table))
    manifest["front_selection_sha256"] = view.digest(front)
    (source / "manifest.json").write_text(json.dumps(manifest))

    published = tmp_path / "gc-history-v4/GC-2021"
    published.parent.mkdir()
    published.symlink_to(source)
    build_features([source], tmp_path / "delivery-features-test")
    chart = ChartArchive(tmp_path)
    opened, closed = early_open // SECOND, late_close // SECOND
    gap = early_close // SECOND, late_open // SECOND
    assert chart.timeline("GC")["sessions"][-1]["segments"] == [[opened, gap[0]], [gap[1], closed]]
    whole = chart.window("GC", symbol, opened, closed, 60)
    expected = [*range(opened + 60, gap[0] + 1, 60), *range(gap[1] + 60, closed + 1, 60)]
    assert len(expected) == 2580 and whole["t"] == expected

    # Wider buckets merge the minute rows and still never span the closure.
    hours = chart.window("GC", symbol, opened, closed, 3600)
    assert hours["t"] == [
        *range(opened + 3600, gap[0] + 1, 3600),
        *range(gap[1] + 3600, closed + 1, 3600),
    ]
    # One print opens the early segment and two fall in the late segment's first hour.
    assert [v for v in hours["v"] if v is not None] == [1, 2]
    assert hours["v"].index(2) == hours["t"].index(gap[1] + 3600)
    assert hours["frames"]["1h@1m"]["rsi"] == whole["frames"]["1h@1m"]["rsi"][59::60]
    session = chart.window("GC", symbol, opened, closed, 86400)
    assert session["t"] == [closed] and session["v"] == [3]
    # A range ends at its last decision second at every resolution, even inside a session.
    assert chart.window("GC", symbol, opened, gap[1] + 7000, 3600)["t"][-1] == gap[1] + 7200
    assert chart.window("GC", symbol, opened, gap[1] + 7000, 300)["t"][-1] == gap[1] + 7200
    assert chart.window("GC", symbol, opened, gap[1], 86400)["t"] == []
    printed = [v for v in whole["c"] if v is not None]
    assert session["o"] == whole["o"][:1] and session["c"] == printed[-1:]

    across = chart.window("GC", symbol, gap[0] - 2, gap[1] + 3, 1)
    assert across["t"] == [gap[0] - 1, gap[0], gap[1] + 1, gap[1] + 2, gap[1] + 3]
    assert across["quality"] == [1, 1, 1, 0, 1]
    assert [v is None for v in across["c"]] == [True, True, True, False, True]


def test_signal_catalog_prefers_current_seals_and_rejects_conflicts(
    tmp_path, decision_source, monkeypatch
):
    from backtest_runner import feature_archive
    from backtest_runner.signal_chart import ChartArchive

    source, days, manifest = decision_source
    published = tmp_path / "gc-history-v4/GC-2021"
    published.parent.mkdir()
    published.symlink_to(source)
    older = feature_archive.schema()
    older["builders"]["backtest_runner.feature_archive"] = "0" * 64
    with monkeypatch.context() as patched:
        patched.setattr(feature_archive, "schema", lambda: older)
        previous = feature_archive.build_features([source], tmp_path / "delivery-features-older")
    root = tmp_path / "delivery-features-current"
    feature_archive.build_features([source], root, through=days[-3])
    current = feature_archive.build_features([source], root, through=days[-2])
    bundle = json.loads(Path(current["dataset"]).read_text())
    for day in ("2022-12-31", "2023-01-01", "2026-08-31", "2026-09-01"):
        bundle["days"][day] = bundle["days"][days[-2]]
    manifest_path = Path(current["dataset"]).parent / (
        feature_archive.fingerprint(bundle) + ".json"
    )
    manifest_path.write_text(json.dumps(bundle))

    chart = ChartArchive(tmp_path)
    assert chart.catalog() == {"GC": [*days, "2022-12-31"]}
    assert chart.session("GC", days[-2])[2].parent == Path(current["path"])
    assert chart.session("GC", days[-1])[2].parent == Path(previous["path"])

    manifest["note"] = "Synthetic conflict in source identity"
    (source / "manifest.json").write_text(json.dumps(manifest))
    feature_archive.build_features(
        [source], tmp_path / "delivery-features-conflict", through=days[0]
    )
    with pytest.raises(ValueError, match=f"Conflicting dataset seals for GC {days[0]}"):
        ChartArchive(tmp_path).catalog()
