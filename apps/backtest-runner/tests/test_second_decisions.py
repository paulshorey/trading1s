import numpy as np
import pytest
from backtest_runner.second_archive import roll_day
from backtest_runner.second_data import DecisionRows
from backtest_runner.second_study import forward_ticks
from strategy_core import second_features as core
from strategy_core.native_windows import LiveWindow
from strategy_core.state import export_state, import_state


def test_roll_is_announced_before_pre_session_and_committed_after_it():
    def session(first, second):
        choices = [
            {"symbol": name, "delivery": m, "reason": "eligible", "prior_volume": v}
            for name, m, v in [("A", "2021-12", first), ("B", "2022-02", second)]
        ]
        return dict(candidates=choices, selected=max(choices, key=lambda c: c["prior_volume"]))

    cutoffs = {"A": "2021-11-24", "B": "2022-01-24"}
    row = session(15, 10)
    assert roll_day(row, None, None, cutoffs, "2021-11-22") == ("A", None, "A", "active")
    assert roll_day(row, None, None, cutoffs, "2021-11-24") == ("A", "B", "A", "pre_roll")
    assert roll_day(row, "A", None, cutoffs, "2021-11-24") == ("A", "B", "A", "pre_roll")
    assert roll_day(row, "A", "B", cutoffs, "2021-11-26") == ("B", None, "B", "post_roll")
    assert roll_day(session(5, 10), "A", None, cutoffs, "2021-11-22")[-1] == "pre_roll"
    assert roll_day(dict(selected=None), "A", None, cutoffs, None)[2:] == (None, "abstain")
    missing = dict(selected=None)
    assert roll_day(missing, "A", "B", cutoffs, "2021-11-26") == ("A", None, None, "abstain")
    incoming = row["candidates"][1]
    evidence = dict(selected=incoming, candidates=[incoming])
    assert roll_day(evidence, "A", None, cutoffs, "2021-11-29") == ("A", "B", None, "pre_roll")
    assert roll_day(evidence, "A", "B", cutoffs, "2021-11-30") == ("B", None, "B", "post_roll")


def test_readiness_and_label_interval():
    n = 9
    raw = np.ones((n, 6), np.int64)
    raw[:, 3] = np.arange(n)
    rows = DecisionRows(
        np.arange(n),
        raw,
        dict(short=np.ones(n), long=np.full(n, np.nan)),
        {},
        np.array([True] * 5 + [False] + [True] * 3),
    )
    assert rows.ready(["short"]).sum() == 8 and not rows.ready(["long", "short"]).any()
    result = forward_ticks(rows, 3, 1)
    np.testing.assert_equal(result, [3, 3, np.nan, np.nan, np.nan, np.nan, np.nan, np.nan, np.nan])


