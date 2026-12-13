import numpy as np
import pytest
from strategy_core import conditions


def test_a_condition_is_parsed_into_clauses_and_written_back_in_one_form():
    clauses = conditions.parse(" mom_60>0 ; rsi_15 <= 40.50;pivot_trend_60 != -1 ")
    assert clauses == [("mom_60", ">", 0.0), ("rsi_15", "<=", 40.5), ("pivot_trend_60", "!=", -1)]
    assert conditions.text(clauses) == "mom_60 > 0; rsi_15 <= 40.5; pivot_trend_60 != -1"
    assert conditions.parse(conditions.text(clauses)) == clauses
    assert conditions.names(conditions.parse("a > 1; a < 3; b = 0")) == ["a", "b"]
    # The text is lossless: a threshold just below 1 is not written as 1.
    for value in ("0.9999999", "1e-07", "-2.5", "123456789.125"):
        clauses = conditions.parse(f"x > {value}")
        assert conditions.parse(conditions.text(clauses)) == clauses
    assert conditions.text(conditions.parse("x > 0.9999999")) != "x > 1"
    for bad, message in (
        ("", "at least one clause"),
        ("mom_60 >> 0", "input, operator, number"),
        ("mom_60 > 1x", "not a number"),
        ("mom_60 > nan", "finite"),
        ("mom_60 > inf", "finite"),
        ("1x > 0", "input, operator, number"),
        ("; ".join(["a > 0"] * 9), "at most"),
        ("unknown_fn(a, 1)", "Unknown condition function"),
        ("was_true(a > 0)", "was_true requires"),
        ("was_true(a > 0, -5)", "non-negative integer"),
        ("was_true(a > 0, 1.5)", "non-negative integer"),
        ("crossed_above(a)", "crossed_above requires"),
        ("crossed_below(1a, 0)", "not a valid input name"),
        ("flipped(a, 1)", "flipped requires"),
        ("flipped(a, b, 10)", "not a number"),
        ("flipped(a, 1, -1)", "non-negative integer"),
    ):
        with pytest.raises(ValueError, match=message):
            conditions.parse(bad)


def test_a_condition_key_ignores_the_order_and_repeats_of_its_clauses():
    one = conditions.parse("mom_60 > 0; rsi_15 < 40")
    other = conditions.parse("rsi_15<40; mom_60>0; mom_60 > 0")
    assert conditions.key(one) == conditions.key(other) == "mom_60 > 0; rsi_15 < 40"
    assert conditions.key(one) != conditions.key(conditions.parse("mom_60 > 0; rsi_15 < 41"))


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


def test_one_date_gives_a_mean_without_a_standard_error():
    day = conditions.date_codes(np.array([5, 5, 5]))
    found = conditions.summary(
        np.array([1.0, 2.0, -1.0]), np.zeros(3), np.zeros(3), day, np.ones(3, bool)
    )
    assert found["dates"] == 1 and found["mean"] == pytest.approx(2 / 3)
    assert found["mean_se"] is None and found["up_se"] is None


def test_direction_comes_from_whole_ticks_and_an_all_flat_group_has_no_up_share():
    day = conditions.date_codes(np.array([1, 1, 2, 2]))
    # Residues of rounded labels around a flat move, and one real tick up.
    move = np.array([3e-8, -2e-8, 1e-8, 0.25])
    ticks = np.array([0.0, 0.0, 0.0, 1.0])
    found = conditions.summary(move, np.zeros(4), np.zeros(4), day, np.ones(4, bool), ticks)
    assert found["flat"] == pytest.approx(0.75) and found["up"] == pytest.approx(1.0)
    # Only one date had a move that was not flat: its up share has no standard error.
    assert found["up_se"] is None and found["mean_se"] is not None
    flat = conditions.summary(
        move[:3], np.zeros(3), np.zeros(3), day[:3], np.ones(3, bool), ticks[:3]
    )
    assert flat["up"] is None and flat["up_se"] is None and flat["flat"] == 1.0


