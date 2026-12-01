import numpy as np
from strategy_core.decision_view import HorizonFlag, horizon_flags, joined_windows
from strategy_core.market import SECOND
from strategy_core.native_windows import FRAMES, VALID, WARMUP


def test_join_uses_last_completed_window_across_a_closure():
    dense = np.ones((3720, 6), dtype=np.int64)
    dense[:, :4] = np.arange(3720)[:, None]
    dense[:, 5] = 0
    ends = np.arange(1, 3721) * SECOND
    ends[3600:] += 86400 * SECOND
    out = joined_windows(dense, ends, 1, 3600, verify=True)
    for frame in FRAMES:
        step = frame.seconds
        latest = (np.arange(3601, 3721) // step) * step - 1
        windows = out[frame.name]
        assert np.array_equal(out[frame.name + "_end_ns"], ends[latest])
        assert np.array_equal(windows[:, 0], latest - 60 * step + 1)
        assert np.array_equal(windows[:, 3], latest)
        assert np.all(windows[:, 5] == VALID)
    dense[3660:, :4] += 999
    changed = joined_windows(dense, ends, 1, 3600)
    assert all(np.array_equal(out[key][:60], value[:60]) for key, value in changed.items())
    initial = joined_windows(dense[:60], ends[:60], 1, 0, verify=True)
    assert initial["1h@1m_end_ns"][58] == -1
    assert initial["1h@1m"][59, 5] == WARMUP


def test_horizon_flags_include_interior_faults_and_exclude_origin_boundary():
    selected = np.array([1, 1, 0, 1, 1, 1, 1], dtype=bool)
    roll = np.array([0, 0, 0, 1, 0, 0, 0], dtype=bool)
    gap = np.array([0, 1, 0, 0, 0, 0, 0], dtype=bool)
    observed = np.array([1, 1, 0, 1, 1, 0, 1], dtype=bool)
    flags = horizon_flags(selected, roll, gap, observed, roll, 7, (3, 4))
    f = HorizonFlag
    assert flags[0, 0] == f.GAP | f.NO_SELECTION | f.ROLL | f.SESSION_CHANGE
    assert flags[2, 0] == f.NO_SELECTION | f.NO_ENDPOINT_PRINT | f.ROLL | f.SESSION_CHANGE
    assert flags[3].tolist() == [0, f.END_OF_DATA]
    assert flags[5, 0] == f.END_OF_DATA | f.NO_ENDPOINT_PRINT
