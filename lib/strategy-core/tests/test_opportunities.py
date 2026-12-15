import numpy as np
import pytest
from strategy_core.market import SECOND
from strategy_core.opportunities import MoveSpec, review_indices, sustained_moves

SPEC = MoveSpec(horizon=5, reach=2)


def bars(closes):
    raw = np.ones((len(closes), 6), np.int64)
    raw[:, :4] = np.asarray(closes)[:, None]
    raw[:, 5] = 0
    return raw


def scan(raw, *, tick=1, vol=1, gap=False, spec=SPEC):
    n = len(raw)
    ends = (np.arange(n) + 1) * SECOND
    if gap:
        ends[2:] += SECOND * 100
    return sustained_moves(raw, ends, np.ones(n, bool), np.broadcast_to(vol, n), tick, spec)


@pytest.mark.parametrize("direction", [1, -1])
def test_first_close_and_retention_boundaries(direction):
    raw = bars(-100 + direction * np.array([0, -1, 4, 8, 4, 5]))
    # The gain doubles at the close. That bar's wick is tested against 4, not 8.
    wick = 2 if direction == 1 else 1
    raw[3, wick] = -100 + direction * 2
    _, result = scan(raw)
    assert result["label"].tolist() == [direction]
    assert result["reach_seconds"][0] == 2
    assert result["adverse_ticks"][0] == 1
    assert result["peak_close_ticks"][0] == 8
    assert result["min_retained"][0] == 0.5
    assert result["change_ticks"][0] == direction * 5
    scaled = raw.copy()
    scaled[:, :4] *= 7
    scaled[:, 4] *= 5
    np.testing.assert_equal(scan(scaled, tick=7)[1], result)
    for j, price in ((2, -2), (3, 1), (5, 3)):
        failed = raw.copy()
        failed[j, wick] = -100 + direction * price
        labels = scan(failed)[1]
        assert labels["label"][0] == 0
        assert labels["first_side"][0] == direction


def test_wick_is_not_a_break_and_late_move_is_a_negative():
    raw = bars([0, 1, 3, 4, 8, 8])
    raw[1, 1] = 9
    labels = scan(raw)[1]
    assert labels["first_side"][0] == labels["label"][0] == 0
    assert np.isnan(labels["adverse_ticks"][0])
    assert scan(bars([0, -4, 5, 6, 7, 8]))[1]["label"][0] == 0


def test_censoring_coverage_and_volatility_known_at_decision():
    raw = bars([0, 1, 4, 4, 5, 5])
    raw[1] = 0  # covered no-trade
    assert scan(raw)[1]["label"][0] == 1
    assert scan(raw, vol=[10, 1, 1, 1, 1, 1])[1]["target_ticks"][0] == 5
    assert scan(raw, vol=[1, 10, 10, 10, 10, 10])[1]["target_ticks"][0] == 4
    assert not len(scan(raw, vol=np.nan)[0])
    assert not len(scan(raw, gap=True)[1]["label"])
    assert not len(scan(raw[:-1])[1]["label"])
    for i, field, value in ((0, 4, 0), (5, 4, 0), (2, 5, 1), (1, 5, 1)):
        invalid = raw.copy()
        invalid[i, field] = value
        assert not len(scan(invalid)[1]["label"])


def test_all_starts_kept_and_review_is_disjoint():
    raw = bars(np.arange(19) * 3)
    _, labels = scan(raw)
    assert len(labels["label"]) == 14
    assert list(review_indices(labels)) == [0, 5, 10]
    for i in range(14):
        _, one = scan(raw[i : i + 6])
        for key in labels.keys() - {"end_ns", "horizon_end_ns"}:
            assert one[key][0] == labels[key][i]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"reach": 300},
        {"min_ticks": 0},
        {"adverse": 1},
        {"retain": 0},
        {"target_vol": np.nan},
    ],
)
def test_invalid_spec(kwargs):
    with pytest.raises(ValueError):
        MoveSpec(**kwargs)


def test_overlay_crossings_require_clean_reach_and_a_strict_cross_of_start():
    from strategy_core.opportunity_review import marker_indices

    cases = [
        [0, 1, 3, 5, 3, -1],  # never reached by deadline
        [0, 4, 5, 6, 4, 3],  # held exactly half
        [0, -4, -5, -6, -4, 1],  # short crossed above start
        [0, -2, 4, 5, 4, -1],  # too adverse before reach
        [0, 4, 4, 4, 2, -1],  # overlapping long crossed below start
        [0, -4, -4, -4, -4, -4],  # overlapping success
        [0, 4, 6, 8, 6, 4],  # held exactly half
        [0, 4, 6, 8, 6, 3],  # long partially retraced
        [0, 4, 5, 6, 4, 0],  # long touched start
        [0, -4, -5, -6, -4, 0],  # short touched start
        [0, 4, 5, 6, -1, 5],  # long crossed before recovering
        [0, -4, -5, -6, -4, -2],  # short partially retraced
    ]
    parts = [scan(bars(path))[1] for path in cases]
    labels = {k: np.concatenate([p[k] for p in parts]) for k in parts[0]}
    labels["end_ns"] = np.arange(len(cases)) * SECOND
    labels["horizon_end_ns"] = labels["end_ns"] + SPEC.horizon * SECOND
    assert marker_indices(labels, SPEC).tolist() == [1, 2, 6, 10]
    assert marker_indices(labels, SPEC, every=True).tolist() == [1, 2, 4, 5, 6, 10]