def test_hour_window_and_phase_features_restart():
    rng = np.random.default_rng(1234)
    n = 61000
    close = (1000 + rng.integers(-50, 51, n)).astype(np.int64)
    rows = np.column_stack(
        (close, close + 2, close - 2, close, np.ones(n, np.int64), np.zeros(n, np.int64))
    )
    rows[::89, :5] = 0
    ends = np.arange(1, n + 1, dtype=np.int64) * 10**9
    # Scheduled ordinals stay consecutive through a UTC closure.
    ends[n // 2 :] += 3 * 86400 * 10**9
    bulk = core.Delivery(1)
    expected, bars = bulk.advance(rows, ends, 57)
    assert np.isfinite(expected["rsi_60"][-1])
    live = LiveWindow(1)
    live.width = 3600
    live.last_gap = -3600
    for i, row in enumerate(rows):
        result = live.update(i + 57, row)
        if i % 997 == 0 or i == n - 1:
            np.testing.assert_equal(bars[60][i], result)
    partial = core.Delivery(1)
    partial.advance(rows[:-7], ends[:-7], 57)
    copy = core.Delivery(1)
    import_state(copy, export_state(partial))
    for i in range(n - 7, n):
        values, _ = copy.advance(rows[i : i + 1], ends[i : i + 1], i + 57)
        for k in expected:
            np.testing.assert_equal(values[k][0], expected[k][i], err_msg=k)
    assert set(expected) == set(core.inventory())
    with pytest.raises(ValueError, match="consecutive"):
        copy.advance(rows[-1:], ends[-1:], 123)


def test_gap_empty_and_scaling():
    n = 5200
    x = np.arange(n, dtype=np.int64) % 19 + 100
    rows = np.column_stack((x, x + 1, x - 2, x, np.ones(n, np.int64), np.zeros(n, np.int64)))
    rows[2800, 5] = 1
    rows[3600:4000, :] = 0
    ends = np.arange(n) * 10**9
    a, windows = core.Delivery(1).advance(rows, ends, 1)
    scaled = rows.copy()
    scaled[:, :4] *= 3
    scaled[:, 4] *= 4
    b, _ = core.Delivery(3).advance(scaled, ends, 1)
    for k in a:
        np.testing.assert_allclose(a[k], b[k], atol=1e-10, err_msg=k)
    assert windows[1][2800, 5] == core.GAP
    assert windows[1][3999, 5] == core.EMPTY
    assert np.isnan(a["mom_60"][-1])


def test_current_open_requires_known_coverage_to_the_first_print_through_restart():
    stream = core.Delivery(1)
    n = 140
    close = np.arange(n, dtype=np.int64) + 1_000
    raw = np.column_stack((close, close, close, close, np.ones(n, int), np.zeros(n, int)))
    clock = np.arange(1, n + 1) * 10**9
    for i in range(2):
        history = raw.copy()
        history[:, :4] += i * 200
        stream.advance(history, clock + i * 86400 * 10**9, 1 + i * n)
        stream.close_session(history[:, 4].sum(), covered=True)
    before = export_state(stream)
    covered, _ = stream.advance(raw, clock + 2 * 86400 * 10**9, 1 + 2 * n)
    assert np.isfinite(covered["from_open"][-1])

    interrupted = core.Delivery(1)
    import_state(interrupted, before)
    partial = raw.copy()
    partial[0, 5] = 1  # A degraded print cannot establish the session's open.
    clock += 2 * 86400 * 10**9
    interrupted.advance(partial[:1], clock[:1], 1 + 2 * n)
    resumed = core.Delivery(1)
    import_state(resumed, export_state(interrupted))
    incomplete, _ = resumed.advance(partial[1:], clock[1:], 2 + 2 * n)
    assert np.isfinite(incomplete["prev_high"][-1])
    assert np.isnan(incomplete["from_open"]).all()


def test_pivot_comparisons_require_a_valid_candle_after_a_gap():
    indices = np.arange(2_500)
    gap = 2_200
    close = (1_000 + 100 * np.sin(indices / 32)).astype(np.int64)
    raw = np.column_stack(
        (close, close, close, close, np.ones(len(indices), int), np.zeros(len(indices), int))
    )
    raw[gap, 5] = 1
    values, candles = core.Delivery(1).advance(raw, (indices + 1) * 10**9, 1)
    assert (candles[1][gap : gap + 60, 5] == core.GAP).all()
    for name in ("close_above_high_1", "close_below_low_1"):
        assert np.isfinite(values[name][gap - 1])
        assert np.isnan(values[name][gap : gap + 60]).all()


def test_same_rows_in_chart_study_replay_and_peer_blackout(tmp_path):
    import json

    from backtest_runner.feature_archive import fingerprint
    from backtest_runner.second_archive import FORMAT
    from backtest_runner.second_data import Dataset
    from backtest_runner.second_study import run
    from backtest_runner.session_pilot import digest

    pins = {}
    for product, status in (("ZN", "pre_roll"), ("GC", "active")):
        root = tmp_path / product
        (root / "example").mkdir(parents=True)
        raw = np.ones((12, 6), np.int64)
        raw[:, 0:4] = np.arange(12)[:, None] + 100
        raw[:, 5] = 0
        file = root / "example" / "rows.npz"
        np.savez(file, raw=raw, mom_60=np.arange(12, dtype=float))
        day = "2021-11-23"
        meta = dict(
            day=day,
            id="example",
            rows_sha=digest(file),
            segments=[[0, 12 * 10**9]],
            first=1,
            symbol=product + "Z1",
            delivery="2021-12",
            status=status,
            reason="roll" if status == "pre_roll" else "retain",
            previous=None,
            pending=None,
            first_other_opens={},
            tick=1,
        )
        seal = dict(
            format=FORMAT,
            product=product,
            days={day: meta},
            features={"mom_60": {}, "peer_ZN_mom_60": {}},
        )
        pin = fingerprint(seal)
        (root / (pin + ".json")).write_text(json.dumps(seal))
        pins[product] = pin
    dataset = Dataset(tmp_path, "GC", pins)
    record = dataset.day(day, ["mom_60", "peer_ZN_mom_60"])
    assert record.ready(["mom_60"]).all()
    assert not record.ready(["peer_ZN_mom_60"]).any()
    block = dataset.window(0, 12, 1, ["mom_60"])["blocks"][0]
    assert block["reason"] == "retain"
    np.testing.assert_equal(block["columns"]["mom_60"], record.values["mom_60"])
    spec = dict(
        product="GC",
        pins=pins,
        condition="mom_60 >= 2",
        inputs=["mom_60"],
        start=day,
        end=day,
        horizon_seconds=2,
        sample_seconds=1,
        round_trip_ticks=1,
    )
    config = tmp_path / "spec.json"
    config.write_text(json.dumps(spec))
    study = run(tmp_path, config, tmp_path / "runs", replay=False)
    replay = run(tmp_path, config, tmp_path / "runs", replay=True)
    assert json.loads(study.read_text())["counts"]["examples"] == 8
    trades = [json.loads(s) for s in (replay.parent / "trades.jsonl").read_text().splitlines()]
    assert trades[0]["decision_ns"] == block["t"][2] * 10**9
    assert trades[0]["net_ticks"] == 1
    assert run(tmp_path, config, tmp_path / "runs", replay=True) == replay


def test_session_warmup_uses_prior_checkpoint_for_incoming_contract(tmp_path):
    from backtest_runner.second_data import Dataset, calendar_edition
    from backtest_runner.session_pilot import digest

    ds = Dataset.__new__(Dataset)
    ds.root, ds.product = tmp_path, "GC"
    old = tmp_path / "GC" / "before"
    old.mkdir(parents=True)
    state = old / "state.npz"
    np.savez(state, **{"2022-02/volumes": np.ones(17), "2022-02/daily_bars": np.ones((5, 4))})
    prior = dict(
        id="before", tick=1, delivery="2021-12", warmed=["2022-02"], state_sha=digest(state)
    )
    today = dict(id="after", tick=1, delivery="2022-02")
    ds.spec = dict(edition=calendar_edition(), days={"2021-11-23": prior, "2021-11-24": today})
    expected = ds.session_warmup("2021-11-24", ["volume_prior_20", "mom_d20", "rsi_15"])
    assert expected["volume_prior_20"] == dict(
        available=17, required=20, earliest="2021-11-30", history_from="2021-10-27"
    )
    assert expected["mom_d20"]["available"] == 5 and "rsi_15" not in expected
    assert ds.session_warmup("2021-11-23", ["mom_d1"])["mom_d1"]["available"] == 0
    today["tick"] = 2
    assert ds.session_warmup("2021-11-24", ["volume_prior_20"])["volume_prior_20"]["available"] == 0


def test_pivots_sidecar_reader_route_and_backward_compatibility(tmp_path):
    import json

    from backtest_runner import second_data
    from backtest_runner.feature_archive import fingerprint
    from backtest_runner.second_archive import FORMAT
    from backtest_runner.session_pilot import digest
    from strategy_core.market import SECOND
    from strategy_core.native_pivots import RECORD

    day = "2021-11-23"
    base_s = 1_637_600_000

    # 1) Legacy dataset without pivots.npz / pivots_sha must return available=False, pivots=[].
    legacy_root = tmp_path / "legacy"
    folder = legacy_root / "GC" / "d1"
    folder.mkdir(parents=True)
    raw = np.ones((20, 6), np.int64)
    raw[:, 5] = 0
    rows_path = folder / "rows.npz"
    np.savez(rows_path, raw=raw, mom_60=np.linspace(-1.0, 1.0, 20))
    legacy_meta = dict(
        day=day,
        id="d1",
        rows_sha=digest(rows_path),
        segments=[[base_s * SECOND, (base_s + 20) * SECOND]],
        first=1,
        symbol="GCZ1",
        delivery="2021-12",
        status="active",
        reason="retain",
        previous=None,
        pending=None,
        first_other_opens={},
        tick=1,
    )
    legacy_seal = dict(
        format=FORMAT, product="GC", days={day: legacy_meta}, features={"mom_60": {}}
    )
    legacy_pin = fingerprint(legacy_seal)
    (legacy_root / "GC" / (legacy_pin + ".json")).write_text(json.dumps(legacy_seal))
    (legacy_root / "GC" / "current").write_text(legacy_pin)

    legacy_resp = second_data.route(
        "pivots",
        {
            "product": ["GC"],
            "start": [str(base_s)],
            "end": [str(base_s + 20)],
            "frame": ["15"],
            "series": ["price"],
        },
        root=legacy_root,
    )
    assert legacy_resp["available"] is False
    assert legacy_resp["pivots"] == []
    assert legacy_resp["total"] == 0
    assert legacy_resp["truncated"] is False

    # Also verify causal sequence conditions work through Dataset.window(where=...).
    win = second_data.Dataset(legacy_root, "GC", {"GC": legacy_pin}).window(
        base_s, base_s + 20, 1, ["mom_60"], where="crossed_above(mom_60, 0)"
    )
    assert win["condition"] == "crossed_above(mom_60, 0)"
    assert sum(1 for x in win["blocks"][0]["match"] if x == 1.0) == 1

    # 2) Modern dataset with pivots.npz and pivots_sha verified on read.
    modern_root = tmp_path / "modern"
    mfolder = modern_root / "GC" / "d1"
    mfolder.mkdir(parents=True)
    mrows = mfolder / "rows.npz"
    np.savez(mrows, raw=raw, mom_60=np.linspace(-1.0, 1.0, 20))
    price_highs = np.array(
        [
            (
                (base_s + 6) * SECOND,
                (base_s + 4) * SECOND,
                (base_s + 6) * SECOND,
                1810.5,
                2.5,
                2,
            ),
            (
                (base_s + 16) * SECOND,
                (base_s + 14) * SECOND,
                (base_s + 16) * SECOND,
                1815.0,
                2.8,
                1,
            ),
        ],
        dtype=RECORD,
    )
    price_lows = np.array(
        [
            (
                (base_s + 11) * SECOND,
                (base_s + 9) * SECOND,
                (base_s + 11) * SECOND,
                1802.0,
                2.4,
                -1,
            ),
        ],
        dtype=RECORD,
    )
    rsi_lows = np.array(
        [
            (
                (base_s + 12) * SECOND,
                (base_s + 10) * SECOND,
                (base_s + 12) * SECOND,
                34.25,
                4.0,
                1,
            ),
        ],
        dtype=RECORD,
    )
    pivots_path = mfolder / "pivots.npz"
    np.savez_compressed(
        pivots_path,
        price_high_15=price_highs,
        price_low_15=price_lows,
        rsi_high_15=np.empty(0, dtype=RECORD),
        rsi_low_15=rsi_lows,
    )
    modern_meta = dict(legacy_meta, rows_sha=digest(mrows), pivots_sha=digest(pivots_path))
    modern_seal = dict(
        format=FORMAT, product="GC", days={day: modern_meta}, features={"mom_60": {}}
    )
    modern_pin = fingerprint(modern_seal)
    (modern_root / "GC" / (modern_pin + ".json")).write_text(json.dumps(modern_seal))
    (modern_root / "GC" / "current").write_text(modern_pin)

    # Full window returns all 3 price pivots sorted chronologically by confirmed_t.
    resp = second_data.route(
        "pivots",
        {
            "product": ["GC"],
            "start": [str(base_s)],
            "end": [str(base_s + 20)],
            "frame": ["15"],
            "series": ["price"],
            "pins": [json.dumps({"GC": modern_pin})],
        },
        root=modern_root,
    )
    assert resp["available"] is True
    assert resp["total"] == 3 and resp["truncated"] is False
    assert [p["side"] for p in resp["pivots"]] == ["high", "low", "high"]
    assert [p["confirmed_t"] for p in resp["pivots"]] == [base_s + 6, base_s + 11, base_s + 16]
    assert [p["classification"] for p in resp["pivots"]] == [None, -1, 1]
    assert resp["pivots"][0]["level"] == pytest.approx(1810.5)

    # Narrow window excludes pivots confirmed after end (strictly causal).
    narrow = second_data.Dataset(modern_root, "GC", {"GC": modern_pin}).pivots(
        base_s, base_s + 12, frame=15, series="price"
    )
    assert [p["confirmed_t"] for p in narrow["pivots"]] == [base_s + 6, base_s + 11]

    # Left-open (start, end] consistency: splitting exactly at a confirmation partitions cleanly
    # with zero duplicates, including a confirmation at the final second of the clearing date.
    close_high = np.array(
        [
            (
                (base_s + 20) * SECOND,
                (base_s + 18) * SECOND,
                (base_s + 20) * SECOND,
                1818.0,
                2.9,
                1,
            ),
        ],
        dtype=RECORD,
    )
    all_highs = np.concatenate([price_highs, close_high])
    np.savez_compressed(
        pivots_path,
        price_high_15=all_highs,
        price_low_15=price_lows,
        rsi_high_15=np.empty(0, dtype=RECORD),
        rsi_low_15=rsi_lows,
    )
    modern_meta_close = dict(legacy_meta, rows_sha=digest(mrows), pivots_sha=digest(pivots_path))
    modern_seal_close = dict(
        format=FORMAT, product="GC", days={day: modern_meta_close}, features={"mom_60": {}}
    )
    modern_pin_close = fingerprint(modern_seal_close)
    (modern_root / "GC" / (modern_pin_close + ".json")).write_text(json.dumps(modern_seal_close))
    ds_close = second_data.Dataset(modern_root, "GC", {"GC": modern_pin_close})
    full_close = ds_close.pivots(base_s, base_s + 25, frame=15, series="price")
    assert [p["confirmed_t"] for p in full_close["pivots"]] == [
        base_s + 6,
        base_s + 11,
        base_s + 16,
        base_s + 20,
    ]
    for split_t in (base_s + 11, base_s + 20):
        left = ds_close.pivots(base_s, split_t, frame=15, series="price")
        right = ds_close.pivots(split_t, base_s + 25, frame=15, series="price")
        assert left["pivots"] + right["pivots"] == full_close["pivots"]
        assert left["total"] + right["total"] == full_close["total"]
    # Restore original pivots_path for the pin checks below.
    np.savez_compressed(
        pivots_path,
        price_high_15=price_highs,
        price_low_15=price_lows,
        rsi_high_15=np.empty(0, dtype=RECORD),
        rsi_low_15=rsi_lows,
    )
    second_data._verified.cache_clear()

    # Limit truncates cleanly and reports total + truncated=True (including limit=1).
    limited = second_data.Dataset(modern_root, "GC", {"GC": modern_pin}).pivots(
        base_s, base_s + 20, frame=15, series="price", limit=2
    )
    assert len(limited["pivots"]) == 2 and limited["total"] == 3 and limited["truncated"] is True
    limited1 = second_data.Dataset(modern_root, "GC", {"GC": modern_pin}).pivots(
        base_s, base_s + 20, frame=15, series="price", limit=1
    )
    assert (
        len(limited1["pivots"]) == 1
        and limited1["pivots"][0]["confirmed_t"] == base_s + 6
        and limited1["total"] == 3
        and limited1["truncated"] is True
    )

    # RSI series returns RSI pivots.
    rsi_resp = second_data.route(
        "pivots",
        {
            "product": ["GC"],
            "start": [str(base_s)],
            "end": [str(base_s + 20)],
            "frame": ["15"],
            "series": ["rsi"],
        },
        root=modern_root,
    )
    assert rsi_resp["available"] is True and rsi_resp["total"] == 1
    assert rsi_resp["pivots"][0]["side"] == "low"
    assert rsi_resp["pivots"][0]["level"] == pytest.approx(34.25)

    # Invalid parameters raise ValueError.
    ds = second_data.Dataset(modern_root, "GC", {"GC": modern_pin})
    with pytest.raises(ValueError, match="frame"):
        ds.pivots(base_s, base_s + 20, frame=5)
    with pytest.raises(ValueError, match="series"):
        ds.pivots(base_s, base_s + 20, frame=15, series="volume")
    with pytest.raises(ValueError, match="range"):
        ds.pivots(base_s + 20, base_s, frame=15)

    # Tampering with pivots.npz fails checksum verification.
    valid_pivots_bytes = pivots_path.read_bytes()
    pivots_path.write_bytes(b"corrupted")
    second_data._verified.cache_clear()
    with pytest.raises(ValueError, match="Modified decision rows"):
        ds.pivots(base_s, base_s + 20, frame=15, series="price")
    pivots_path.write_bytes(valid_pivots_bytes)
    second_data._verified.cache_clear()

    # Missing requested array key inside checksummed pivots.npz fails closed (never silent empty).
    incomplete_path = mfolder / "pivots.npz"
    np.savez_compressed(incomplete_path, price_high_15=price_highs)
    inc_meta = dict(legacy_meta, rows_sha=digest(mrows), pivots_sha=digest(incomplete_path))
    inc_seal = dict(format=FORMAT, product="GC", days={day: inc_meta}, features={"mom_60": {}})
    inc_pin = fingerprint(inc_seal)
    (modern_root / "GC" / (inc_pin + ".json")).write_text(json.dumps(inc_seal))
    second_data._verified.cache_clear()
    with pytest.raises(ValueError, match="Missing pivot records"):
        second_data.Dataset(modern_root, "GC", {"GC": inc_pin}).pivots(
            base_s, base_s + 20, frame=15, series="price"
        )
    pivots_path.write_bytes(valid_pivots_bytes)
    second_data._verified.cache_clear()

    # Abstain day (symbol=None) with pivots_sha still verifies pivots.npz existence and schema.
    abstain_root = tmp_path / "abstain_pivots"
    afolder = abstain_root / "GC" / "d_abstain"
    afolder.mkdir(parents=True)
    apivots = afolder / "pivots.npz"
    np.savez_compressed(
        apivots,
        price_high_15=np.empty(0, dtype=RECORD),
        price_low_15=np.empty(0, dtype=RECORD),
    )
    abstain_bytes = apivots.read_bytes()
    abstain_meta = dict(
        legacy_meta,
        id="d_abstain",
        symbol=None,
        delivery=None,
        status="abstain",
        pivots_sha=digest(apivots),
    )
    abstain_seal = dict(
        format=FORMAT, product="GC", days={day: abstain_meta}, features={"mom_60": {}}
    )
    abstain_pin = fingerprint(abstain_seal)
    (abstain_root / "GC" / (abstain_pin + ".json")).write_text(json.dumps(abstain_seal))
    ds_abstain = second_data.Dataset(abstain_root, "GC", {"GC": abstain_pin})
    apivots.unlink()
    with pytest.raises(ValueError, match="Missing decision pivots"):
        ds_abstain.pivots(base_s, base_s + 20, frame=15, series="price")
    apivots.write_bytes(abstain_bytes)
    second_data._verified.cache_clear()
    ok_abstain = ds_abstain.pivots(base_s, base_s + 20, frame=15, series="price")
    assert ok_abstain["available"] is True and ok_abstain["pivots"] == []

    # Two-day query with limit=1 returns earliest event from day 1 while counting day 2 in total.
    d2_folder = modern_root / "GC" / "d2"
    d2_folder.mkdir(parents=True)
    d2_start = base_s + 86400
    d2_pivots = d2_folder / "pivots.npz"
    d2_highs = np.array(
        [
            (
                (d2_start + 5) * SECOND,
                (d2_start + 3) * SECOND,
                (d2_start + 5) * SECOND,
                1820.0,
                2.5,
                1,
            )
        ],
        dtype=RECORD,
    )
    np.savez_compressed(d2_pivots, price_high_15=d2_highs, price_low_15=np.empty(0, dtype=RECORD))
    d2_meta = dict(
        modern_meta,
        day="2021-11-24",
        id="d2",
        segments=[[d2_start * SECOND, (d2_start + 20) * SECOND]],
        pivots_sha=digest(d2_pivots),
    )
    two_day_seal = dict(
        format=FORMAT,
        product="GC",
        days={day: modern_meta, "2021-11-24": d2_meta},
        features={"mom_60": {}},
    )
    two_day_pin = fingerprint(two_day_seal)
    (modern_root / "GC" / (two_day_pin + ".json")).write_text(json.dumps(two_day_seal))
    two_day_res = second_data.Dataset(modern_root, "GC", {"GC": two_day_pin}).pivots(
        base_s, d2_start + 20, frame=15, series="price", limit=1
    )
    assert len(two_day_res["pivots"]) == 1
    assert two_day_res["pivots"][0]["confirmed_t"] == base_s + 6
    assert two_day_res["total"] == 4 and two_day_res["truncated"] is True


def test_second_archive_build_writes_and_verifies_pivots_sidecar(tmp_path, monkeypatch):
    import json

    from backtest_runner import second_archive, second_data
    from strategy_core.market import SECOND

    day = "2021-11-23"
    n = 3200
    base_s = 1_637_600_000
    t = np.arange(n, dtype=np.float64)
    close = np.rint(1800 * 10**9 + (15 * 10**9) * np.sin(t / 45.0)).astype(np.int64)
    raw = np.column_stack(
        (
            close,
            close + 2 * 10**8,
            close - 2 * 10**8,
            close,
            np.full(n, 5, np.int64),
            np.zeros(n, np.int64),
        )
    )
    ids = np.ones(n, np.int64)

    source_dir = tmp_path / "src"
    source_dir.mkdir()
    (source_dir / "manifest.json").write_text('{"synthetic": true}\n')

    manifest = {
        "sessions": {
            day: {
                "intervals": [[base_s * SECOND, (base_s + n) * SECOND]],
                "scheduled_seconds": n,
                "first_ordinal": 1,
                "utc_conditions": {},
            }
        }
    }
    front = {
        "product": "GC",
        "delivery_evidence": {"2021-12": True},
        "sessions": [
            {
                "trade_date": day,
                "reason": "retain",
                "candidates": [
                    {
                        "symbol": "GCZ1",
                        "delivery": "2021-12",
                        "reason": "eligible",
                        "prior_volume": 1000,
                    }
                ],
                "selected": {
                    "symbol": "GCZ1",
                    "delivery": "2021-12",
                    "reason": "eligible",
                    "prior_volume": 1000,
                },
            }
        ],
    }
    parts = {(day, "GCZ1"): {"symbol": "GCZ1", "delivery_month": "2021-12"}}

    monkeypatch.setattr(second_archive, "verified_source", lambda _: (manifest, front, parts, {}))
    monkeypatch.setattr(second_archive, "checked_segments", lambda _p, _s: None)
    monkeypatch.setattr(second_archive, "native_seconds", lambda *_a, **_k: (raw, ids))

    dest = tmp_path / "store"
    target = second_archive.build([source_dir], destination=dest)
    built = json.loads(target.read_text())
    day_meta = built["days"][day]
    assert "pivots_sha" in day_meta
    part_dir = dest / "GC" / day_meta["id"]
    assert (part_dir / "pivots.npz").is_file()

    # Dataset.pivots reads the built sidecar cleanly.
    pins = second_data.revisions(dest)
    res = second_data.Dataset(dest, "GC", pins).pivots(base_s, base_s + n, frame=1, series="price")
    assert res["available"] is True
    assert res["total"] >= 2

    # Second build hits cache and verifies pivots_sha.
    assert second_archive.build([source_dir], destination=dest) == target

    # Corrupting pivots.npz is caught on cached build verification.
    valid_pivots = (part_dir / "pivots.npz").read_bytes()
    valid_day_json = (part_dir / "day.json").read_text()
    current_before = (dest / "GC" / "current").read_text()
    (part_dir / "pivots.npz").write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="Corrupt decision partition"):
        second_archive.build([source_dir], destination=dest)
    assert (dest / "GC" / "current").read_text() == current_before

    # Stripping pivots_sha from a current-builder cache folder's day.json must NOT bypass checks.
    stripped = json.loads(valid_day_json)
    stripped.pop("pivots_sha")
    (part_dir / "day.json").write_text(json.dumps(stripped))
    with pytest.raises(ValueError, match="Corrupt decision partition"):
        second_archive.build([source_dir], destination=dest)
    assert (dest / "GC" / "current").read_text() == current_before

    # Restoring valid evidence allows the cached retry to succeed.
    (part_dir / "pivots.npz").write_bytes(valid_pivots)
    (part_dir / "day.json").write_text(valid_day_json)
    assert second_archive.build([source_dir], destination=dest) == target


