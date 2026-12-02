from datetime import date

import numpy as np
import pytest
from backtest_runner.gc_development import annual_edition
from backtest_runner.source_edition import validate_edition
from strategy_core import continuous_policy as p
from strategy_core import reference_calendar as rc


def test_paired_switches_boundaries_signed_momentum_and_missingness():
    index = np.arange(7)
    base = dict(
        end_ns=index * 60,
        instrument_id=np.full(7, 11),
        eligible=np.ones(7, bool),
        observed=np.array([1, 1, 1, 1, 1, 0, 1], bool),
    )
    direction = np.array([1, -1, 1, -1, 1, 1, 1])
    values = (
        direction,
        np.array([1, -1, 1, -1, -1, 1, 1]),
        direction,
        np.array([1, 2, 0.9, -0.2, 2, 1, np.nan]),
        np.array([0, -3, 4, 3, 2, 3, 1]),
    )
    rows, used = p.feature_rows(base, index, values)
    assert list(used) == [0, 1, 2, 3, 4]
    results = {s.name: s.evaluate(rows) for s in p.variants()}
    assert list(results["control"][0]) == [1, -1, 1, -1, 0]
    assert list(results["distance"][0]) == [1, -1, 0, 0, 0]
    assert list(results["rsi_change"][0]) == [0, -1, 1, 0, 0]
    assert list(results["both"][0]) == [0, -1, 0, 0, 0]
    for name, (_, score) in results.items():
        assert len(score) == 5 and np.isfinite(score).all(), name
    np.testing.assert_allclose(
        results["both"][1],
        results["distance"][1] + results["rsi_change"][1] - results["control"][1],
    )
    assert p.variants("off", "on") == [p.Switches(False, True)]
    forward = np.array([1, -1, 0, np.nan, 14])
    stats = p.diagnostics(rows, forward, p.variants())
    assert stats["all"]["count"] == 3 and stats["short"]["count"] == 1
    assert stats["all"]["mean_signed_ticks"] == 2 / 3


def test_horizon_uses_scheduled_slots_and_excludes_identity_change_and_masked_ends():
    n = 305
    base = dict(
        slot_ordinal=np.arange(n),
        end_ns=np.arange(n) * 1000,
        instrument_id=np.ones(n, int),
        observed=np.ones(n, bool),
        close=np.arange(n) * 10,
    )
    base["end_ns"][100:] += 10**9
    base["instrument_id"][301] = 2
    flags = np.zeros(n, int)
    flags[4:] = 32
    result = p.forward_ticks(base, np.arange(5), flags, 10)
    np.testing.assert_equal(result, [300, np.nan, np.nan, np.nan, np.nan])
    flags[-1] = 0
    with pytest.raises(ValueError, match="same-session"):
        p.forward_ticks(base, np.array([304]), flags, 10)


def test_paired_resampling_includes_zero_signal_dates_and_weights_pooled_minutes():
    def day(n, cents):
        cost = {"control": 0, "distance": cents}
        return dict(common_minutes=n, base=cost, stress=cost)

    years = {2020: [day(10, 500), day(10, 0)], 2022: [day(80, -500)]}
    out = p.contrasts(years, p.variants("both", "off"))["base.distance-control"]
    assert out["2020"]["dollars_per_common_minute"] == 0.25
    assert out["pooled"]["dollars_per_common_minute"] == 0
    assert out["2022"]["ci95"] == [-0.0625, -0.0625]


def test_annual_edition_uses_reference_terms_delivery_evidence_and_calendar():
    with pytest.raises(ValueError, match="development year"):
        annual_edition(2023)
    e = annual_edition(2022)
    _, _, _, dates = validate_edition(e)
    assert len(dates) == 251 and len(e["deliveries"]) == 7 and e["calendar_edition"] == rc.edition()
    assert e["tick_size_fixed"] == 100_000_000 and e["multiplier"] == 100
    example = e["deliveries"]["GCZ2"]
    assert example["exclude_from"] == "2022-11-24" and example["first_notice"] == "2022-11-30"
    assert dates[0].trade_date == date(2022, 1, 3)


def test_warmed_delivery_features_match_chunked_input_and_price_size_scaling():
    from strategy_core.market import SECOND

    tick = 100_000_000
    idx = np.arange(30_000)
    # Oscillating prices with an advancing center create distinct confirmed highs and lows.
    prices = (18000 + np.rint(400 * np.sin(idx / 450) + idx / 19).astype("i8")) * tick
    dense = np.column_stack((prices, prices, prices, prices, np.ones_like(idx), np.zeros_like(idx)))
    dense[601:610] = 0

    def sample(scale, chunk):
        stream = p.DeliveryHistory(tick * scale)
        rows = dense.copy()
        rows[:, :4] *= scale
        rows[:, 4] *= scale
        result = []
        for offset in (0, 15_000):
            ends = (idx[:15_000] + offset + 1 + (3600 if offset else 0)) * SECOND
            result.append(
                stream.consume(
                    rows[offset : offset + 15_000],
                    ends,
                    offset + 1,
                    np.arange(59, 15_000, 60),
                    chunk_size=chunk,
                )
            )
        return np.concatenate(result, axis=1)

    bulk = sample(1, 8192)
    assert np.isfinite(bulk[3]).any() and np.isfinite(bulk[4]).any()
    np.testing.assert_allclose(bulk, sample(1, 197), rtol=0, atol=0)
    np.testing.assert_allclose(bulk, sample(2, 197), rtol=1e-12, atol=1e-12)


def test_week_blocks_keep_adjacent_dates_together():
    settings = p.variants("both", "off")
    days = []
    for day, gain in (("2020-12-28", 100), ("2020-12-29", -100), ("2020-12-21", 0)):
        net = {"control": 0, "distance": gain}
        days.append(dict(day=day, common_minutes=1, base=net, stress=net))
    assert p.contrasts({2020: days}, settings, weekly=True)["base.distance-control"]["2020"][
        "ci95"
    ] == [0, 0]
    assert p.contrasts({2020: days}, settings)["base.distance-control"]["2020"]["ci95"][1] > 0
