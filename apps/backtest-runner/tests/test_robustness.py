"""The declared robustness check, scored from stored bracket summaries."""

import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from backtest_runner import bar_cli, robustness, studies

SHARED = ["mom_240", "mom_60"]
YEARS = range(2015, 2023)


def fake_run(offset, daily, seed=7, product="NQ"):
    """A stored bracket summary reduced to what the check reads."""
    dates, n, net, held, usd = zip(*daily, strict=True)
    return dict(
        offset=offset,
        seed=seed,
        folds=[dict(test_year=y) for y in YEARS],
        inputs=SHARED,
        daily={product: dict(date=dates, n=n, net=net, ledger_n=held, ledger_usd=usd)},
        by_product={product: dict(stop_gap_share=0.1, stop_gap_units=0.02)},
    )


def test_the_marks_pool_offsets_by_date_and_need_every_mark():
    steady = [
        fake_run(o, [(y * 10000 + 100 * m + 5, 4, 0.4, 2, 50.0) for y in YEARS for m in (2, 6, 9)])
        for o in range(15)
    ]
    found = robustness._pooled(steady, "NQ")
    assert found["pooled"]["rows"] == 15 * 24 * 4 and found["pooled"]["dates"] == 24
    assert found["pooled"]["mean"] == pytest.approx(0.1) and found["usd_per_trade"] == 25.0
    assert set(found["by_year"]) == set(YEARS) and found["without_best_year"] == pytest.approx(0.1)
    assert found["runs"][3]["offset"] == 3 and found["runs"][3]["usd_per_trade"] == 25.0
    marks = robustness._marks(found)
    assert (marks["offsets_positive"], marks["ledgers_positive"]) == (15, 15)
    assert marks["years_positive"] == 8 and marks["positive_without_best_year"]
    # Every date returns the same, so there is no spread to measure and no pass.
    assert not marks["pooled_above_two_se"] and not marks["passed"]
    rng = np.random.default_rng(5)

    def noisy(o, lift, bad_years=()):
        rows = []
        for y in YEARS:
            for m in range(1, 13):
                net = 4 * (lift + rng.normal(0, 0.05)) * (-1 if y in bad_years else 1)
                rows.append((y * 10000 + 100 * m + 5, 4, net, 2, 100 * net))
        return fake_run(o, rows)

    good = robustness._marks(robustness._pooled([noisy(o, 0.1) for o in range(15)], "NQ"))
    assert good["passed"] and good["pooled_above_two_se"] and good["years_positive"] == 8
    # Three losing years of eight fail the year mark though the mean stays positive.
    thin = robustness._pooled([noisy(o, 0.1, (2016, 2018, 2019)) for o in range(15)], "NQ")
    assert thin["pooled"]["mean"] > 0 and robustness._marks(thin)["years_positive"] == 5
    assert not robustness._marks(thin)["passed"]
    # Four losing offsets of fifteen fail the offset marks.
    mixed = [noisy(o, -0.02 if o < 4 else 0.1) for o in range(15)]
    marks = robustness._marks(robustness._pooled(mixed, "NQ"))
    assert marks["offsets_positive"] == 11 and marks["ledgers_positive"] == 11
    assert not marks["passed"]
    # One year carrying everything fails once that year is set aside.
    one = [
        fake_run(o, [(y * 10000 + 105, 4, 9.0 if y == 2021 else -0.1, 2, 1.0) for y in YEARS])
        for o in range(15)
    ]
    carried = robustness._pooled(one, "NQ")
    assert carried["best_year"] == 2021 and carried["without_best_year"] < 0
    assert not robustness._marks(carried)["positive_without_best_year"]
    # A year without a decision is listed and is not positive. No trade, no amount a trade.
    short = [
        fake_run(o, [(y * 10000 + 105, 4, 0.4, 0, 0.0) for y in YEARS if y < 2021])
        for o in range(15)
    ]
    found = robustness._pooled(short, "NQ")
    assert set(found["by_year"]) == set(YEARS) and np.isnan(found["by_year"][2022])
    assert robustness._marks(found)["years_positive"] == 6 and np.isnan(found["usd_per_trade"])
    assert robustness._marks(found)["ledgers_positive"] == 0
    # Each mark counts fifteen offsets, so a fit with fewer runs is refused.
    with pytest.raises(ValueError, match="one run at each of the 15 offsets"):
        robustness._marks(robustness._pooled(steady[:14], "NQ"))