def test_temporal_conditions_agree_across_find_and_study_and_respect_session_boundaries(tmp_path):
    import json

    from backtest_runner import second_data, second_find, second_study
    from backtest_runner.feature_archive import fingerprint
    from backtest_runner.second_archive import FORMAT
    from backtest_runner.session_pilot import digest
    from strategy_core.market import PX, SECOND

    root = tmp_path / "seconds"
    tick = int(0.1 * PX)
    base_s = 1_637_600_000
    days = {}

    def add_day(day, segments, x_vals, status, delivery, first_ord):
        folder = root / "GC" / day
        folder.mkdir(parents=True)
        n = len(x_vals)
        raw = np.zeros((n, 6), np.int64)
        raw[:, :4] = 1800 * PX
        raw[:, 4] = 5
        raw[:, 5] = 0
        path = folder / "rows.npz"
        np.savez(path, raw=raw, x=np.asarray(x_vals, dtype=np.float64))
        days[day] = dict(
            day=day,
            id=day,
            rows_sha=digest(path),
            segments=[[a * SECOND, b * SECOND] for a, b in segments],
            first=first_ord,
            symbol="GCZ1" if delivery == "2021-12" else "GCG2",
            delivery=delivery,
            status=status,
            reason="retain",
            previous=None,
            pending=None,
            first_other_opens={},
            tick=tick,
            warmed=[],
        )

    # Day 1 (split session: two 5s segments with a 60s closure in between):
    # Indices 0..4 in seg1, 5..9 in seg2. Covers [0, nan], [1, nan], [1, 0], [0, 0]
    # and a cross-closure transition 1 -> 0 across indices 4 -> 5.
    add_day(
        "2021-11-22",
        [(base_s, base_s + 5), (base_s + 65, base_s + 70)],
        [0.0, np.nan, 1.0, np.nan, 1.0, 0.0, 0.0, 1.0, 0.0, 0.0],
        "active",
        "2021-12",
        1,
    )
    # Day 2 (consecutive clearing date of same delivery): starts with [0.0, 0.0, 1.0, 0.0].
    # History resets at the clearing-date boundary, so idx 0 is undefined for window=1.
    add_day(
        "2021-11-23",
        [(base_s + 86400, base_s + 86404)],
        [0.0, 0.0, 1.0, 0.0],
        "active",
        "2021-12",
        11,
    )
    # Day 3 (pre_roll exclusion day) & Day 4 (incoming delivery active day):
    add_day(
        "2021-11-24",
        [(base_s + 172800, base_s + 172804)],
        [1.0, 1.0, 1.0, 1.0],
        "pre_roll",
        "2021-12",
        15,
    )
    add_day(
        "2021-11-25",
        [(base_s + 259200, base_s + 259204)],
        [0.0, 0.0, 0.0, 0.0],
        "active",
        "2022-02",
        19,
    )

    seal = dict(
        format=FORMAT,
        product="GC",
        edition=second_data.calendar_edition(),
        days=days,
        features={"x": dict(unit="ratio", description="test x", readiness="finite")},
    )
    pin = fingerprint(seal)
    (root / "GC" / (pin + ".json")).write_text(json.dumps(seal))
    (root / "GC" / "current").write_text(pin)

    cond = "was_true(x > 0, 1)"
    found = second_find.find_condition(root, "GC", cond, pins={"GC": pin})
    spec_path = tmp_path / "strategy.json"
    spec_path.write_text(
        json.dumps(
            dict(
                product="GC",
                pins={"GC": pin},
                start="2021-11-22",
                end="2021-11-25",
                condition=cond,
                inputs=["x"],
                horizon_seconds=1,
            )
        )
    )
    strategy = second_study.Strategy(root, spec_path)

    total_ready = 0
    total_signal = 0
    day_results = {}
    for day in ("2021-11-22", "2021-11-23", "2021-11-24", "2021-11-25"):
        _, ready, _, signal = strategy.decisions(day)
        day_results[day] = (ready.tolist(), signal.tolist())
        total_ready += int(ready.sum())
        total_signal += int(signal.sum())

    # Exact agreement between Find and Strategy on both defined/ready and matched counts.
    assert found["defined_seconds"] == total_ready
    assert found["matched_seconds"] == total_signal

    # Day 1: [0, nan, 1, nan, 1, 0, 0, 1, 0, 0] with window=1:
    # idx 0 (t<1): not ready; idx 1 ([0,nan]): not ready; idx 2 ([nan,1]): not ready;
    # idx 3 ([1,nan]): not ready; idx 4 ([nan,1]): not ready;
    # idx 5 ([1,0] across split-session closure): ready & MATCH;
    # idx 6 ([0,0]): ready & miss; idx 7 ([0,1]): ready & MATCH;
    # idx 8 ([1,0]): ready & MATCH; idx 9 ([0,0]): ready & miss.
    assert day_results["2021-11-22"] == (
        [False, False, False, False, False, True, True, True, True, True],
        [False, False, False, False, False, True, False, True, True, False],
    )
    # Day 2: clearing-date boundary resets history -> idx 0 not ready even though same delivery.
    assert day_results["2021-11-23"] == (
        [False, True, True, True],
        [False, False, True, True],
    )
    # Day 3 (pre_roll): ineligible.
    assert day_results["2021-11-24"] == ([False] * 4, [False] * 4)
    # Day 4 (post-roll new delivery): idx 0 not ready, idx 1..3 ready & miss.
    assert day_results["2021-11-25"] == (
        [False, True, True, True],
        [False, False, False, False],
    )