def test_feature_to_feature_comparisons_parse_roundtrip_and_evaluate():
    clauses = conditions.parse(" rsi_15 > rsi_60 ; mom_5 >= mom_60 ; f.since < c.since ")
    assert clauses == [
        ("rsi_15", ">", "rsi_60"),
        ("mom_5", ">=", "mom_60"),
        ("f.since", "<", "c.since"),
    ]
    assert conditions.text(clauses) == "rsi_15 > rsi_60; mom_5 >= mom_60; f.since < c.since"
    assert conditions.parse(conditions.text(clauses)) == clauses
    assert conditions.names(clauses) == [
        "rsi_15",
        "rsi_60",
        "mom_5",
        "mom_60",
        "f.since",
        "c.since",
    ]
    columns = dict(
        rsi_15=np.array([40.0, 55.0, np.nan, 60.0, 50.0]),
        rsi_60=np.array([50.0, 50.0, 50.0, np.nan, 50.0]),
    )
    match, defined = conditions.evaluate(conditions.parse("rsi_15 > rsi_60"), columns.__getitem__)
    assert match.tolist() == [False, True, False, False, False]
    assert defined.tolist() == [True, True, False, False, True]


def test_temporal_clauses_roundtrip_names_and_order_independent_key():
    expr = (
        "was_true(rsi_15 < 30, 300); "
        "was_true(rsi_15 > rsi_60, 60); "
        "crossed_above(rsi_15, 50); "
        "crossed_below(mom_5, mom_60); "
        "flipped(bull_div_low_15, 1, 120); "
        "mom_60 > 0"
    )
    clauses = conditions.parse(expr)
    canonical = conditions.text(clauses)
    assert canonical == expr
    assert conditions.parse(canonical) == clauses
    assert conditions.names(clauses) == ["rsi_15", "rsi_60", "mom_5", "mom_60", "bull_div_low_15"]
    # Reordering and duplicating clauses produces the exact same key.
    reordered = conditions.parse(
        "mom_60 > 0; flipped(bull_div_low_15, 1.0, 120); "
        "crossed_below(mom_5, mom_60); mom_60 > 0; "
        "was_true(rsi_15 > rsi_60, 60); crossed_above(rsi_15, 50); "
        "was_true(rsi_15 < 30, 300)"
    )
    assert conditions.key(clauses) == conditions.key(reordered)
    assert conditions.parse(conditions.key(clauses)) == sorted(
        set(clauses), key=conditions._sort_key
    )
    assert conditions.has_temporal(clauses) is True
    assert conditions.has_temporal(conditions.parse("mom_60 > 0; rsi_15 > rsi_60")) is False
    assert conditions.is_numeric_only(conditions.parse("mom_60 > 0; rsi_15 < 40")) is True
    assert conditions.is_numeric_only(conditions.parse("rsi_15 > rsi_60")) is False
    assert conditions.is_numeric_only(clauses) is False


