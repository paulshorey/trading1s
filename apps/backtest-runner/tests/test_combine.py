"""The rule registry and the `combine` study on small synthetic panels."""

import fcntl
import json
import os
import shutil
import threading

import numpy as np
import pytest
from backtest_runner import combine, panel, studies
from backtest_runner import rules as registry
from backtest_runner.panel_chart import CUTOFF_NS
from test_studies import stored


def planted_catalog():
    """The tried rules, plus a side rule on an input planted to lead the move, one on
    noise and one on momentum."""
    return (
        *registry.TRIED,
        registry.side("planted", "Planted", "test", ["planted"]),
        registry.side("noise", "Noise", "test", ["noise"]),
        registry.side("mom_60", "1-hour momentum", "momentum", ["mom_60"]),
    )


@pytest.fixture(scope="module")
def panels(tmp_path_factory):
    root = tmp_path_factory.mktemp("panels")
    built = [
        stored(root / "GC-development-a", "GC", 3, True),
        stored(root / "CL-development-b", "CL", 4, True),
    ]
    updated = []
    for p in built:
        dates = np.load(p.folder / "base/date.npy").copy()
        # Keep the synthetic 2010 dates on or after the 2010-06-07 development start.
        dates[dates < 20100607] += 600
        np.save(p.folder / "base/date.npy", dates)
        last_y = int(dates.max()) // 10000
        manifest = p.manifest | dict(
            period="development", start="2010-06-07", end=f"{last_y}-12-31", rolls=[]
        )
        (p.folder / "manifest.json").write_text(json.dumps(manifest))
        updated.append(panel.Panel(p.folder))
    return root, updated


