"""Exploration studies on a small synthetic panel stored the way a real one is."""

import json
from datetime import date
from types import SimpleNamespace

import numpy as np
import pytest
from backtest_runner import panel, studies
from test_panel import available, scanned_days


def stored(folder, product, seed, fake_years=False):
    """A two-month synthetic panel on disk. With `fake_years` its dates are relabelled so
    that four clearing dates stand for each year from 2010, enough for eras and folds."""
    scanned = scanned_days(product, date(2021, 3, 1), date(2021, 4, 30), seed)
    for item in scanned:
        item["front"], item["gap"] = "2021-06", 0.0
    frame, counts = panel.base_frame(product, scanned, available(scanned))
    inputs, input_specs = panel.features(product, frame)
    outcomes, outcome_specs, _ = panel.labels(frame)
    rng = np.random.default_rng(seed)
    inputs["planted"] = (outcomes["fwd_15"] + rng.normal(0, 1.0, len(frame["date"]))).astype(
        np.float32
    )
    inputs["noise"] = rng.normal(0, 1.0, len(frame["date"])).astype(np.float32)
    input_specs += [dict(name=n, unit="ratio", description="test") for n in ("planted", "noise")]
    if fake_years:
        _order, row = np.unique(frame["date"], return_inverse=True)
        frame["date"] = ((2010 + row // 4) * 10000 + 101 + row % 4).astype(np.int32)
    for part, columns in (("base", frame), ("features", inputs), ("labels", outcomes)):
        (folder / part).mkdir(parents=True)
        for name, values in columns.items():
            np.save(folder / part / f"{name}.npy", values)
    manifest = dict(
        product=product,
        panel_id=f"test-{product}",
        start="2021-03-01",
        end="2021-04-30",
        features=input_specs,
        labels=outcome_specs,
        **counts,
    )
    (folder / "manifest.json").write_text(json.dumps(manifest))
    return panel.Panel(folder)


@pytest.fixture(scope="module")
def panels(tmp_path_factory):
    root = tmp_path_factory.mktemp("panels")
    return [stored(root / "GC", "GC", 3, True), stored(root / "CL", "CL", 4, True)]


def test_cost_is_expressed_against_the_move_over_each_horizon(panels):
    found = studies.cost_map(panels)
    rows = {r["product"]: r for r in found["by_product"]}
    assert set(rows) == {"GC", "CL"}
    # GC: two ticks of slippage and $5 of fees at $10 a tick.
    assert rows["GC"]["cost_ticks"] == pytest.approx(2.5)
    assert rows["GC"]["ratio_5"] > rows["GC"]["ratio_60"] > rows["GC"]["ratio_1380"] > 0
    assert rows["GC"]["ratio_5"] == pytest.approx(rows["GC"]["ratio_60"] * np.sqrt(12), rel=0.05)


def test_the_spread_cost_is_never_below_the_base_and_a_later_entry_shifts_the_result(panels):
    gold = panels[0]
    base, wide = studies.cost_ticks(gold), studies.cost_ticks(gold, "spread")
    known = ~np.isnan(wide)
    assert (wide[known] >= base[known] - 1e-12).all()
    busy = np.asarray(gold.feature("vol_ticks")) * studies.SPREAD_OVER_VOL["GC"] > 1
    assert busy.any() and (wide[busy & known] > base[busy & known]).all()
    with pytest.raises(ValueError, match="cost model"):
        studies.cost_ticks(gold, "free")
    rows = studies._rows(gold, 5)
    assert not studies._entry_shift(gold, rows, 15, "close").any()
    shift = studies._entry_shift(gold, rows, 15, "next_open")
    expected = np.asarray(gold.label("next_open"))[rows] / np.sqrt(15)
    assert np.allclose(shift, expected, equal_nan=True)
    with pytest.raises(ValueError, match="entry"):
        studies._entry_shift(gold, rows, 15, "midpoint")


def test_a_bracket_at_the_close_equals_the_stored_label_and_a_later_entry_shifts_it(panels):
    gold = panels[0]
    rows = studies._rows(gold, 5)
    side = np.where(np.arange(len(rows)) % 2, 1.0, -1.0)
    result, ending, last, gap = studies._bracket(gold, rows, side, 15, "close")
    move = np.where(side > 0, gold.label("long_move_15")[rows], gold.label("short_move_15")[rows])
    hit = np.where(side > 0, gold.label("long_hit_15")[rows], gold.label("short_hit_15")[rows])
    known = ~np.isnan(move)
    assert known.sum() > 1000 and np.isnan(result[~known]).all() and (last[~known] == -1).all()
    assert np.allclose(result[known], move[known], atol=1e-4)
    assert np.array_equal(ending[known], hit[known])
    assert ((last[known] > rows[known]) & (last[known] <= rows[known] + 15)).all()
    # Inside the bracket a later entry changes the result by the distance between the two
    # entry prices and nothing else.
    later, same, _, _ = studies._bracket(gold, rows, side, 15, "next_open")
    shift = side * studies._entry_shift(gold, rows, 15, "next_open")
    inside = known & (shift > -0.9) & (shift < 1.9)
    assert inside.sum() > 1000 and np.array_equal(same[inside], ending[inside])
    assert np.allclose(later[inside], result[inside] - shift[inside], atol=1e-4)
    assert np.isnan(studies._bracket(gold, rows, np.zeros(len(rows)), 15, "close")[0]).all()
    with pytest.raises(ValueError, match="entry"):
        studies._bracket(gold, rows, side, 15, "midpoint")
    # A stop filled at the gap is never better than one filled at its level, and differs
    # exactly where the stop's minute opened beyond it.
    worse, _, _, again = studies._bracket(gold, rows, side, 15, "close", "gap")
    assert np.array_equal(again, gap, equal_nan=True) and (gap[known] >= 0).all()
    assert np.allclose(worse[known], result[known] - gap[known], atol=1e-9)
    assert (gap[known & (ending != -1)] == 0).all()
    with pytest.raises(ValueError, match="stops"):
        studies._bracket(gold, rows, side, 15, "close", "market")
    assert studies._rows(gold, 5, 3)[0] % 5 == 3 and len(studies._rows(gold, 5, 3)) > 1000


def test_training_stops_two_clearing_dates_before_the_test_year(panels):
    dates = np.asarray(panels[0].base("date"))
    seen = list(studies._folds(dates, 2014))
    assert [year for _, year in seen] == sorted(year for _, year in seen) and len(seen) > 3
    for train, year in seen:
        earlier = np.unique(dates[dates // 10000 < year])
        assert dates[train].max() == earlier[-3]  # the last two earlier dates are left out
        assert train.sum() == (dates <= earlier[-3]).sum()


def test_the_ledger_holds_one_position_a_product_and_its_drawdown_ignores_product_order():
    product = np.array(["A", "A", "A", "B", "B"])
    rows, last = np.array([0, 5, 20, 0, 30]), np.array([10, 15, 25, 8, 40])
    usd = np.array([-100.0, 999.0, 50.0, -100.0, 200.0])
    dates = np.array([20200102, 20200102, 20200103, 20200102, 20200103])
    take = np.ones(5, bool)
    book, held = studies._ledger(product, rows, last, take, usd, dates)
    assert held.tolist() == [True, False, True, True, True]
    assert book["A"]["trades"] == 2 and book["A"]["net_usd"] == -50.0  # row 5 was skipped
    assert book["B"]["trades"] == 2 and book["B"]["net_usd"] == 100.0
    assert book["all"]["trades"] == 4 and book["all"]["net_usd"] == 50.0
    assert book["all"]["daily_drawdown_usd"] == 200.0  # both losses fall on the first date
    assert book["all"]["by_year"] == {2020: 50.0}
    order = np.array([3, 4, 0, 1, 2])
    flipped, _ = studies._ledger(
        product[order], rows[order], last[order], take, usd[order], dates[order]
    )
    assert flipped["all"] == book["all"]
    none, _ = studies._ledger(product, rows, last, np.zeros(5, bool), usd, dates)
    assert none["all"]["trades"] == 0 and none["all"]["daily_drawdown_usd"] == 0.0


def test_peers_are_matched_on_the_minute_and_recorded_in_the_manifest(tmp_path, monkeypatch):
    gold, crude = stored(tmp_path / "GC", "GC", 3), stored(tmp_path / "CL", "CL", 4)
    monkeypatch.setattr(panel, "PEERS", {"GC": ("CL",)})
    added = panel.add_peers([gold.folder, crude.folder])
    assert added == {"GC": ["peer_cl_mom_5", "peer_cl_mom_15", "peer_cl_mom_60"], "CL": []}
    again = panel.Panel(gold.folder)
    assert again.manifest["peers"] == {"CL": "test-CL"}
    assert panel.Panel(crude.folder).manifest["peers"] == {}
    # A fit on one product can be held to the inputs several products share.
    shared = studies._inputs([again, crude])
    assert "peer_cl_mom_15" in studies._inputs([again]) and "peer_cl_mom_15" not in shared
    assert studies._inputs([again], shared) == shared
    with pytest.raises(ValueError, match=r"Inputs not in every panel.*peer_cl_mom_15"):
        studies._inputs([crude], [*shared, "peer_cl_mom_15"])
    assert "peer_cl_mom_15" in again.feature_names
    mine, theirs = np.asarray(again.base("end_ns")), np.asarray(crude.base("end_ns"))
    shared, here, there = np.intersect1d(mine, theirs, return_indices=True)
    assert len(shared) > 10_000
    assert np.array_equal(
        np.asarray(again.feature("peer_cl_mom_15"))[here],
        np.asarray(crude.feature("mom_15"))[there],
        equal_nan=True,
    )
    assert not list(gold.folder.glob("*.partial"))


def fake_run(offset, daily, seed=7, product="NQ"):
    """A stored bracket summary reduced to what the robustness check reads."""
    dates, n, net, held, usd = zip(*daily, strict=True)
    return dict(
        offset=offset,
        seed=seed,
        folds=[dict(test_year=y) for y in range(2015, 2023)],
        inputs=["mom_240", "mom_60"],
        daily={product: dict(date=dates, n=n, net=net, ledger_n=held, ledger_usd=usd)},
        by_product={product: dict(stop_gap_share=0.1, stop_gap_units=0.02)},
    )


def test_the_robustness_marks_pool_offsets_by_date_and_need_every_mark():
    years = range(2015, 2023)
    steady = [
        fake_run(o, [(y * 10000 + 100 * m + 5, 4, 0.4, 2, 50.0) for y in years for m in (2, 6, 9)])
        for o in range(15)
    ]
    found = studies._pooled(steady, "NQ")
    assert found["pooled"]["rows"] == 15 * 24 * 4 and found["pooled"]["dates"] == 24
    assert found["pooled"]["mean"] == pytest.approx(0.1) and found["usd_per_trade"] == 25.0
    assert set(found["by_year"]) == set(years) and found["without_best_year"] == pytest.approx(0.1)
    assert found["runs"][3]["offset"] == 3 and found["runs"][3]["usd_per_trade"] == 25.0
    marks = studies._marks(found)
    assert (marks["offsets_positive"], marks["ledgers_positive"]) == (15, 15)
    assert marks["years_positive"] == 8 and marks["positive_without_best_year"]
    rng = np.random.default_rng(5)

    def noisy(o, lift, bad_years=()):
        rows = []
        for y in years:
            for m in range(1, 13):
                net = 4 * (lift + rng.normal(0, 0.05)) * (-1 if y in bad_years else 1)
                rows.append((y * 10000 + 100 * m + 5, 4, net, 2, 100 * net))
        return fake_run(o, rows)

    good = studies._marks(studies._pooled([noisy(o, 0.1) for o in range(15)], "NQ"))
    assert good["passed"] and good["pooled_above_two_se"] and good["years_positive"] == 8
    # Three losing years of eight fail the year mark though the mean stays positive.
    thin = studies._pooled([noisy(o, 0.1, (2016, 2018, 2019)) for o in range(15)], "NQ")
    assert thin["pooled"]["mean"] > 0 and studies._marks(thin)["years_positive"] == 5
    assert not studies._marks(thin)["passed"]
    # Four losing offsets of fifteen fail the offset marks.
    mixed = [noisy(o, -0.02 if o < 4 else 0.1) for o in range(15)]
    marks = studies._marks(studies._pooled(mixed, "NQ"))
    assert marks["offsets_positive"] == 11 and marks["ledgers_positive"] == 11
    assert not marks["passed"]
    # One year carrying everything fails once that year is set aside.
    one = [
        fake_run(o, [(y * 10000 + 105, 4, 9.0 if y == 2021 else -0.1, 2, 1.0) for y in years])
        for o in range(15)
    ]
    carried = studies._pooled(one, "NQ")
    assert carried["best_year"] == 2021 and carried["without_best_year"] < 0
    assert not studies._marks(carried)["positive_without_best_year"]
    # A year without a decision is listed and is not positive. No trade, no amount a trade.
    short = [
        fake_run(o, [(y * 10000 + 105, 4, 0.4, 0, 0.0) for y in years if y < 2021])
        for o in range(15)
    ]
    found = studies._pooled(short, "NQ")
    assert set(found["by_year"]) == set(years) and np.isnan(found["by_year"][2022])
    assert studies._marks(found)["years_positive"] == 6 and np.isnan(found["usd_per_trade"])
    assert studies._marks(found)["ledgers_positive"] == 0


def test_a_study_is_identified_by_its_ordered_products_and_exact_options(panels, tmp_path):
    gold, crude = panels
    one = studies._identity("bracket", [gold, crude], dict(horizon=60))
    assert one["panels"] == [["GC", "test-GC"], ["CL", "test-CL"]]
    ids = {
        studies._study_id(studies._identity("bracket", order, options))
        for order in ([gold, crude], [crude, gold], [gold])
        for options in (dict(horizon=60), dict(horizon=60, offset=0))
    }
    assert len(ids) == 6  # the order of the products and every option count
    with pytest.raises(ValueError, match="once"):
        studies._identity("bracket", [gold, gold], {})
    assert studies.stored("bracket", [gold], tmp_path, horizon=60) is None
    folder = tmp_path / f"bracket-{studies._study_id(one)[:12]}"
    folder.mkdir()
    (folder / "summary.json").write_text(json.dumps(one | dict(found=True)))
    assert studies.stored("bracket", [gold, crude], tmp_path, horizon=60)["found"]
    # A summary in the right folder that does not carry the same identity is refused.
    (folder / "summary.json").write_text(json.dumps(one | dict(code="other")))
    with pytest.raises(ValueError, match="was not made by this study"):
        studies.stored("bracket", [gold, crude], tmp_path, horizon=60)


def test_a_study_made_with_other_contract_terms_or_bracket_distances_is_another_study(
    panels, monkeypatch
):
    def study_id():
        return studies._study_id(studies._identity("bracket", panels, dict(horizon=60)))

    first = study_id()
    assert studies._identity("bracket", panels, {})["terms"] == dict(
        stop=1.0, target=2.0, multipliers=dict(GC=100.0, CL=1000.0)
    )
    monkeypatch.setattr(studies.research, "TARGET", 3.0)
    second = study_id()
    monkeypatch.setattr(studies, "_multiplier", lambda product: 50.0)
    assert len({first, second, study_id()}) == 3


def keep(out, panels, options, summary):
    """Store a bracket summary the way `run` does."""
    identity = studies._identity("bracket", panels, options)
    folder = out / f"bracket-{studies._study_id(identity)[:12]}"
    folder.mkdir(exist_ok=True)
    (folder / "summary.json").write_text(json.dumps(identity | summary))


def test_the_robustness_check_reads_only_the_declared_runs(tmp_path):
    span = dict(start="2010-06-07", end="2022-12-31")
    six = [
        SimpleNamespace(
            product=name,
            manifest=dict(panel_id=f"test-{name}", **span),
            feature_names=["mom_240", "mom_60", *(["own"] if name == "NQ" else [])],
        )
        for name in studies.ROBUST_PRODUCTS
    ]
    nq = six[1]
    # Every run is held to the inputs all six panels share, not NQ's own extra one.
    runs = studies.robust_runs("NQ", list(studies.ROBUST_PRODUCTS), studies._inputs(six))
    assert len(runs) == 4 * 15 + 4 and all(r[2]["inputs"] == ["mom_240", "mom_60"] for r in runs)
    assert sum(names == ["NQ"] for _, names, _ in runs) == 49
    with pytest.raises(ValueError, match="64 bracket runs are not stored") as missing:
        studies.robustness(six, root="/panels", out=tmp_path)
    wanted = "research study bracket ES NQ CL GC ZN 6E --horizon 60 --entry next_open --cost base"
    wanted += " --stops gap --offset 14 --seed 7 --inputs-of ES NQ CL GC ZN 6E"
    wanted += f" --panels /panels --out {tmp_path}"
    assert wanted in str(missing.value).splitlines()
    assert "research study bracket NQ --horizon 240" in str(missing.value)

    def days(net):
        return [
            (y * 10000 + 100 * m + 5, 4, net + 0.01 * m, 2, 100 * net)
            for y in range(2015, 2023)
            for m in range(1, 13)
        ]

    # The six-product fit loses and the fit on NQ alone gains.
    for label, names, options in runs:
        by_name = {p.product: p for p in six}
        found = fake_run(
            options["offset"], days(-0.5 if label == "pooled" else 0.5), options["seed"]
        )
        for other in names:
            found["daily"][other] = found["daily"]["NQ"]
            found["by_product"][other] = found["by_product"]["NQ"]
        keep(tmp_path, [by_name[n] for n in names], options, found)
    found = studies.robustness(six, out=tmp_path)
    assert found["marks"]["alone"]["passed"] and not found["marks"]["pooled"]["passed"]
    assert not found["passed"] and found["products"] == list(studies.ROBUST_PRODUCTS)
    assert len(found["reported"]["seeds"]) == 5 and set(found["reported"]["other_products"]) == {
        "ES",
        "CL",
        "GC",
        "ZN",
        "6E",
    }
    # Asking again with NQ alone, or in another order, cannot stand in for the six-product fit.
    for other in ([nq], six[::-1], six[:5]):
        with pytest.raises(ValueError, match="declared products in order: ES NQ CL GC ZN 6E"):
            studies.robustness(other, out=tmp_path)
    with pytest.raises(ValueError, match="Choose the product"):
        studies.robustness(six, product="HG", out=tmp_path)
    # A shorter panel, a run without every test year and unequal inputs are refused.
    cut = [
        SimpleNamespace(
            product=p.product,
            manifest=p.manifest | dict(end="2020-12-31"),
            feature_names=p.feature_names,
        )
        for p in six
    ]
    with pytest.raises(ValueError, match="ES panel does not cover the development period"):
        studies.robustness(cut, out=tmp_path)
    label, names, options = runs[20]
    assert (label, names) == ("alone", ["NQ"])
    keep(tmp_path, [nq], options, fake_run(5, days(0.5)) | dict(inputs=["mom_60"]))
    with pytest.raises(ValueError, match="did not use the declared inputs"):
        studies.robustness(six, out=tmp_path)
    keep(tmp_path, [nq], options, fake_run(5, days(0.5)) | dict(folds=[dict(test_year=2015)]))
    with pytest.raises(ValueError, match="alone run does not hold the test years"):
        studies.robustness(six, out=tmp_path)


def test_the_screen_passes_a_planted_input_and_not_noise(panels):
    found = studies.screen(panels, every=1, resamples=100, only=("planted", "noise", "mom_15"))
    rows = {(r["feature"], r["label"]): r for r in found["rows"]}
    planted, noise = rows[("planted", "fwd_15")], rows[("noise", "fwd_15")]
    assert planted["ic"] > 0.5 and planted["passed"]
    assert abs(noise["ic"]) < 0.05 and not noise["passed"]
    assert set(planted["products"]) == {"GC", "CL"} and len(planted["eras"]) == 3
    assert found["pairs_tested"] == len(found["rows"]) and "Declared" not in found["declared"]
    assert ("planted", "fwd_15") in {(r["feature"], r["label"]) for r in found["passed"]}


def test_an_event_study_measures_moves_around_scheduled_times(panels):
    found = studies.event_study(panels)
    rows = {(r["product"], r["event"]): r for r in found["rows"]}
    opened = rows[("GC", "nyse_open")]
    assert 30 <= opened["occurrences"] <= 44  # one per New York trading day in two months
    assert ("CL", "eia_petroleum") not in rows  # under the 30-occurrence minimum
    assert opened["abs_0_5"] > 0 and abs(opened["continuation_5_30"]) <= 1
    assert ("GC", "eia_petroleum") not in rows  # the petroleum report applies to energy only


@pytest.mark.slow
def test_models_walk_forward_and_report_against_their_baselines(tmp_path):
    made = [stored(tmp_path / "GC", "GC", 3, fake_years=True)]
    vol = studies.volatility_model(made, horizon=15, every=5, first_test=2018)
    assert [f["test_year"] for f in vol["folds"]] == sorted(f["test_year"] for f in vol["folds"])
    assert vol["folds"] and all(f["test_year"] >= 2018 for f in vol["folds"])
    assert set(vol["mean"]) == {
        "r2_clock",
        "r2_model",
        "r2_model_without_calendar",
        "r2_model_over_clock",
    }
    direction = studies.direction_model(made, horizon=15, every=5, first_test=2018)
    assert direction["folds"] and isinstance(direction["passed"], bool)
    assert direction["out_of_sample_ic"]["dates"] > 0
    bracket = studies.bracket_model(
        made, horizon=15, every=5, first_test=2018, entry="next_open", cost_model="spread"
    )
    assert bracket["entry"] == "next_open" and set(bracket["by_product"]) == {"GC"}
    assert bracket["cost_model"] == "spread" and direction["cost_model"] == "base"
    json.dumps(bracket, default=float)  # a summary holds only plain values
    assert (bracket["offset"], bracket["seed"], bracket["stops"]) == (0, 7, "level")
    daily = bracket["daily"]["GC"]
    assert sum(daily["n"]) == bracket["policy"]["rows"]
    assert sum(daily["net"]) == pytest.approx(bracket["policy"]["mean"] * bracket["policy"]["rows"])
    assert sum(daily["ledger_n"]) == bracket["ledger"]["GC"]["trades"]
    assert sum(daily["ledger_usd"]) == pytest.approx(bracket["ledger"]["GC"]["net_usd"])
    assert 0 <= bracket["by_product"]["GC"]["stop_gap_share"] <= 1
    moved = studies.bracket_model(
        made,
        horizon=15,
        every=5,
        first_test=2018,
        offset=2,
        seed=11,
        stops="gap",
        inputs=["mom_15", "mom_60", "mom_240"],
    )
    assert moved["inputs"] == ["mom_15", "mom_240", "mom_60"]
    assert bracket["inputs"] == sorted(made[0].feature_names)
    assert (moved["offset"], moved["seed"], moved["stops"]) == (2, 11, "gap")
    assert moved["rule"]["rows"] != bracket["rule"]["rows"] or moved["rule"] != bracket["rule"]
    book = bracket["ledger"]
    assert set(book) == {"GC", "all"} and book["all"]["trades"] == book["GC"]["trades"]
    assert book["GC"]["trades"] <= bracket["policy"]["rows"]  # one position at a time
    assert book["all"]["daily_drawdown_usd"] >= 0 and book["GC"]["drawdown_usd"] >= 0
    assert all(0 <= f["strong_share"] <= 1 for f in direction["folds"])
    assert "training rows" in direction["declared"]
    assert bracket["folds"] and isinstance(bracket["passed"], bool)
    # A rule trade pays its cost: the net result is the gross result less a positive charge.
    assert bracket["rule"]["mean"] < bracket["rule"]["gross"]
    assert 0 <= bracket["policy"]["share_of_rule_trades"] <= 1
