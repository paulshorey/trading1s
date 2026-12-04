import numpy as np
import pytest
from strategy_core import conditions


def test_a_condition_is_parsed_into_clauses_and_written_back_in_one_form():
    clauses = conditions.parse(" mom_60>0 ; rsi_15 <= 40.50;pivot_trend_60 != -1 ")
    assert clauses == [("mom_60", ">", 0.0), ("rsi_15", "<=", 40.5), ("pivot_trend_60", "!=", -1)]
    assert conditions.text(clauses) == "mom_60 > 0; rsi_15 <= 40.5; pivot_trend_60 != -1"
    assert conditions.parse(conditions.text(clauses)) == clauses
    assert conditions.names(conditions.parse("a > 1; a < 3; b = 0")) == ["a", "b"]
    for bad, message in (
        ("", "at least one clause"),
        ("mom_60 >> 0", "input, operator, number"),
        ("mom_60 > x", "not a number"),
        ("mom_60 > nan", "finite"),
        ("1x > 0", "input, operator, number"),
        ("; ".join(["a > 0"] * 9), "at most"),
    ):
        with pytest.raises(ValueError, match=message):
            conditions.parse(bad)


def test_a_missing_input_is_outside_the_condition_neither_a_match_nor_a_miss():
    columns = dict(
        a=np.array([1.0, 2.0, np.nan, 4.0, 5.0]), b=np.array([0.0, 1.0, 1.0, np.nan, 1.0])
    )
    match, defined = conditions.evaluate(conditions.parse("a >= 2; b = 1"), columns.__getitem__)
    assert match.tolist() == [False, True, False, False, True]
    assert defined.tolist() == [True, True, False, False, True]
    match, defined = conditions.evaluate(
        conditions.parse("a < 3"), columns.__getitem__, rows=np.array([0, 2, 4])
    )
    assert match.tolist() == [True, False, False] and defined.tolist() == [True, False, True]


def test_runs_are_the_first_and_last_index_of_each_stretch():
    first, last = conditions.runs(np.array([1, 1, 0, 0, 1, 0, 1, 1, 1], bool))
    assert first.tolist() == [0, 4, 6] and last.tolist() == [1, 4, 8]
    first, last = conditions.runs(np.zeros(3, bool))
    assert len(first) == len(last) == 0


def test_a_summary_counts_flat_moves_apart_and_resamples_whole_dates():
    move = np.array([1.0, -1.0, 0.0, 2.0, 0.0, np.nan, 3.0, 1.0])
    cost = np.full(8, 0.1)
    vol = np.array([0.0, 0.2, np.nan, 0.1, 0.1, 0.1, 0.1, 0.1])
    day = conditions.date_codes(np.array([20, 20, 20, 21, 21, 21, 23, 23]))
    mask = np.ones(8, bool)
    found = conditions.summary(move, cost, vol, day, mask, resamples=200)
    assert found["rows"] == 7 and found["dates"] == 3
    assert found["mean"] == pytest.approx(6 / 7)
    assert found["up"] == pytest.approx(4 / 5)  # of the moves that were not flat
    assert found["flat"] == pytest.approx(2 / 7)
    assert found["cost"] == pytest.approx(0.1) and found["volatility"] == pytest.approx(0.6 / 6)
    assert found["mean_se"] > 0
    # Repeating every row within its date adds rows, not independent dates.
    twice = conditions.summary(
        np.repeat(move, 2),
        np.repeat(cost, 2),
        np.repeat(vol, 2),
        np.repeat(day, 2),
        np.ones(16, bool),
        resamples=200,
    )
    assert twice["dates"] == 3 and twice["mean_se"] == pytest.approx(found["mean_se"])
    assert conditions.summary(move, cost, vol, day, np.zeros(8, bool)) == dict(rows=0, dates=0)
