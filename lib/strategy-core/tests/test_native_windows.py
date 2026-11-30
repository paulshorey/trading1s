import numpy as np
import pytest
from strategy_core.native_windows import EMPTY, GAP, VALID, WARMUP, LiveWindow, bulk


@pytest.mark.parametrize("step", [1, 10, 60])
def test_native_parity_with_gap_empty_and_warmup(step):
    rows = np.zeros((step * 200, 6), dtype=np.int64)
    rows[step * 60] = [-3, 5, -8, -1, 17, 0]
    rows[step * 61] = [-5, 9, -7, 2, 29, 0]
    rows[step * 70, 5] = 1
    reference = bulk(rows, 1, step)
    stream = LiveWindow(step)
    actual = [r for o, row in enumerate(rows, 1) if (r := stream.update(o, row)) is not None]
    np.testing.assert_array_equal(actual, reference)
    assert reference[58, 5] == WARMUP
    assert reference[59, 5] == EMPTY
    assert reference[61].tolist() == [-3, 9, -8, 2, 46, VALID]
    assert reference[70, 5] == GAP
    assert reference[-1, 5] == EMPTY


def test_live_window_allows_reusing_input_row():
    rows = np.zeros((61, 6), dtype=np.int64)
    rows[0] = [100, 100, 100, 100, 1, 0]
    rows[59] = [200, 200, 200, 200, 2, 0]
    scratch = np.empty(6, dtype=np.int64)
    stream = LiveWindow(1)
    actual = []
    for ordinal, row in enumerate(rows, 1):
        scratch[:] = row
        actual.append(stream.update(ordinal, scratch))
    np.testing.assert_array_equal(actual, bulk(rows, 1, 1))
