import numpy as np
from strategy_core import decision_structure as ds
from strategy_core import structure_policy
from strategy_core.delivery_features import FEATURES
from strategy_core.market import MINUTE, PX, SECOND
from strategy_core.native_pivots import RECORD
from strategy_core.timeframes import FAST


def test_latch_recovery_needs_a_new_pair_and_unknown_coverage_resets():
    ends = np.arange(1, 13, dtype="i8")
    known = ends != 8
    observed = ends != 4
    direction = np.array([1, 1, 1, 1, 0, 1, 1, 1, 1, 1, -1, -1.0])
    breach = np.array([0, 1, 0, np.nan, np.nan, 0, 0, 0, 0, 0, 1, 0])
    high = np.array([1, 1, 1, 1, 5, 5, 5, 5, 9, 9, 9, 9])
    low = np.array([1, 1, 1, 1, 1, 1, 7, 7, 7, 10, 10, 10])
    inputs = (ends, known, observed, direction, breach, high, low)
    initial = np.array([0, -1, -1])
    whole = ds.invalidation(*inputs, initial.copy())
    np.testing.assert_equal(whole, [0, 1, 1, 1, np.nan, 1, 0, np.nan, np.nan, 0, 1, 1])
    state = initial.copy()
    stream = [ds.invalidation(*(a[i : i + 1] for a in inputs), state)[0] for i in range(len(ends))]
    np.testing.assert_equal(whole, stream)


def test_frame_single_emission_parity_distance_floor_and_same_phase_points():
    n = 125
    ends = np.arange(1, n + 1) * SECOND
    levels = np.where(np.arange(n) < 80, 90.0, 101.0)

    def run(scale, chunk):
        state = ds.StructureFrame()
        output = []
        for i in range(0, n, chunk):
            stop = min(i + chunk, n)
            t = ends[i:stop]
            count = len(t)
            data = {}
            mat = np.ones((count + 1, len(FEATURES)))
            mat[1:, 0] = np.arange(i, stop) % 31 + 20
            data["1m@1s.end_ns"] = np.r_[t[0] - SECOND, t]
            data["1m@1s.features"] = mat
            data["1m@1s.atr_price"] = np.zeros(count + 1)
            for side, lv in (("price_high", 120), ("price_low", 100)):
                data["1m@1s." + side] = np.array([(t[0], 1, 1, lv * scale, 1, 1)], dtype=RECORD)
            output.append(
                state.day(
                    FAST,
                    data,
                    t,
                    levels[i:stop] * scale,
                    np.ones(count, bool),
                    np.ones(count, bool),
                    scale,
                )
            )
        return {key: np.concatenate([x[key] for x in output]) for key in output[0]}

    base = run(PX, n)
    for other in (run(PX, 1), run(PX * 3, 19)):
        for key in base:
            np.testing.assert_equal(base[key], other[key])
    np.testing.assert_equal(base["support_distance_atr"], levels - 100)
    np.testing.assert_equal(base["rsi_change_points"][:60], np.full(60, np.nan))
    rsi = np.arange(n) % 31
    np.testing.assert_equal(base["rsi_change_points"][60:], rsi[60:] - rsi[:-60])


def test_all_frame_and_invalidation_ablation_on_common_rows():
    ends = np.arange(1, 6) * MINUTE
    values = {
        k: np.ones(5)
        for k in (
            "1m@1s.ret_atr",
            "1h@1m.ret_atr",
            "middle_price_trend",
            *["middle_agree_rsi_" + k for k in ds.NAMES],
        )
    }
    values["middle_opposing_breach"] = np.array([0, 0, 1, 0, 0])
    values["middle_trend_invalidated"] = np.array([0, 0, 1, 1, 0])
    values["middle_agree_rsi_slow"] = np.array([1, 0, 1, 1, np.nan])
    sig, count = structure_policy.signals(ends, np.ones(5, bool), values)
    assert count == 4
    np.testing.assert_equal(sig["price"], [1, 1, 1, 1, 0])
    np.testing.assert_equal(sig["rsi_all"], [1, 0, 1, 1, 0])
    np.testing.assert_equal(sig["rsi_all_no_breach"], [1, 0, 0, 1, 0])
    np.testing.assert_equal(sig["rsi_all_valid"], [1, 0, 0, 0, 0])
    values.update(fast_price_trend=np.array([-1, 1, 1, np.nan, 1]), slow_price_trend=np.ones(5))
    cross, count = structure_policy.signals(ends, np.ones(5, bool), values, frame_prices=True)
    assert count == 3
    np.testing.assert_equal(cross["rsi_all"], [1, 0, 1, 0, 0])
    np.testing.assert_equal(cross["price_all"], [0, 1, 1, 0, 0])
    np.testing.assert_equal(cross["price_rsi_all"], [0, 0, 1, 0, 0])