def keep(out, panels, options, summary):
    """Store a bracket summary the way a study run does."""
    studies._keep(studies._identity("bracket", panels, options), summary, out)


def fakes(**changes):
    span = dict(start="2010-06-07", end="2022-12-31")
    return [
        SimpleNamespace(
            product=name,
            manifest=dict(panel_id=f"test-{name}", **span) | changes.get("manifest", {}),
            feature_names=[*changes.get("names", SHARED), *(["own"] if name == "NQ" else [])],
        )
        for name in robustness.PRODUCTS
    ]


def days(net):
    return [
        (y * 10000 + 100 * m + 5, 4, net + 0.01 * m, 2, 100 * net)
        for y in YEARS
        for m in range(1, 13)
    ]


def store_all(out, six, runs, lift=0.5):
    """Store every declared run: the six-product fit loses and the fit on NQ alone gains."""
    by_name = {p.product: p for p in six}
    for label, names, options in runs:
        found = fake_run(
            options["offset"], days(-lift if label == "pooled" else lift), options["seed"]
        )
        for other in names:
            found["daily"][other] = found["daily"]["NQ"]
            found["by_product"][other] = found["by_product"]["NQ"]
        keep(out, [by_name[n] for n in names], options, found)


def test_the_declared_inputs_are_pinned_by_name(tmp_path, monkeypatch):
    # The real digest is of 66 names, so two test inputs are refused before any run is named.
    with pytest.raises(ValueError, match="do not share the declared inputs"):
        robustness.check(fakes(), out=tmp_path)
    digest = hashlib.sha256("\n".join(SHARED).encode()).hexdigest()
    monkeypatch.setattr(robustness, "INPUTS_DIGEST", digest)
    with pytest.raises(ValueError, match="64 bracket runs are not stored"):
        robustness.check(fakes(), out=tmp_path)
    # The same number of inputs under another name is a different experiment.
    with pytest.raises(ValueError, match="do not share the declared inputs"):
        robustness.check(fakes(names=["mom_240", "mom_15"]), out=tmp_path)


def test_the_check_reads_only_the_declared_runs(tmp_path, monkeypatch):
    digest = hashlib.sha256("\n".join(SHARED).encode()).hexdigest()
    monkeypatch.setattr(robustness, "INPUTS_DIGEST", digest)
    six = fakes()
    by_name = {p.product: p for p in six}
    nq = by_name["NQ"]
    # Every run is held to the inputs all six panels share, not NQ's own extra one.
    runs = robustness.declared_runs(studies._inputs(six))
    assert len(runs) == 4 * 15 + 4 and all(r[2]["inputs"] == SHARED for r in runs)
    assert sum(names == ["NQ"] for _, names, _ in runs) == 49
    spaced = tmp_path / "two words"
    spaced.mkdir()
    with pytest.raises(ValueError, match="64 bracket runs are not stored") as missing:
        robustness.check(six, root="/panels", out=spaced)
    wanted = "research study bracket ES NQ CL GC ZN 6E --horizon 60 --entry next_open --cost base"
    wanted += " --stops gap --offset 14 --seed 7 --inputs-of ES NQ CL GC ZN 6E"
    wanted += f" --panels /panels --out '{spaced}'"
    assert wanted in str(missing.value).splitlines()
    assert "research study bracket NQ --horizon 240" in str(missing.value)

    # The six-product fit loses and the fit on NQ alone gains.
    store_all(tmp_path, six, runs)
    found = robustness.check(six, out=tmp_path)
    assert found["marks"]["alone"]["passed"] and not found["marks"]["pooled"]["passed"]
    assert not found["passed"] and found["product"] == "NQ"
    assert found["products"] == list(robustness.PRODUCTS)
    assert len(found["reported"]["seeds"]) == 5
    assert set(found["reported"]["other_products"]) == {"ES", "CL", "GC", "ZN", "6E"}
    json.dumps(found, default=float)
    # The verdict names every summary it read and the digest of its bytes.
    assert len(found["evidence"]) == 64
    first = found["evidence"][0]
    assert (first["label"], first["offset"], first["seed"]) == ("pooled", 0, 7)
    read = Path(tmp_path) / first["summary"] / "summary.json"
    assert first["sha256"] == hashlib.sha256(read.read_bytes()).hexdigest()
    # Asking again with NQ alone, or in another order, cannot stand in for the six-product fit.
    for other in ([nq], six[::-1], six[:5]):
        with pytest.raises(ValueError, match="declared products in order: ES NQ CL GC ZN 6E"):
            robustness.check(other, out=tmp_path)
    # A shorter panel is refused.
    with pytest.raises(ValueError, match="ES panel does not cover the development period"):
        robustness.check(fakes(manifest=dict(end="2020-12-31")), out=tmp_path)
    # Runs fitted by another version of the estimator are asked for again.
    with monkeypatch.context() as other:
        other.setattr(studies.sklearn, "__version__", "0.0")
        with pytest.raises(ValueError, match="64 bracket runs are not stored"):
            robustness.check(six, out=tmp_path)
    assert not robustness.check(six, out=tmp_path)["passed"]
    # A run without every test year, or with other inputs, is refused.
    label, names, options = runs[20]
    assert (label, names) == ("alone", ["NQ"])
    keep(tmp_path, [nq], options, fake_run(5, days(0.5)) | dict(inputs=["mom_60"]))
    with pytest.raises(ValueError, match="alone run did not use the declared inputs"):
        robustness.check(six, out=tmp_path)
    keep(tmp_path, [nq], options, fake_run(5, days(0.5)) | dict(folds=[dict(test_year=2015)]))
    with pytest.raises(ValueError, match="alone run does not hold the test years"):
        robustness.check(six, out=tmp_path)


