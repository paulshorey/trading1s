"""The rule registry and the `combine` study on small synthetic panels."""

import json

import numpy as np
import pytest
from backtest_runner import combine, studies
from backtest_runner import rules as registry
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
    return root, [
        stored(root / "GC-development-a", "GC", 3, True),
        stored(root / "CL-development-b", "CL", 4, True),
    ]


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
    json.dumps(found, allow_nan=False, default=float)


def test_a_run_is_stored_under_its_identity_and_every_combination_is_counted(
    panels, tmp_path, monkeypatch
):
    root, built = panels
    monkeypatch.setattr(registry, "RULES", planted_catalog())
    out = tmp_path / "studies"
    options = dict(horizon=15, draws=100, **years_of(built))
    first = combine.run(["GC", "CL"], root, out, rule_ids=["noise", "planted"], **options)
    assert first["count"] == dict(runs=1, scored=3, distinct=3, unreadable=0)
    summary = json.loads(
        (tmp_path / "studies" / first["folder"].split("/")[-1] / "summary.json").read_text()
    )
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
    assert again["count"] == dict(runs=2, scored=10, distinct=7, unreadable=0)
    # An append cut short counts as a run of unknown combinations, and the next run
    # starts on its own line.
    ledger = tmp_path / "combinations.jsonl"
    ledger.write_text(ledger.read_text() + '{"at": "cut')
    third = combine.run(["GC", "CL"], root, out, rule_ids=["planted", "noise"], **options)
    assert third["count"] == dict(runs=4, scored=13, distinct=7, unreadable=1)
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


def test_a_partial_panel_or_a_search_without_trades_is_refused(panels, monkeypatch):
    _, built = panels
    with pytest.raises(ValueError, match="does not cover the test years"):
        combine.combine(built, catalog=planted_catalog(), draws=100, first_test=2012)
    monkeypatch.setattr(registry, "sides", lambda rule, panel, rows: np.zeros(len(rows)))
    with pytest.raises(ValueError, match="Too little evidence"):
        combine.combine(built, catalog=planted_catalog(), draws=100, **years_of(built))


def test_combine_flags_never_start_another_study(monkeypatch):
    from backtest_runner import bar_cli, robustness

    def refuse(*args, **kwargs):
        raise AssertionError("the robustness study ran")

    monkeypatch.setattr(robustness, "run", refuse)
    monkeypatch.setattr("sys.argv", ["research", "study", "robustness", "NQ", "--list"])
    with pytest.raises(SystemExit) as stopped:
        bar_cli.main()
    assert stopped.value.code == 1