def years_of(built):
    """Test years every synthetic panel covers, from 2012 (four dates stand for a year)."""
    last = min(int(np.asarray(p.base("date")).max()) // 10000 for p in built)
    return dict(first_test=2012, last_test=last)


def test_the_registry_switches_on_only_open_panel_side_rules():
    on = registry.switched_on()
    assert len(on) == 16 and all(r["layer"] == "panel" and r["kind"] == "side" for r in on)
    assert all(r["switch"] == "off" for r in registry.TRIED)
    assert {r["state"] for r in registry.TRIED} >= {"lost", "failed", "unconfirmed", "base"}
    closed = registry.by_id()["trend_filtered_nq"] | dict(switch="on")
    engine = registry.by_id()["simulator"] | dict(switch="on", state="candidate")
    for rule in (closed, engine):
        with pytest.raises(ValueError, match="cannot be on"):
            registry.check([rule])
    with pytest.raises(ValueError, match="twice"):
        registry.check([on[0], on[0]])
    with pytest.raises(ValueError, match="No rule"):
        combine.chosen_rules(["mom_60", "nothing"])
    for off in ("trend_filtered_nq", "trend"):
        with pytest.raises(ValueError, match="switched off"):
            combine.chosen_rules(["mom_60", off])
    with pytest.raises(ValueError, match="state"):
        registry.check([on[0] | dict(state="faild")])
    with pytest.raises(ValueError, match="at least 100"):
        combine.plan(draws=0)


class _Panel:
    def __init__(self, columns):
        self.columns = columns
        self.manifest = dict(features=[dict(name=n) for n in columns])

    def feature(self, name):
        return self.columns[name]


def test_a_rule_gives_a_side_by_sign_agreement_or_the_mean_of_a_pattern():
    panel = _Panel(
        dict(
            rsi_15=np.array([60.0, 40.0, 50.0, np.nan]),
            high_step_60=np.array([1.0, -1.0, 1.0, 1.0]),
            low_step_60=np.array([1.0, -1.0, -1.0, np.nan]),
            peer_es_mom_60=np.array([1.0, -2.0, np.nan, np.nan]),
            peer_zn_mom_60=np.array([-0.5, 1.0, -1.0, np.nan]),
        )
    )
    rows = np.arange(4)
    rule = registry.by_id()
    assert registry.sides(rule["rsi_15"], panel, rows).tolist()[:3] == [1, -1, 0]
    assert np.isnan(registry.sides(rule["rsi_15"], panel, rows)[3])
    steps = registry.sides(rule["steps_60"], panel, rows)
    assert steps[:3].tolist() == [1, -1, 0] and np.isnan(steps[3])
    peers = registry.sides(rule["peer_mom_60"], panel, rows)
    assert peers[:3].tolist() == [1, -1, -1] and np.isnan(peers[3])
    assert np.isnan(registry.sides(rule["mom_60"], panel, rows)).all()  # input absent


def test_the_search_lists_singles_all_agree_groups_and_optional_votes():
    found = combine.combinations(["a", "b", "c"])
    assert [name for name, _, _ in found] == [
        "one:a",
        "one:b",
        "one:c",
        "all:a+b",
        "all:a+c",
        "all:b+c",
        "all:a+b+c",
    ]
    assert len(combine.combinations(list("abcd"), votes=True)) == 4 + 6 + 4 + 4
    a, b, c = np.array([1.0, 1, -1, np.nan]), np.array([1.0, -1, -1, 1]), np.array([1.0, 1, 0, 1])
    assert combine.combined("all", [a, b]).tolist()[:3] == [1, 0, -1]
    assert combine.combined("vote", [a, b, c]).tolist()[:3] == [1, 1, -1]
    # Two against one, two with an abstention, both sides, and a split with an abstention.
    votes = [np.array(v, float) for v in ([1, 1, -1, -1, 1], [-1, 0, 1, 0, -1], [1, 1, -1, -1, 0])]
    assert combine.combined("vote", votes).tolist() == [1, 1, -1, -1, 0]
    assert np.isnan(combine.combined("all", [a, b])[3])


def test_flipping_dates_turns_each_date_into_the_opposite_side():
    rng = np.random.default_rng(1)
    day = np.repeat(np.arange(6), 5)
    side = rng.choice([-1.0, 0.0, 1.0], len(day))
    long, short = rng.normal(0, 1, len(day)), rng.normal(0, 1, len(day))

    def t(side):
        net = np.where(side > 0, long, np.where(side < 0, short, np.nan))
        taken = ~np.isnan(net)
        mean = net[taken].mean()
        clusters = np.bincount(day[taken], (net - mean)[taken], minlength=6)
        return net[taken].sum() / np.sqrt((clusters**2).sum())

    sums = [s[None, :] for s in combine._sums(side, long, short, day, 6)]
    flip = np.array([[0.0], [1], [0], [1], [1], [0]])
    flipped = side * np.where(np.repeat(flip[:, 0], 5) == 1, -1, 1)
    assert combine._scores(*sums, np.zeros((6, 1)))[0, 0] == pytest.approx(t(side))
    assert combine._scores(*sums, flip)[0, 0] == pytest.approx(t(flipped))


def test_a_planted_rule_clears_the_noise_band_and_noise_does_not(panels):
    _, built = panels
    found = combine.combine(
        built, catalog=planted_catalog(), horizon=15, draws=200, **years_of(built)
    )
    assert found["rules"] == ["planted", "noise", "mom_60"]
    assert found["combinations"] == 7 and len(found["table"]) == 7
    assert found["table"][0]["name"] == "one:planted"
    assert "one:planted" in found["leads"]
    assert not any("noise" in name and "planted" not in name for name in found["leads"])
    band = found["band"]
    assert band["best"]["0.5"] <= band["threshold"] <= band["best"]["0.99"]
    assert set(found["eligible"]) == {"GC", "CL"} and all(found["eligible"]["GC"].values())
    top = found["detail"][0]
    assert set(top["by_product"]) == {"GC", "CL"} and top["screen"] and top["clears_band"]
    assert "t statistic" in found["declared"]
    assert "two date-resampled standard errors" in found["declared"]
    json.dumps(found, allow_nan=False, default=float)


def test_a_run_is_stored_under_its_identity_and_every_combination_is_counted(
    panels, tmp_path, monkeypatch
):
    root, built = panels
    monkeypatch.setattr(registry, "RULES", planted_catalog())
    out = tmp_path / "studies"
    options = dict(horizon=15, draws=100, **years_of(built))
    first = combine.run(["GC", "CL"], root, out, rule_ids=["noise", "planted"], **options)
    assert first["count"] == dict(runs=1, attempted=3, scored=3, distinct=3, unreadable=0)
    summary_path = tmp_path / "studies" / first["folder"].split("/")[-1] / "summary.json"
    summary = json.loads(summary_path.read_text())
    assert summary["count"] == first["count"]
    # Rules are kept in registry order, and the summary carries the whole identity.
    assert summary["options"]["rules"] == ["planted", "noise"]
    identity = studies._identity(
        "combine",
        built,
        combine.DECLARED | options | dict(rules=["planted", "noise"]),
        also=(registry.__file__, combine.__file__),
    )
    assert {k: summary[k] for k in identity} == json.loads(json.dumps(identity))
    again = combine.run(["GC", "CL"], root, out, rule_ids=["planted", "noise", "mom_60"], **options)
    assert again["study_id"] != first["study_id"]
    assert again["count"] == dict(runs=2, attempted=10, scored=10, distinct=7, unreadable=0)
    # An append cut short counts as a run of unknown combinations, and the next run
    # starts on its own line.
    ledger = tmp_path / "combinations.jsonl"
    ledger.write_text(ledger.read_text() + '{"at": "cut')
    third = combine.run(["GC", "CL"], root, out, rule_ids=["planted", "noise"], **options)
    assert third["count"] == dict(runs=4, attempted=13, scored=13, distinct=7, unreadable=1)
    assert third["study_id"] == first["study_id"]
    assert json.loads(ledger.read_text().splitlines()[-1])["study_id"] == first["study_id"]
    assert studies.STUDY.get("combine") is None  # stored study identities are untouched


def test_the_plan_lists_the_search_without_reading_a_panel():
    found = combine.plan()
    assert found["combinations"] == 696 and found["names"][0] == "one:mom_15"
    assert combine.plan(votes=True)["combinations"] == 1256
    assert combine.plan(["mom_240", "mom_60"])["names"] == [
        "one:mom_60",
        "one:mom_240",
        "all:mom_60+mom_240",  # the trend rule
    ]


def test_a_partial_panel_or_a_search_without_trades_is_refused(panels, tmp_path, monkeypatch):
    _, built = panels
    yrs = years_of(built)
    with pytest.raises(ValueError, match="does not cover the test years"):
        combine.combine(built, catalog=planted_catalog(), draws=100, first_test=2012)

    # Partial endpoint years (Dec of first_test or Jan of last_test) must be refused.
    for patch in (
        dict(start=f"{yrs['first_test']}-12-01"),
        dict(end=f"{yrs['last_test']}-01-31"),
    ):
        copy_dir = tmp_path / f"partial-{next(iter(patch))}"
        shutil.copytree(built[0].folder, copy_dir)
        manifest = json.loads((copy_dir / "manifest.json").read_text()) | patch
        (copy_dir / "manifest.json").write_text(json.dumps(manifest))
        with pytest.raises(ValueError, match="does not cover the test years"):
            combine.combine(
                [panel.Panel(copy_dir), built[1]], catalog=planted_catalog(), draws=100, **yrs
            )

    # Missing an interior year must also be refused even when manifest bounds span it.
    gap_dir = tmp_path / "missing-interior"
    shutil.copytree(built[0].folder, gap_dir)
    dates = np.load(gap_dir / "base/date.npy").copy()
    interior = yrs["first_test"] + 1
    assert interior < yrs["last_test"]
    dates[dates // 10000 == interior] = yrs["first_test"] * 10000 + 101
    np.save(gap_dir / "base/date.npy", dates)
    with pytest.raises(ValueError, match="does not cover the test years"):
        combine.combine(
            [panel.Panel(gap_dir), built[1]], catalog=planted_catalog(), draws=100, **yrs
        )

    monkeypatch.setattr(registry, "sides", lambda rule, panel, rows: np.zeros(len(rows)))
    with pytest.raises(ValueError, match="Too little evidence"):
        combine.combine(built, catalog=planted_catalog(), draws=100, **yrs)


def test_constant_return_or_single_date_combination_gets_no_score_and_never_sets_band(
    panels, monkeypatch
):
    # Direct _scores check: one active date, constant per-trade mean, and the asymmetric
    # flipped zero-variance cancellation case (drawn=[-1,-1], flipped=[1e-4,1e-4], flip=[1,1])
    # alongside a genuine scoring combination in the same draw.
    counts = np.array(
        [[5.0, 0, 0, 0], [1.0, 3.0, 2.0, 4.0], [1.0, 1.0, 0.0, 0.0], [1.0, 1.0, 1.0, 1.0]]
    )
    drawn = np.array(
        [[0.5, 0, 0, 0], [0.1, 0.3, 0.2, 0.4], [-1.0, -1.0, 0.0, 0.0], [0.2, -0.1, 0.3, 0.0]]
    )
    flipped = np.array(
        [[0.5, 0, 0, 0], [0.1, 0.3, 0.2, 0.4], [1e-4, 1e-4, 0.0, 0.0], [-0.2, 0.1, -0.3, 0.0]]
    )
    scores = combine._scores(
        drawn, flipped, counts, np.array([[0.0, 1.0], [0.0, 1.0], [0.0, 0.0], [0.0, 0.0]])
    )
    assert np.isnan(scores[:3, 0]).all()
    assert np.isnan(scores[:3, 1]).all()
    assert np.isfinite(scores[3, 0]) and np.isfinite(scores[3, 1])

    # In a full combine run, a constant-return rule alongside an ordinary one must get
    # t=None, cannot become a lead, and cannot inflate the noise-band threshold.
    _, built = panels
    yrs = years_of(built)
    orig_sides = registry.sides
    orig_bracket = studies._bracket
    orig_cost = studies.cost_ticks

    def fake_sides(rule, p, rows):
        if rule["id"] == "planted":
            # Trade only on the first row of each clearing date where we plant a constant net.
            dates = np.asarray(p.base("date"))[rows]
            first = np.r_[True, dates[1:] != dates[:-1]]
            return np.where(first, 1.0, 0.0)
        return orig_sides(rule, p, rows)

    def fake_bracket(p, rows, direction, h, entry, stops):
        gross = orig_bracket(p, rows, direction, h, entry, stops)[0].copy()
        dates = np.asarray(p.base("date"))[rows]
        first = np.r_[True, dates[1:] != dates[:-1]]
        cost = orig_cost(p, "base")[rows] / (
            np.asarray(p.feature("vol_ticks"), np.float64)[rows] * np.sqrt(h)
        )
        # Constant +0.1 net on both long and short for the planted rule's dates.
        gross[first] = 0.1 + cost[first]
        return (gross,)

    monkeypatch.setattr(registry, "sides", fake_sides)
    monkeypatch.setattr(studies, "_bracket", fake_bracket)
    noise_only = combine.combine(
        built,
        rule_ids=["noise"],
        catalog=planted_catalog(),
        horizon=15,
        draws=100,
        **yrs,
    )
    with_const = combine.combine(
        built,
        rule_ids=["planted", "noise"],
        catalog=planted_catalog(),
        horizon=15,
        draws=100,
        **yrs,
    )
    by_name = {row["name"]: row for row in with_const["table"]}
    assert by_name["one:planted"]["trades"] > 0
    assert by_name["one:planted"]["t"] is None
    assert by_name["all:planted+noise"]["t"] is None
    assert "one:planted" not in with_const["leads"]
    assert by_name["one:noise"]["t"] is not None
    # Neither constant-return combination can set or inflate the noise-band threshold.
    assert with_const["band"]["threshold"] == pytest.approx(noise_only["band"]["threshold"])


def test_interrupted_republication_preserves_existing_summary_and_counts_attempted_vs_scored(
    panels, tmp_path, monkeypatch
):
    root, built = panels
    yrs = years_of(built)
    out = tmp_path / "studies"
    monkeypatch.setattr(registry, "RULES", planted_catalog())

    # Make `noise` always abstain so only `one:planted` gets a finite score out of 3 attempted.
    orig_sides = registry.sides

    def quiet_noise(rule, p, rows):
        if rule["id"] == "noise":
            return np.zeros(len(rows))
        return orig_sides(rule, p, rows)

    monkeypatch.setattr(registry, "sides", quiet_noise)
    options = dict(horizon=15, draws=100, **yrs)
    first = combine.run(["GC", "CL"], root, out, rule_ids=["planted", "noise"], **options)
    assert first["count"] == dict(runs=1, attempted=3, scored=1, distinct=3, unreadable=0)
    folder = tmp_path / "studies" / first["folder"].split("/")[-1]
    summary_path = folder / "summary.json"
    original_bytes = summary_path.read_bytes()
    assert json.loads(original_bytes)["count"] == first["count"]

    # Interrupt republication before atomic rename: original bytes must remain intact.
    def boom(src, dst):
        raise OSError("disk interrupted")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disk interrupted"):
        combine.run(["GC", "CL"], root, out, rule_ids=["planted", "noise"], **options)
    assert summary_path.read_bytes() == original_bytes
    assert not list(folder.glob(".partial-*.json"))

    # Retry succeeds and publishes the updated cumulative counts.
    monkeypatch.undo()
    monkeypatch.setattr(registry, "RULES", planted_catalog())
    monkeypatch.setattr(registry, "sides", quiet_noise)
    retry = combine.run(["GC", "CL"], root, out, rule_ids=["planted", "noise"], **options)
    assert retry["count"] == dict(runs=3, attempted=9, scored=3, distinct=3, unreadable=0)
    assert json.loads(summary_path.read_text())["count"] == retry["count"]


def test_sparse_combination_with_empty_product_or_year_emits_strict_json(panels, monkeypatch):
    _, built = panels
    yrs = years_of(built)
    empty_year = yrs["first_test"] + 1
    orig_sides = registry.sides

    def sparse_planted(rule, p, rows):
        if rule["id"] == "planted":
            if p.product == "CL":
                return np.zeros(len(rows))
            values = orig_sides(rule, p, rows).copy()
            years = np.asarray(p.base("date"))[rows] // 10000
            values[years == empty_year] = 0.0
            return values
        return orig_sides(rule, p, rows)

    monkeypatch.setattr(registry, "sides", sparse_planted)
    found = combine.combine(
        built,
        rule_ids=["planted", "noise"],
        catalog=planted_catalog(),
        horizon=15,
        draws=100,
        **yrs,
    )
    # Strict JSON without `default=float` must accept the full summary.
    encoded = json.dumps(found, allow_nan=False)
    decoded = json.loads(encoded)
    planted = next(d for d in decoded["detail"] if d["name"] == "one:planted")
    assert planted["by_product"]["CL"] == dict(mean=None, se=None, rows=0, dates=0)
    assert planted["by_year"][str(empty_year)] == dict(mean=None, se=None, rows=0, dates=0)
    expected_years = [str(y) for y in range(yrs["first_test"], yrs["last_test"] + 1)]
    assert list(planted["by_year"]) == expected_years
    assert list(decoded["eligible"]["GC"]) == expected_years


def test_overlapping_runs_publish_in_ledger_order_and_never_move_counts_backward(
    panels, tmp_path, monkeypatch
):
    root, built = panels
    yrs = years_of(built)
    out = tmp_path / "studies"
    monkeypatch.setattr(registry, "RULES", planted_catalog())
    options = dict(horizon=15, draws=100, **yrs)

    a_publishing = threading.Event()
    release_a = threading.Event()
    orig_publish = combine._publish
    first_call = True
    gate_lock = threading.Lock()

    def slow_first_publish(identity, result, target):
        nonlocal first_call
        pause = False
        with gate_lock:
            if first_call:
                first_call = False
                pause = True
        if pause:
            a_publishing.set()
            assert release_a.wait(timeout=10)
        return orig_publish(identity, result, target)

    monkeypatch.setattr(combine, "_publish", slow_first_publish)
    results, errors = {}, []

    def worker(label):
        try:
            results[label] = combine.run(
                ["GC", "CL"], root, out, rule_ids=["planted", "noise"], **options
            )
        except BaseException as exc:
            errors.append(exc)

    thread_a = threading.Thread(target=worker, args=("a",))
    thread_a.start()
    assert a_publishing.wait(timeout=10)
    # Deterministic lock proof: while A is inside _publish, the ledger lock is held.
    with open(tmp_path / "combinations.jsonl", "a+") as probe, pytest.raises(BlockingIOError):
        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
    b_at_ledger = threading.Event()
    orig_count_run = combine.count_run

    def tracked_count_run(*args, **kwargs):
        b_at_ledger.set()
        return orig_count_run(*args, **kwargs)

    monkeypatch.setattr(combine, "count_run", tracked_count_run)
    thread_b = threading.Thread(target=worker, args=("b",))
    thread_b.start()
    assert b_at_ledger.wait(timeout=10)
    # B has reached the ledger and must remain blocked until A releases the lock.
    thread_b.join(timeout=0.1)
    assert thread_b.is_alive()
    release_a.set()
    thread_a.join(timeout=15)
    thread_b.join(timeout=15)
    assert not errors
    assert results["a"]["count"]["runs"] == 1
    assert results["b"]["count"]["runs"] == 2
    summary = json.loads(
        (tmp_path / "studies" / results["b"]["folder"].split("/")[-1] / "summary.json").read_text()
    )
    assert summary["count"]["runs"] == 2
    assert summary["count"]["attempted"] == 6


def test_python_combine_refuses_confirmation_panels_and_spread_costs(panels, tmp_path, monkeypatch):
    root, built = panels
    yrs = years_of(built)
    # Confirmation-calibrated spread costs must be refused by plan, combine and run.
    with pytest.raises(ValueError, match="base cost model"):
        combine.plan(cost_model="spread")
    with pytest.raises(ValueError, match="base cost model"):
        combine.combine(built, catalog=planted_catalog(), draws=100, cost_model="spread", **yrs)
    with pytest.raises(ValueError, match="base cost model"):
        combine.run(["GC", "CL"], root, tmp_path / "studies", cost_model="spread", **yrs)

    conf_dir = tmp_path / "GC-confirmation"
    shutil.copytree(built[0].folder, conf_dir)
    manifest = json.loads((conf_dir / "manifest.json").read_text()) | dict(
        period="confirmation", start="2023-01-01", end="2025-12-31"
    )
    (conf_dir / "manifest.json").write_text(json.dumps(manifest))
    dates = np.load(conf_dir / "base/date.npy").copy()
    np.save(conf_dir / "base/date.npy", dates + 130000)

    # Also test a disguised development panel with one interior row crossing the UTC cutoff.
    cutoff_dir = tmp_path / "GC-cutoff"
    shutil.copytree(built[0].folder, cutoff_dir)
    ends = np.load(cutoff_dir / "base/end_ns.npy").copy()
    ends[len(ends) // 2] = CUTOFF_NS
    np.save(cutoff_dir / "base/end_ns.npy", ends)

    def fail_if_read(*args, **kwargs):
        raise AssertionError("bracket outcomes were read on confirmation data")

    monkeypatch.setattr(studies, "_bracket", fail_if_read)
    with pytest.raises(ValueError, match="development"):
        combine.combine(
            [panel.Panel(conf_dir)],
            catalog=planted_catalog(),
            draws=100,
            first_test=2024,
            last_test=2025,
        )
    # Even with development test years, a confirmation-period panel is refused.
    with pytest.raises(ValueError, match="development"):
        combine.combine(
            [panel.Panel(conf_dir)],
            catalog=planted_catalog(),
            draws=100,
            **yrs,
        )
    # A panel whose stored minute timestamp crosses the 2023 UTC cutoff is also refused.
    with pytest.raises(ValueError, match="development"):
        combine.combine(
            [panel.Panel(cutoff_dir)],
            catalog=planted_catalog(),
            draws=100,
            **yrs,
        )


def test_legacy_ledger_entries_without_scored_do_not_inflate_finite_score_count(tmp_path):
    ledger = tmp_path / "combinations.jsonl"
    ledger.write_text(
        json.dumps(dict(at="2026-12-01T00:00:00+00:00", study_id="old", names=["a", "b", "c"]))
        + "\n"
    )
    count = combine.count_run(
        ledger,
        dict(at="2026-12-07T00:00:00+00:00", study_id="new", names=["a", "d"], scored=["a"]),
    )
    assert count == dict(runs=2, attempted=5, scored=None, distinct=4, unreadable=0)


def test_horizon_crossing_past_last_test_is_purged_and_declaration_reflects_options(panels):
    _, built = panels
    yrs = years_of(built)
    # Pick a bounded last_test strictly before the panel's final year so the last rows of
    # `cut_year` have a 15-minute horizon that crosses into `cut_year + 1`.
    cut_year = yrs["last_test"] - 1
    assert cut_year > yrs["first_test"]
    p = built[0]
    h, every = 15, 15
    all_dates = np.asarray(p.base("date"))
    rows = studies._rows(p, every)
    years = all_dates[rows] // 10000
    crossing = rows[
        (years == cut_year)
        & (all_dates[np.minimum(rows + h, len(all_dates) - 1)] // 10000 > cut_year)
    ]
    inside = rows[
        (years == cut_year)
        & (all_dates[np.minimum(rows + h, len(all_dates) - 1)] // 10000 == cut_year)
    ]
    assert len(crossing) > 0 and len(inside) > 0
    # Verify _decisions never passes any crossing row to _bracket.
    captured = []
    orig_bracket = studies._bracket

    def spy_bracket(panel_obj, r, direction, horizon, entry, stops):
        captured.append(r.copy())
        return orig_bracket(panel_obj, r, direction, horizon, entry, stops)

    opts = combine._options(
        dict(
            horizon=h,
            every=every,
            entry="close",
            first_test=yrs["first_test"],
            last_test=cut_year,
            draws=100,
        )
    )
    chosen = combine.chosen_rules(["planted", "noise"], planted_catalog())
    import unittest.mock

    with unittest.mock.patch.object(studies, "_bracket", side_effect=spy_bracket):
        combine._decisions([p], chosen, opts)
    scored_rows = captured[0]
    assert np.isin(inside[-1], scored_rows)
    assert not np.isin(crossing, scored_rows).any()

    # Nondefault entry and cadence are reflected in the stored declaration.
    found = combine.combine(
        built,
        rule_ids=["planted", "noise"],
        catalog=planted_catalog(),
        horizon=h,
        every=30,
        entry="close",
        first_test=yrs["first_test"],
        last_test=cut_year,
        draws=100,
    )
    assert "entered at the close" in found["declared"]
    assert "every 30 scheduled minutes" in found["declared"]
    assert f"test years {yrs['first_test']} to {cut_year}" in found["declared"]


def test_combine_flags_never_start_another_study(monkeypatch):
    from backtest_runner import bar_cli, robustness

    def refuse(*args, **kwargs):
        raise AssertionError("the robustness study ran")

    monkeypatch.setattr(robustness, "run", refuse)
    monkeypatch.setattr("sys.argv", ["research", "study", "robustness", "NQ", "--list"])
    with pytest.raises(SystemExit) as stopped:
        bar_cli.main()
    assert stopped.value.code == 1