def test_was_true_window_boundaries_and_missing_values():
    cols = dict(
        a=np.array([50.0, 50.0, 10.0, 50.0, 50.0, 50.0, np.nan, 50.0, 50.0, 50.0]),
        b=np.full(10, 20.0),
    )
    # a < 20 holds only at index 2. With window=2, complete 3-row window [t-2, t]:
    # t=0..1 lack 3 observations -> defined=False;
    # t=2..4 include index 2 and all 3 rows finite -> match=True, defined=True;
    # t=5 has [3,4,5] finite, no match -> match=False, defined=True;
    # t=6..8 include NaN at index 6 -> match=False, defined=False;
    # t=9 has [7,8,9] finite, no match -> match=False, defined=True.
    match, defined = conditions.evaluate(conditions.parse("was_true(a < 20, 2)"), cols.__getitem__)
    assert match.tolist() == [False, False, True, True, True, False, False, False, False, False]
    assert defined.tolist() == [False, False, True, True, True, True, False, False, False, True]

    # Missing current or historical values never count as a match or a defined miss.
    for series, expected_m, expected_d in (
        (np.array([0.0, np.nan]), [False, False], [False, False]),
        (np.array([1.0, np.nan]), [False, False], [False, False]),
        (np.array([np.nan, 0.0]), [False, False], [False, False]),
        (np.array([np.nan, 1.0]), [False, False], [False, False]),
        (np.array([1.0, 0.0]), [False, True], [False, True]),
        (np.array([0.0, 0.0]), [False, False], [False, True]),
    ):
        m, d = conditions.evaluate(conditions.parse("was_true(x > 0, 1)"), lambda _, s=series: s)
        assert m.tolist() == expected_m and d.tolist() == expected_d

    # Feature-to-feature inner clause with window=1.
    m1, d1 = conditions.evaluate(conditions.parse("was_true(a < b, 1)"), cols.__getitem__)
    assert m1.tolist() == [False, False, True, True, False, False, False, False, False, False]
    assert d1.tolist() == [False, True, True, True, True, True, False, False, True, True]

    # window=0 checks only the current index.
    m0, d0 = conditions.evaluate(conditions.parse("was_true(a < 20, 0)"), cols.__getitem__)
    assert m0.tolist() == [False, False, True, False, False, False, False, False, False, False]
    assert d0.tolist() == [True, True, True, True, True, True, False, True, True, True]

    # Oversized windows (exceeding series length or int64 max) never overflow and return all-False.
    for expr in (
        "was_true(a < 20, 9223372036854775807)",
        "flipped(a, 10, 9223372036854775807)",
    ):
        mh, dh = conditions.evaluate(conditions.parse(expr), cols.__getitem__)
        assert not mh.any() and not dh.any() and len(mh) == len(cols["a"])


def test_crossed_above_and_crossed_below_threshold_and_feature():
    cols = dict(
        x=np.array([25.0, 30.0, 31.0, 30.0, 29.0, np.nan, 35.0, 20.0]),
        y=np.array([30.0, 30.0, 30.0, 30.0, 30.0, 30.0, 30.0, 30.0]),
    )
    # crossed_above(x, 30): t=2 (30<=30 and 31>30). t=6 has NaN at t=5 so undefined/False.
    ma, da = conditions.evaluate(conditions.parse("crossed_above(x, 30)"), cols.__getitem__)
    assert ma.tolist() == [False, False, True, False, False, False, False, False]
    assert da.tolist() == [False, True, True, True, True, False, False, True]

    # Feature-to-feature crossed_above matches threshold when y == 30.
    maf, daf = conditions.evaluate(conditions.parse("crossed_above(x, y)"), cols.__getitem__)
    assert maf.tolist() == ma.tolist() and daf.tolist() == da.tolist()

    # crossed_below(x, 30): t=4 (30>=30 and 29<30), t=7 (35>=30 and 20<30).
    mb, db = conditions.evaluate(conditions.parse("crossed_below(x, 30)"), cols.__getitem__)
    assert mb.tolist() == [False, False, False, False, True, False, False, True]
    assert db.tolist() == [False, True, True, True, True, False, False, True]

    # Single-row and empty arrays never crash or wrap around.
    for n in (0, 1):
        arr = np.ones(n, dtype=float)
        m, d = conditions.evaluate(conditions.parse("crossed_above(x, 0)"), lambda _, a=arr: a)
        assert len(m) == n and not m.any() and not d.any()


