import numpy as np
from strategy_core import conditions, second_summary
from strategy_core.features import Unit
from strategy_core.market import PX


def test_is_discrete_feature_classifies_flags_and_structure_signals():
    assert second_summary.is_discrete_feature("consolidating_15", Unit.FLAG)
    assert second_summary.is_discrete_feature("rsi_low_class_15", Unit.RATIO)
    assert second_summary.is_discrete_feature("low_agreement_60", Unit.RATIO)
    assert second_summary.is_discrete_feature("fomc_statement.approximate", Unit.FLAG)
    assert not second_summary.is_discrete_feature("rsi_15", Unit.INDEX)
    assert not second_summary.is_discrete_feature("mom_60", Unit.ATR)


def test_summarize_price_tracks_extremes_ticks_and_activity():
    ends = np.array([100, 101, 102, 103, 104], np.int64)
    tick = int(0.1 * PX)
    raw = np.array(
        [
            [1800 * PX, 1800 * PX, 1800 * PX, 1800 * PX, 5, 0],
            [0, 0, 0, 0, 0, 0],
            [1801 * PX, 1802 * PX, 1800 * PX, 1801 * PX, 10, 0],
            [1801 * PX, 1801 * PX, 1798 * PX, 1799 * PX, 7, 0],
            [1799 * PX, 1800 * PX, 1799 * PX, 1800 * PX, 3, 1],  # degraded, ignored
        ],
        dtype=np.int64,
    )
    summary = second_summary.summarize_price(ends, raw, tick)
    assert summary["scheduled_seconds"] == 5
    assert summary["covered_seconds"] == 4
    assert summary["printed_seconds"] == 3
    assert summary["volume"] == 22
    assert summary["open"] == 1800.0 and summary["open_t"] == 100
    assert summary["high"] == 1802.0 and summary["high_t"] == 102
    assert summary["low"] == 1798.0 and summary["low_t"] == 103
    assert summary["close"] == 1799.0 and summary["close_t"] == 103
    assert summary["net_ticks"] == -10.0
    assert summary["range_ticks"] == 40.0


def test_summarize_series_detects_higher_low_turning_points_and_discrete_flips():
    # Continuous RSI-like wave making a low (25), bounce (45), higher low (32), higher high (55)
    ends = np.arange(1000, 1009, dtype=np.int64)
    rsi = np.array([40.0, 30.0, 25.0, 38.0, 45.0, 36.0, 32.0, 48.0, 55.0])
    cont = second_summary.summarize_series(ends, rsi, discrete=False)
    assert cont["min"] == 25.0 and cont["min_t"] == 1002
    assert cont["max"] == 55.0 and cont["max_t"] == 1008
    relations = [tp["relation"] for tp in cont["turning_points"]]
    assert "higher_low" in relations
    assert "higher_high" in relations

    # Discrete signal flipping -1 -> 1 -> 0
    cls = np.array([-1.0, -1.0, np.nan, 1.0, 1.0, 0.0, 0.0, 0.0, 1.0])
    disc = second_summary.summarize_series(ends, cls, discrete=True)
    assert disc["missing"] == 1
    assert disc["total_transitions"] == 3
    assert [(tr["t"], tr["from_value"], tr["to_value"]) for tr in disc["transitions"]] == [
        (1003, -1.0, 1.0),
        (1005, 1.0, 0.0),
        (1008, 0.0, 1.0),
    ]


def test_generalize_examples_separates_positives_from_negatives_with_valid_clauses():
    examples = [
        dict(id="p1", polarity="positive", values=dict(rsi_15=31.0, rsi_low_class_15=1.0, mom=0.5)),
        dict(id="p2", polarity="positive", values=dict(rsi_15=34.0, rsi_low_class_15=1.0, mom=0.4)),
        dict(id="p3", polarity="positive", values=dict(rsi_15=36.0, rsi_low_class_15=1.0, mom=0.6)),
        dict(
            id="n1", polarity="negative", values=dict(rsi_15=58.0, rsi_low_class_15=-1.0, mom=0.5)
        ),
        dict(
            id="n2", polarity="negative", values=dict(rsi_15=62.0, rsi_low_class_15=-1.0, mom=0.4)
        ),
    ]
    result = second_summary.generalize_examples(
        examples,
        ["rsi_15", "rsi_low_class_15", "mom"],
        discrete_names={"rsi_low_class_15"},
    )
    assert result["counts"] == dict(total=5, positive=3, negative=2, note=0)
    by_name = {f["name"]: f for f in result["features"]}
    assert by_name["rsi_15"]["separation"] == -1.0
    assert by_name["rsi_low_class_15"]["separation"] == 1.0
    assert by_name["rsi_low_class_15"]["suggested_clause"] == "rsi_low_class_15 = 1"
    assert by_name["rsi_15"]["suggested_clause"].startswith("rsi_15 <= ")
    # Generated candidate condition must always parse cleanly under strategy_core.conditions
    # and match the motivating positive examples while rejecting negatives.
    assert result["candidate_condition"] is not None
    parsed = conditions.parse(result["candidate_condition"])
    assert len(parsed) >= 2
    cov = result["candidate_coverage"]
    assert cov == dict(
        positive_matched=3,
        positive_defined=3,
        positive_missing=0,
        positive_ineligible=0,
        positive_total=3,
        negative_matched=0,
        negative_defined=2,
        negative_missing=0,
        negative_ineligible=0,
        negative_total=2,
    )


