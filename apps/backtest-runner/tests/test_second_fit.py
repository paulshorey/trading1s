import json
import sys
from pathlib import Path

import numpy as np
import pytest
from backtest_runner.bar_cli import main
from backtest_runner.feature_archive import fingerprint
from backtest_runner.second_archive import FORMAT
from backtest_runner.session_pilot import digest
from strategy_core import second_model
from strategy_core.market import SECOND


@pytest.fixture
def strategy(tmp_path):
    days = {}
    product = tmp_path / "GC"
    x = np.arange(12)
    for i, (day, status) in enumerate(
        (
            ("2021-11-23", "active"),
            ("2021-11-24", "pre_roll"),
            ("2021-11-26", "post_roll"),
            ("2021-11-29", "active"),
        )
    ):
        day_dir = product / day
        day_dir.mkdir(parents=True)
        raw = np.zeros((len(x), 6), np.int64)
        # A relationship on the earlier date reverses on the later date.
        moves = x.cumsum() * (1 if i == 0 else -1)
        raw[:, :4] = (1_000 + moves)[:, None]
        raw[:, 4] = 1
        file = day_dir / "rows.npz"
        np.savez(file, raw=raw, momentum=x, gate=x, constant=np.ones(len(x)))
        start = i * 86_400 * SECOND
        days[day] = dict(
            id=day,
            rows_sha=digest(file),
            segments=[[start, start + 6 * SECOND], [start + 8 * SECOND, start + 14 * SECOND]],
            first=i * len(x) + 1,
            symbol="GCZ1" if i < 2 else "GCG2",
            delivery="2021-12" if i < 2 else "2022-02",
            status=status,
            first_other_opens={},
            tick=1,
        )
    seal = dict(
        format=FORMAT,
        product="GC",
        edition="fixture",
        days=days,
        features={k: {} for k in ("momentum", "gate", "constant")},
    )
    pin = fingerprint(seal)
    (product / (pin + ".json")).write_text(json.dumps(seal))
    spec = dict(
        start="2021-11-23",
        end="2021-11-29",
        product="GC",
        pins={"GC": pin},
        inputs=["constant", "momentum"],
        condition="gate >= 0",
        horizon_seconds=2,
    )
    config = tmp_path / "strategy.json"
    config.write_text(json.dumps(spec))
    return config


def invoke(monkeypatch, capsys, mode, config, output, *args):
    monkeypatch.setattr(
        sys,
        "argv",
        ["research", mode, str(config), str(output), "--store", str(config.parent), *args],
    )
    main()
    return Path(capsys.readouterr().out.strip())


def test_fitter_uses_exported_examples_and_settles_all_training_labels_before_test(
    tmp_path, strategy, monkeypatch, capsys
):
    study = invoke(monkeypatch, capsys, "second-study", strategy, tmp_path / "study")
    args = ("second-fit", strategy, tmp_path / "fit", "--test-start", "2021-11-26")
    path = invoke(monkeypatch, capsys, *args)
    training_labels = np.load(study.parent / "2021-11-23.labels.npy")
    test_labels = np.load(study.parent / "2021-11-29.labels.npy")
    for day in ("2021-11-24", "2021-11-26"):
        assert len(np.load(study.parent / (day + ".labels.npy"))) == 0
    report = json.loads(path.read_text())
    assert report["train_examples"] == len(training_labels) == 10
    assert report["test_examples"] == len(test_labels) == 10
    assert report["fit_through"] == "2021-11-24"
    assert report["strategy"]["inputs"] == ["constant", "momentum"]
    assert sorted(report["required_inputs"]) == ["constant", "gate", "momentum"]
    model = report["model"]
    assert model["intercept_ticks"] == training_labels.mean()
    assert model["coefficients"][0] == 0 and model["coefficients"][1] > 0
    with np.load(study.parent / "2021-11-29.npz") as rows:
        scores = second_model.predict(model, np.column_stack((rows["constant"], rows["momentum"])))
    assert report["test"]["mae_ticks"] == pytest.approx(np.abs(scores - test_labels).mean())
    assert invoke(monkeypatch, capsys, *args) == path
    path.write_text("{}")
    with pytest.raises(SystemExit):
        invoke(monkeypatch, capsys, *args)
    assert "Conflicting frozen fit" in capsys.readouterr().err


def test_replay_expires_pending_entry_at_a_segment_break(tmp_path, strategy, monkeypatch, capsys):
    spec = json.loads(strategy.read_text())
    spec.update(condition="gate = 5")
    strategy.write_text(json.dumps(spec))
    replay = invoke(monkeypatch, capsys, "second-replay", strategy, tmp_path / "replay")
    report = json.loads(replay.read_text())
    assert report["counts"]["matched"] == 2
    assert report["trades"] == 0 and report["outstanding"] is None