def test_flipped_detects_causal_transitions_within_window():
    cols = dict(
        flag=np.array([0.0, 0.0, 0.0, 1.0, 1.0, 1.0, 1.0, np.nan, 1.0, 0.0, 1.0, 1.0]),
    )
    # Complete-window semantics for flipped(flag, 1, 2): requires all 3 transition pairs
    # at [t-2, t-1, t] to be finite (i.e. flag[t-3..t] all finite).
    # Transitions from finite != 1 to == 1 happen at index 3 (0 -> 1) and index 10 (0 -> 1).
    # Index 8 (nan -> 1) is NOT a flip from a finite value.
    m, d = conditions.evaluate(conditions.parse("flipped(flag, 1, 2)"), cols.__getitem__)
    # t=0..2: pair_known[0]=F -> d=F
    # t=3: pairs (0,1),(1,2),(2,3) all finite, flip at 3 -> d=T, m=T
    # t=4: pairs (1,2),(2,3),(3,4) all finite, flip at 3 -> d=T, m=T
    # t=5: pairs (2,3),(3,4),(4,5) all finite, flip at 3 -> d=T, m=T
    # t=6: pairs (3,4),(4,5),(5,6) all finite, no flip -> d=T, m=F
    # t=7..10: NaN at index 7 breaks pairs (6,7) and (7,8) -> d=F through t=10
    # t=11: pairs (8,9),(9,10),(10,11) all finite, flip at 10 in [9,10,11] -> d=T, m=T
    assert m.tolist() == [
        False,
        False,
        False,
        True,
        True,
        True,
        False,
        False,
        False,
        False,
        False,
        True,
    ]
    assert d.tolist() == [
        False,
        False,
        False,
        True,
        True,
        True,
        True,
        False,
        False,
        False,
        False,
        True,
    ]

    # rows= slices AFTER temporal evaluation so window semantics remain intact.
    ms, ds = conditions.evaluate(
        conditions.parse("flipped(flag, 1, 2)"),
        cols.__getitem__,
        rows=np.array([2, 3, 5, 6, 8, 11]),
    )
    assert ms.tolist() == [False, True, True, False, False, True]
    assert ds.tolist() == [False, True, True, True, False, True]


def test_all_temporal_operators_are_strictly_causal():
    rng = np.random.default_rng(42)
    n = 40
    base = {
        "a": rng.normal(0.0, 10.0, n),
        "b": rng.normal(0.0, 10.0, n),
        "f": rng.choice([0.0, 1.0, -1.0], n).astype(float),
    }
    base["a"][[3, 17]] = np.nan
    base["f"][[5, 22]] = np.nan

    exprs = [
        "was_true(a > 2, 7)",
        "was_true(a < b, 5)",
        "crossed_above(a, 0)",
        "crossed_above(a, b)",
        "crossed_below(a, 0)",
        "crossed_below(a, b)",
        "flipped(f, 1, 6)",
        "was_true(a < b, 4); crossed_above(a, 0); flipped(f, 1, 8)",
    ]
    for expr in exprs:
        clauses = conditions.parse(expr)
        ref_m, ref_d = conditions.evaluate(clauses, base.__getitem__)
        for t in (0, 1, 5, 12, 20, 38):
            mutated = {k: v.copy() for k, v in base.items()}
            mutated["a"][t + 1 :] = 1e6
            mutated["b"][t + 1 :] = -1e6
            mutated["f"][t + 1 :] = 1.0
            mut_m, mut_d = conditions.evaluate(clauses, mutated.__getitem__)
            assert np.array_equal(mut_m[: t + 1], ref_m[: t + 1]), f"{expr} leaked at t={t}"
            assert np.array_equal(mut_d[: t + 1], ref_d[: t + 1]), f"{expr} defined leaked at t={t}"
            # Also test mutating future to all-NaN.
            nan_mut = {k: v.copy() for k, v in base.items()}
            for k in nan_mut:
                nan_mut[k][t + 1 :] = np.nan
            nm, nd = conditions.evaluate(clauses, nan_mut.__getitem__)
            assert np.array_equal(nm[: t + 1], ref_m[: t + 1]), f"{expr} nan-leaked at t={t}"
            assert np.array_equal(nd[: t + 1], ref_d[: t + 1]), (
                f"{expr} nan-defined leaked at t={t}"
            )