def test_generalize_examples_two_positives_without_negatives_covers_both():
    examples = [
        dict(id="p1", polarity="positive", values=dict(x=10.0)),
        dict(id="p2", polarity="positive", values=dict(x=20.0)),
    ]
    result = second_summary.generalize_examples(examples, ["x"])
    assert result["candidate_condition"] == "x >= 10; x <= 20"
    assert result["candidate_coverage"]["positive_matched"] == 2
    assert result["candidate_coverage"]["positive_total"] == 2


def test_generalize_examples_disjoint_clauses_do_not_drop_all_positives():
    examples = [
        dict(id="p1", polarity="positive", values=dict(a=10.0, b=0.0)),
        dict(id="p2", polarity="positive", values=dict(a=0.0, b=10.0)),
        dict(id="n1", polarity="negative", values=dict(a=0.0, b=0.0)),
        dict(id="n2", polarity="negative", values=dict(a=0.0, b=0.0)),
    ]
    result = second_summary.generalize_examples(examples, ["a", "b"])
    assert result["candidate_condition"] is not None
    assert result["candidate_coverage"]["positive_matched"] >= 1
    assert result["candidate_coverage"]["negative_matched"] == 0


def test_generalize_examples_reports_missing_values_in_coverage():
    examples = [
        dict(id="p1", polarity="positive", values=dict(rsi_15=30.0)),
        dict(id="p2", polarity="positive", values=dict(rsi_15=None)),
        dict(id="p3", polarity="positive", values=dict(rsi_15=35.0)),
        dict(id="n1", polarity="negative", values=dict(rsi_15=70.0)),
        dict(id="n2", polarity="negative", values=dict(rsi_15=None)),
    ]
    result = second_summary.generalize_examples(examples, ["rsi_15"])
    cov = result["candidate_coverage"]
    assert cov["positive_matched"] == 2
    assert cov["positive_missing"] == 1
    assert cov["negative_matched"] == 0
    assert cov["negative_missing"] == 1


def test_generalize_examples_does_not_credit_ineligible_negatives():
    examples = [
        dict(id="p1", polarity="positive", eligible=True, values=dict(x=1.0)),
        dict(id="p2", polarity="positive", eligible=True, values=dict(x=1.0)),
        *[
            dict(id=f"n{i}", polarity="negative", eligible=False, values=dict(x=1.0))
            for i in range(10)
        ],
    ]
    result = second_summary.generalize_examples(examples, ["x"])
    cov = result["candidate_coverage"]
    assert cov["positive_matched"] == 2
    assert cov["negative_defined"] == 0
    assert cov["negative_ineligible"] == 10
    assert cov["negative_matched"] == 0
    # Feature entry has no evaluable negatives, so separation is None (not fake separation).
    assert result["features"][0]["separation"] is None


def test_generalize_examples_preserves_evaluable_negatives_when_adding_clauses():
    examples = [
        dict(id="p1", polarity="positive", values=dict(price_low_class_15=1.0, mom_60=-2.0)),
        dict(id="p2", polarity="positive", values=dict(price_low_class_15=1.0, mom_60=2.0)),
        dict(id="n1", polarity="negative", values=dict(price_low_class_15=0.0, mom_60=None)),
        dict(id="n2", polarity="negative", values=dict(price_low_class_15=1.0, mom_60=None)),
    ]
    result = second_summary.generalize_examples(
        examples,
        ["price_low_class_15", "mom_60"],
        discrete_names={"price_low_class_15"},
    )
    assert result["candidate_condition"] == "price_low_class_15 = 1"
    cov = result["candidate_coverage"]
    assert cov["positive_matched"] == 2
    assert cov["negative_defined"] == 2
    assert cov["negative_matched"] == 1

    # Reversed-ranking case: mom_60 = 1.0 scores 1.0 on positives alone while price_low_class_15
    # scores 0.5 with 2 evaluable negatives. Seed selection must prefer the evaluable-negative seed.
    reversed_examples = [
        dict(id="p1", polarity="positive", values=dict(price_low_class_15=1.0, mom_60=1.0)),
        dict(id="p2", polarity="positive", values=dict(price_low_class_15=1.0, mom_60=1.0)),
        dict(id="n1", polarity="negative", values=dict(price_low_class_15=0.0, mom_60=None)),
        dict(id="n2", polarity="negative", values=dict(price_low_class_15=1.0, mom_60=None)),
    ]
    rev_result = second_summary.generalize_examples(
        reversed_examples,
        ["price_low_class_15", "mom_60"],
        discrete_names={"price_low_class_15"},
    )
    assert rev_result["candidate_condition"] == "price_low_class_15 = 1"
    assert rev_result["candidate_coverage"]["negative_defined"] == 2
    assert rev_result["candidate_coverage"]["negative_matched"] == 1
