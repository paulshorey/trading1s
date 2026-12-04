"""One position at a time: bracket trades, the no-overlap rule and drawdown."""

import numpy as np
from strategy_core import research_trades as trades

HIGH = np.array([10, 10.5, 12.2, 10.0, 10.0, 10.0])
LOW = np.array([10, 9.5, 10.0, 8.8, 10.0, 10.0])
CLOSE = np.array([10, 10.2, 11.0, 9.0, 10.0, 10.0])


FIRST = np.array([10, 10.0, 10.4, 9.9, 10.0, 10.0])


def trade(entry, base, unit, row, side, horizon, gaps=False, detail=False):
    """One bracket with a stop of 1 and a target of 2: result, ending and last row."""
    one = lambda v, kind=np.float64: np.array([v], kind)  # noqa: E731
    found = trades.bracket_trades(
        FIRST, HIGH, LOW, CLOSE, one(entry), one(base), one(unit), one(row, np.int64), one(side),
        horizon, 1.0, 2.0, gaps,
    )  # fmt: skip
    answer = float(found[0][0]), int(found[1][0]), int(found[2][0])
    return (*answer, float(found[3][0])) if detail else answer


def test_a_bracket_ends_at_the_first_touch_or_at_its_horizon():
    assert trade(10.0, 10.0, 1.0, 0, 1, 4) == (2.0, 1, 2)  # long: target at 12 in row 2
    assert trade(10.0, 10.0, 1.0, 0, -1, 4) == (-1.0, -1, 2)  # short: stop at 11 in row 2
    assert trade(10.0, 10.0, 3.0, 0, 1, 4) == (0.0, 0, 4)  # neither: the close at the horizon
    assert trade(10.0, 10.0, 1.0, 2, 1, 3) == (-1.0, -1, 3)  # stop at 9 or lower
    # Row 2 spans 10.0 to 12.2: a short from 11.1 with unit 1 meets stop 12.1 and target
    # 9.1 only on the stop side, and with unit 0.6 from 11 it meets both. The stop wins.
    assert trade(11.0, 11.0, 0.6, 1, -1, 2)[1] == -1


def test_a_later_entry_keeps_the_levels_and_changes_only_the_price_paid():
    # Levels stay at 9 and 12 around the decision close of 10. Paying 10.5 for a long
    # leaves 1.5 to the target and 1.5 to the stop.
    assert trade(10.5, 10.0, 1.0, 0, 1, 4) == (1.5, 1, 2)
    assert trade(10.5, 10.0, 1.0, 2, 1, 3) == (-1.5, -1, 3)
    assert trade(10.5, 10.0, 3.0, 0, 1, 4) == (-0.5 / 3.0, 0, 4)
    # A short entered at 10.5 gains 0.5 more than one entered at 10 when the target is met.
    assert trade(10.5, 10.0, 0.6, 2, -1, 3) == ((10.5 - 8.8) / 0.6, 1, 3)


def test_an_entry_beyond_a_level_is_closed_at_once_for_nothing():
    # A long whose stop is 9 cannot be entered at 8.5 and then book the stop as a gain.
    assert trade(8.5, 10.0, 1.0, 0, 1, 4) == (0.0, 0, 1)
    assert trade(9.0, 10.0, 1.0, 0, 1, 4) == (0.0, 0, 1)  # at the stop exactly
    assert trade(12.5, 10.0, 1.0, 0, 1, 4) == (0.0, 0, 1)  # past the target
    assert trade(11.5, 10.0, 1.0, 0, -1, 4) == (0.0, 0, 1)  # a short above its stop


def test_a_stop_whose_minute_opens_beyond_it_fills_at_that_first_price_when_asked():
    # A long from 11 with unit 1 has its stop at 10. Row 3 opens at 9.9, under the stop.
    level = trade(11.0, 11.0, 1.0, 2, 1, 3, detail=True)
    assert level[:3] == (-1.0, -1, 3) and level[3] == np.float64(10.0 - 9.9)  # gap measured
    worse = trade(11.0, 11.0, 1.0, 2, 1, 3, gaps=True, detail=True)
    assert worse[1:3] == (-1, 3) and worse[0] == (9.9 - 11.0) / 1.0 and worse[3] == level[3]
    # A stop met inside its minute has no gap and fills at its level either way.
    assert trade(10.0, 10.0, 1.0, 2, 1, 3, gaps=True, detail=True) == (-1.0, -1, 3, 0.0)
    # A target never fills better than its level.
    assert trade(10.0, 10.0, 1.0, 0, 1, 4, gaps=True, detail=True) == (2.0, 1, 2, 0.0)


def test_a_single_position_skips_decisions_made_while_it_is_open():
    rows = np.array([0, 5, 10, 11, 40])
    exits = np.array([10, 20, 30, 31, 45])
    assert trades.sequential(rows, exits).tolist() == [True, False, False, True, True]
    assert trades.sequential(np.array([]), np.array([])).tolist() == []


def test_drawdown_is_the_largest_fall_from_an_earlier_peak():
    assert trades.drawdown(np.array([5.0, -3.0, -4.0, 6.0, -1.0])) == 7.0
    assert trades.drawdown(np.array([-2.0, -3.0])) == 5.0  # from the starting level of zero
    assert trades.drawdown(np.array([])) == 0.0