def test_a_verdict_names_the_summaries_it_read(tmp_path, monkeypatch):
    digest = hashlib.sha256("\n".join(SHARED).encode()).hexdigest()
    monkeypatch.setattr(robustness, "INPUTS_DIGEST", digest)
    six = fakes()
    by_name = {p.product: p for p in six}
    monkeypatch.setattr(robustness.research, "latest", lambda p, period, root: by_name[p])
    runs = robustness.declared_runs(studies._inputs(six))
    store_all(tmp_path, six, runs)
    first = robustness.run(robustness.PRODUCTS, out=tmp_path)
    kept = Path(first["folder"], "summary.json").read_bytes()
    assert robustness.run(robustness.PRODUCTS, out=tmp_path) == first
    # Runs stored again under the same IDs make a new verdict and leave the first alone.
    store_all(tmp_path, six, runs, lift=0.6)
    second = robustness.run(robustness.PRODUCTS, out=tmp_path)
    assert second["folder"] != first["folder"]
    assert Path(first["folder"], "summary.json").read_bytes() == kept
    # A summary replaced while the check reads it is refused.
    stored = studies.stored

    def replaced(name, panels, out, **options):
        found = stored(name, panels, out, **options)
        keep(out, panels, options, found | dict(changed=True))
        return found

    monkeypatch.setattr(studies, "stored", replaced)
    with pytest.raises(ValueError, match="pooled run changed while it was read"):
        robustness.check(six, out=tmp_path)


def test_a_change_to_the_check_keeps_the_stored_runs(tmp_path, monkeypatch):
    six = fakes()
    bracket = studies._identity("bracket", six, dict(horizon=60))
    verdict = studies._identity("robustness", six, {}, also=(robustness.__file__,))
    assert verdict["code"] != studies._identity("robustness", six, {})["code"]
    changed = tmp_path / "robustness.py"
    changed.write_text("# a corrected check\n")
    assert studies._identity("robustness", six, {}, also=(changed,))["code"] != verdict["code"]
    assert studies._identity("bracket", six, dict(horizon=60)) == bracket


@pytest.mark.parametrize(
    ("words", "error"),
    [
        (["bracket", "NQ", "--offset", "-75"], "--offset from 0 to 14"),
        (["bracket", "NQ", "--offset", "15"], "--offset from 0 to 14"),
        (["robustness", "NQ", "--horizon", "240"], "takes no study options"),
        (["robustness", "NQ", "--archive", "/somewhere"], "takes no study options"),
    ],
)
def test_the_cli_refuses_options_outside_the_declaration(words, error, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["research", "study", *words])
    with pytest.raises(SystemExit) as stopped:
        bar_cli.main()
    assert stopped.value.code == 1 and error in capsys.readouterr().err
