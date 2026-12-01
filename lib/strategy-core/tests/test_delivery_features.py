import numpy as np
from strategy_core.delivery_features import DeliveryFrame, clock_rows
from strategy_core.market import SECOND
from strategy_core.state import export_state, import_state
from strategy_core.timeframes import FAST


def test_clocks_only_use_published_schedule_and_real_segment():
    ends = np.array([1, 2, 3, 7, 8]) * SECOND
    clock = clock_rows(
        ends, np.array([[0, 3], [6, 8]]) * SECOND, 2 * SECOND, [(2 * SECOND, 3 * SECOND)]
    )
    np.testing.assert_array_equal(clock[:, 0], [1, 2, 3, 1, 2])
    np.testing.assert_array_equal(clock[:, 1], [np.nan, 1, 0, 1, 0])
    np.testing.assert_array_equal(clock[:, 2], [np.nan, np.nan, 0, 4, 5])
    np.testing.assert_array_equal(clock[:, 3], [np.nan, 1, 0, np.nan, np.nan])


def test_structure_features_chunk_prefix_checkpoint_and_scale():
    n = 6600
    at = (np.arange(n, dtype=np.int64) + 1) * SECOND
    x = np.rint(50 * np.sin(np.arange(n) / 83) + np.sin(np.arange(n) / 400) * 25).astype(np.int64)
    rows = np.column_stack((x, x + 2, x - 2, x, 1 + np.arange(n) % 13, np.zeros(n, dtype="i8")))

    def run(scale, chunk):
        frame = DeliveryFrame(FAST, scale)
        r = rows.copy()
        r[:, :4] *= scale
        r[:, 4] *= scale
        first = frame.session(r, at, 1, chunk)
        saved = export_state(frame)
        other = DeliveryFrame(FAST, scale)
        import_state(other, saved)
        second = other.session(r, at + n * SECOND, n + 1, chunk)
        actual = frame.session(r, at + n * SECOND, n + 1, 137)
        np.testing.assert_array_equal(second["features"], actual["features"])
        return first, second

    a, b = run(1, n)
    c, d = run(4, 91)
    np.testing.assert_array_equal(b["features"], d["features"])
    np.testing.assert_array_equal(a["features"], c["features"])
    m = b["features"][np.isfinite(b["features"]).all(axis=1)]
    assert len(m) > 1000
    ph, pl, rh, rl = m[:, 2:6].T
    np.testing.assert_array_equal(m[:, 6], (ph < 0) & (pl > 0))
    np.testing.assert_array_equal(m[:, 8], ph * rh)
    np.testing.assert_array_equal(m[:, 9], pl * rl)
    assert (m[:, 7] > 0).all()
    np.testing.assert_array_equal(b["features"][60:, 10], 1.0)
    short = DeliveryFrame(FAST, 1).session(rows[:3947], at[:3947], 1)
    np.testing.assert_array_equal(short["features"], a["features"][:3948])
