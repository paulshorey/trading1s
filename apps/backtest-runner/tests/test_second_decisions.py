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
    assert roll_day(row, "A", None, cutoffs, "2021-11-24") == ("A", "B", "A", "pre_roll")
    assert roll_day(row, "A", "B", cutoffs, "2021-11-26") == ("B", None, "B", "post_roll")
    assert roll_day(session(5, 10), "A", None, cutoffs, "2021-11-22")[-1] == "pre_roll"
    assert roll_day(dict(selected=None), "A", None, cutoffs, None)[2:] == (None, "abstain")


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
