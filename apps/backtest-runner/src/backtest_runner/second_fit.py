"""Fit a baseline on the same pinned examples exported by second-study."""

import json
import os
import tempfile
from pathlib import Path

import numpy as np
from strategy_core import conditions, second_model

from . import second_data, second_study
from .feature_archive import fingerprint
from .session_pilot import digest


def run(root, spec_path, output, *, test_start):
    strategy = second_study.Strategy(root, spec_path)
    first_test = test_start.isoformat()
    if first_test <= strategy.spec["start"] or first_test not in strategy.days:
        raise ValueError("Test start must be a later clearing date in the pinned strategy range")
    names = strategy.inputs
    if not names:
        raise ValueError("Fitting needs at least one model input")

    def examples(days):
        for day in days:
            rows, _, _, signal = strategy.decisions(day)
            keep, labels = strategy.examples(day, rows, signal)
            yield np.column_stack([rows.values[k][keep] for k in names]), labels

    # Every target settles on the decision's clearing date. Splitting whole
    # dates therefore excludes any label overlapping the later evaluation set.
    train = [day for day in strategy.days if day < first_test]
    test = [day for day in strategy.days if day >= first_test]
    count, model = second_model.fit(examples(train), len(names))
    test_count = 0
    absolute = squared = baseline_absolute = baseline_squared = 0.0
    for inputs, labels in examples(test):
        test_count += len(labels)
        error = second_model.predict(model, inputs) - labels
        baseline_error = model["intercept_ticks"] - labels
        absolute += np.abs(error).sum()
        squared += error @ error
        baseline_absolute += np.abs(baseline_error).sum()
        baseline_squared += baseline_error @ baseline_error
    if not test_count:
        raise ValueError("Evaluation needs at least one eligible example on or after test start")
    identity = dict(
        format="second-fit.v1",
        algorithm="standardized ridge",
        alpha=second_model.ALPHA,
        target="side-adjusted close-to-close ticks",
        period="development",
        fit_through=train[-1],
        test_start=first_test,
        strategy=strategy.spec,
        reference_edition=strategy.data.spec["edition"],
        required_inputs={k: strategy.data.spec["features"][k] for k in strategy.required},
        numpy=np.__version__,
        code={
            Path(path).name: digest(Path(path))
            for path in (
                __file__,
                second_model.__file__,
                second_data.__file__,
                second_study.__file__,
                conditions.__file__,
            )
        },
    )
    report = dict(
        **identity,
        model=model,
        train_examples=count,
        test_examples=test_count,
        test=dict(mae_ticks=absolute / test_count, rmse_ticks=np.sqrt(squared / test_count)),
        baseline=dict(
            description="mean training target",
            mae_ticks=baseline_absolute / test_count,
            rmse_ticks=np.sqrt(baseline_squared / test_count),
        ),
    )
    payload = json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n"
    output.mkdir(parents=True, exist_ok=True)
    target = output / (fingerprint(identity) + ".json")
    with tempfile.TemporaryDirectory(dir=output) as folder:
        staged = Path(folder) / target.name
        staged.write_text(payload)
        try:
            os.link(staged, target)
        except FileExistsError:
            if target.read_text() != payload:
                raise ValueError("Conflicting frozen fit") from None
    return target
