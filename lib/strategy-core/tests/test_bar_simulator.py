from dataclasses import asdict

import numpy as np
import pytest
from strategy_core.bar_simulator import (
    INPUTS,
    Assumptions,
    Portfolio,
    bracket,
    performance,
    signals,
)
from strategy_core.market import MINUTE, SECOND

A = ("GCZ1", "2021-12-01")
B = ("GCG2", "2022-02-01")


def test_policy_ablation_requires_common_ready_completed_minute():
    ends = np.array([1, 2, 3, 4, 5, 6, 7]) * MINUTE
    ends[-1] -= SECOND
    f = {k: np.ones(len(ends)) for k in INPUTS}
    f[INPUTS[-1]] = np.array([2, 1, 2, 2, np.nan, 2, 2])
    f[INPUTS[-2]][2] = -1
    for key in INPUTS[:-1]:
        f[key][3] = -1
    sig, ready = signals(ends, np.array([1, 1, 1, 1, 1, 0, 1], bool), f)
    assert ready == 4
    assert sig["price"].tolist() == [1, 1, 1, -1, 0, 0, 0]
    assert sig["price_rsi"].tolist() == [1, 1, 0, -1, 0, 0, 0]
    assert sig["price_volume"].tolist() == [1, 0, 1, -1, 0, 0, 0]
    assert sig["price_rsi_volume"].tolist() == [1, 0, 0, -1, 0, 0, 0]


@pytest.mark.parametrize("side", [1, -1])
def test_later_print_ambiguous_bracket_and_cost_arithmetic(side):
    ends = (1 + np.arange(6)) * SECOND
    rows = np.zeros((6, 6), dtype=int)
    rows[0] = [200, 500, 1, 100, 4, 0]
    rows[1] = [190, 190, 190, 190, 1, 0]  # bar starts exactly at decision time: too early
    rows[3] = [100, 150, 50, 100, 3, 0]
    p = Portfolio(Assumptions())
    p.replay("day", A, ends, {A: (rows, np.ones(6))}, np.array([side, 0, 0, 0, 0, 0]))
    [trade] = p.trades
    assert trade["entry_bar_start_ns"] == 3 * SECOND
    assert trade["exit_bar_start_ns"] == 3 * SECOND
    assert trade["entry_ticks"] == 100 + side
    assert trade["exit_ticks"] == 100 - 10 * side
    assert trade["net_cents"] == -11500 and trade["alternate_net_cents"] == 18500
    assert trade["exit_reason"] == "stop" and trade["ambiguous"]
    assert (
        trade["gross_cents"] - trade["fees_cents"] - trade["slippage_cents"] == trade["net_cents"]
    )


def test_gap_through_open_precedes_intrabar_range():
    assert bracket(1, 100, 80, 150, 70, Assumptions()) == (80, "stop", "open", None)
    assert bracket(-1, 100, 70, 180, 50, Assumptions()) == (70, "target", "open", None)


def test_roll_exit_uses_held_delivery_and_keeps_unknown_exposure_visible():
    p = Portfolio(Assumptions())
    rows = np.tile([100, 100, 100, 100, 1, 0], (4, 1))
    p.replay("one", A, np.arange(1, 5) * SECOND, {A: (rows, np.ones(4))}, np.array([1, 0, 0, 0]))
    assert p.position is not None
    p.finish_day(4 * SECOND)
    unknown = rows.copy()
    unknown[:, 5] = 1
    data = {A: (unknown, np.ones(4)), B: (rows * 2, np.full(4, 2))}
    p.replay("two", B, np.arange(20, 24) * SECOND, data, np.zeros(4))
    assert p.position.front_exit and p.position.crossed_unknown and not p.trades
    data[A] = (np.tile([99, 99, 99, 99, 1, 0], (4, 1)), np.full(4, 7))
    p.replay("three", B, np.arange(30, 34) * SECOND, data, np.zeros(4))
    [trade] = p.trades
    assert trade["symbol"] == A[0] and trade["exit_reference_ticks"] == 99
    assert trade["exit_instrument_id"] == 7 and trade["exit_reason"] == "after_unknown"


def test_sparse_chunk_and_one_second_replay_agree_with_silence_and_expiry():
    n = 1500
    ends = (1 + np.arange(n)) * SECOND
    rows = np.tile([100, 100, 100, 100, 0, 0], (n, 1))
    rows[100::7, 4] = 1
    rows[500:520, 5] = 1
    ids = np.ones(n)
    sig = np.zeros(n)
    sig[::60] = 1

    def run(chunk, scalar):
        p = Portfolio(Assumptions())
        for i in range(0, n, chunk):
            at = slice(i, i + chunk)
            p.replay("day", A, ends[at], {A: (rows[at], ids[at])}, sig[at], every_second=scalar)
        p.finish_day(int(ends[-1]))
        return p

    expected = run(1, True)
    for p in [run(n, False), run(59, False)]:
        assert p.trades == expected.trades and p.counts == expected.counts
        assert asdict(p.position) == asdict(expected.position)
        assert p.counts["expired"] > 0
        assert performance(p.trades)["coverage_interrupted_trades"] == 1
        assert any(t["exit_reason"] == "time" for t in p.trades)
