"""Fit ridge or GBDT baselines (single-split or walk-forward) on pinned one-second decisions."""

import json
import math
import os
import tempfile
from pathlib import Path

import numpy as np
from strategy_core import conditions, second_model

from . import second_data, second_study
from .feature_archive import fingerprint
from .session_pilot import digest

_EXTRA_KEYS = ("pnl_ticks", "exit_reason", "ambiguous", "scale", "stop_dist", "target_dist")


def _bracket_payoff_params(y_train, extra_train):
    """Estimate causal per-horizon-vol conditional payoffs from training outcomes."""
    hit_mask = y_train > 0.5
    miss_mask = ~hit_mask
    scale = extra_train["scale"]
    pnl = extra_train["pnl_ticks"]
    hit_payoff_per_vol = (
        float(np.mean(pnl[hit_mask] / scale[hit_mask]))
        if hit_mask.any()
        else float(np.mean(extra_train["target_dist"] / scale))
    )
    miss_payoff_per_vol = (
        float(np.mean(pnl[miss_mask] / scale[miss_mask]))
        if miss_mask.any()
        else float(-np.mean(extra_train["stop_dist"] / scale))
    )
    return hit_payoff_per_vol, miss_payoff_per_vol


def _bracket_payoff_summary(
    expected_gross,
    y_true,
    extra,
    cost,
    *,
    hit_payoff_per_vol=None,
    miss_payoff_per_vol=None,
):
    expected_net = expected_gross - cost
    realized_gross = extra["pnl_ticks"]
    realized_net = realized_gross - cost
    take = expected_net > 0.0
    reason = extra["exit_reason"]
    summary = dict(
        payoff_estimate_source="training_conditional_outcomes",
        cost_ticks=float(cost),
        expected_gross_ticks_mean=float(np.mean(expected_gross)),
        expected_net_ticks_mean=float(np.mean(expected_net)),
        realized_gross_ticks_mean=float(np.mean(realized_gross)),
        realized_net_ticks_mean=float(np.mean(realized_net)),
        positive_ev_count=int(take.sum()),
        positive_ev_share=float(take.mean()),
        positive_ev_expected_net_ticks_mean=float(expected_net[take].mean())
        if take.any()
        else None,
        positive_ev_realized_net_ticks_mean=float(realized_net[take].mean())
        if take.any()
        else None,
        positive_ev_hit_rate=float((y_true[take] > 0.5).mean()) if take.any() else None,
        ambiguous_count=int(extra["ambiguous"].sum()),
        exit_reasons=dict(
            target=int((reason == second_model.EXIT_TARGET).sum()),
            stop=int((reason == second_model.EXIT_STOP).sum()),
            time=int((reason == second_model.EXIT_TIME).sum()),
        ),
    )
    if hit_payoff_per_vol is not None:
        summary["train_hit_payoff_per_vol"] = float(hit_payoff_per_vol)
    if miss_payoff_per_vol is not None:
        summary["train_miss_payoff_per_vol"] = float(miss_payoff_per_vol)
    return summary


def _concat_days(loaded, days, width, is_bracket):
    xs = [loaded[d][0] for d in days if len(loaded[d][1])]
    ys = [loaded[d][1] for d in days if len(loaded[d][1])]
    if not ys:
        empty_x = np.empty((0, width), dtype=np.float64)
        empty_y = np.empty(0, dtype=np.float64)
        empty_extra = (
            dict(
                pnl_ticks=np.empty(0, dtype=np.float64),
                exit_reason=np.empty(0, dtype=np.int8),
                ambiguous=np.empty(0, dtype=bool),
                scale=np.empty(0, dtype=np.float64),
                stop_dist=np.empty(0, dtype=np.float64),
                target_dist=np.empty(0, dtype=np.float64),
            )
            if is_bracket
            else None
        )
        return empty_x, empty_y, empty_extra
    x_all = np.concatenate(xs, axis=0)
    y_all = np.concatenate(ys, axis=0)
    if not is_bracket:
        return x_all, y_all, None
    extra_all = {
        k: np.concatenate([loaded[d][2][k] for d in days if len(loaded[d][1])], axis=0)
        for k in _EXTRA_KEYS
    }
    return x_all, y_all, extra_all


def _fit_and_score(
    model_type,
    target,
    x_train,
    y_train,
    extra_train,
    x_test,
    y_test,
    extra_test,
    feature_names,
    cost,
    seed,
):
    if target == "ticks":
        train_mean = float(np.mean(y_train))
        if model_type == "ridge":
            _, fitted = second_model.fit([(x_train, y_train)], x_train.shape[1])
            pred = second_model.predict(fitted, x_test)
            model_summary = fitted
        else:
            fitted = second_model.fit_gbdt_regressor(x_train, y_train, seed=seed)
            pred = second_model.predict_gbdt_regressor(fitted, x_test)
            model_summary = dict(
                type="gbdt_regressor",
                params=fitted.params,
                features=feature_names,
                active_features=[
                    name
                    for name, active in zip(feature_names, fitted.active_columns, strict=True)
                    if active
                ],
                training_mean=train_mean,
                constant_fallback=fitted.constant_value,
            )
        metrics = second_model.regression_metrics(y_test, pred, train_mean)
        test_block = dict(
            mae_ticks=metrics["mae"],
            rmse_ticks=metrics["rmse"],
            spearman=metrics["spearman"],
            r2=metrics["r2"],
        )
        base_block = dict(
            description="mean training target",
            mae_ticks=metrics["baseline_mae"],
            rmse_ticks=metrics["baseline_rmse"],
        )
        return dict(
            model=model_summary,
            pred=pred,
            baseline_pred=np.full(len(y_test), train_mean, dtype=np.float64),
            expected_gross=None,
            test=test_block,
            baseline=base_block,
            bracket=None,
        )

    prevalence = float(np.mean(y_train > 0.5))
    if model_type == "gbdt":
        fitted = second_model.fit_gbdt_classifier(x_train, y_train, seed=seed)
        proba = second_model.predict_gbdt_proba(fitted, x_test)
        model_summary = dict(
            type="gbdt_classifier",
            params=fitted.params,
            features=feature_names,
            active_features=[
                name
                for name, active in zip(feature_names, fitted.active_columns, strict=True)
                if active
            ],
            training_prevalence=prevalence,
            constant_fallback=fitted.constant_value,
        )
    else:
        _, fitted = second_model.fit([(x_train, y_train)], x_train.shape[1])
        proba = np.clip(second_model.predict(fitted, x_test), 0.0, 1.0)
        model_summary = dict(**fitted, clipped_probability=True, training_prevalence=prevalence)

    cm = second_model.classification_metrics(y_test, proba, prevalence)
    hit_payoff_per_vol, miss_payoff_per_vol = _bracket_payoff_params(y_train, extra_train)
    expected_gross = extra_test["scale"] * (
        proba * hit_payoff_per_vol + (1.0 - proba) * miss_payoff_per_vol
    )
    payoff = _bracket_payoff_summary(
        expected_gross,
        y_test,
        extra_test,
        cost,
        hit_payoff_per_vol=hit_payoff_per_vol,
        miss_payoff_per_vol=miss_payoff_per_vol,
    )
    test_block = dict(
        brier=cm["brier"],
        log_loss=cm["log_loss"],
        brier_skill=cm["brier_skill"],
        log_loss_skill=cm["log_loss_skill"],
        actual_rate=cm["actual_rate"],
        mean_predicted=cm["mean_predicted"],
        calibration_bins=cm["calibration_bins"],
        expected_net_ticks_mean=payoff["expected_net_ticks_mean"],
        realized_net_ticks_mean=payoff["realized_net_ticks_mean"],
    )
    base_block = dict(
        description="training target prevalence",
        prevalence=cm["prevalence"],
        brier=cm["baseline_brier"],
        log_loss=cm["baseline_log_loss"],
    )
    return dict(
        model=model_summary,
        pred=proba,
        baseline_pred=np.full(len(y_test), prevalence, dtype=np.float64),
        expected_gross=expected_gross,
        test=test_block,
        baseline=base_block,
        bracket=payoff,
    )


def _write_frozen(output, identity, report):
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


def _run_legacy_ridge(strategy, output, first_test):
    names = strategy.inputs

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
    return _write_frozen(output, identity, report)


def run(
    root,
    spec_path,
    output,
    *,
    test_start=None,
    model_type="ridge",
    target="ticks",
    lags=(0,),
    walk_forward_days=None,
    stop_vol=None,
    target_vol=None,
    seed=2026,
):
    if model_type not in ("ridge", "gbdt"):
        raise ValueError(f"model_type must be 'ridge' or 'gbdt', got {model_type!r}")
    if target not in ("ticks", "bracket"):
        raise ValueError(f"target must be 'ticks' or 'bracket', got {target!r}")
    checked_lags = second_model.validate_lags(lags)
    if walk_forward_days is not None and (
        type(walk_forward_days) is not int or walk_forward_days <= 0
    ):
        raise ValueError("walk_forward_days must be a positive integer")

    strategy = second_study.Strategy(root, spec_path)
    names = strategy.inputs
    if not names:
        raise ValueError("Fitting needs at least one model input")

    all_days = list(strategy.days)
    if walk_forward_days is None:
        if test_start is None:
            raise ValueError("test_start is required unless walk_forward_days is set")
        first_test = test_start.isoformat()
        if first_test <= strategy.spec["start"] or first_test not in strategy.days:
            raise ValueError(
                "Test start must be a later clearing date in the pinned strategy range"
            )
    else:
        if test_start is not None:
            first_test = test_start.isoformat()
            if first_test <= strategy.spec["start"] or first_test not in strategy.days:
                raise ValueError(
                    "Test start must be a later clearing date in the pinned strategy range"
                )
        else:
            if walk_forward_days >= len(all_days):
                raise ValueError(
                    "walk_forward_days must leave at least one evaluation clearing date"
                )
            first_test = all_days[walk_forward_days]

    # Exact backward-compatible path for existing ridge-on-ticks single-split callers.
    if (
        model_type == "ridge"
        and target == "ticks"
        and checked_lags == (0,)
        and walk_forward_days is None
    ):
        return _run_legacy_ridge(strategy, output, first_test)

    sv = tv = None
    fetch_required = list(strategy.required)
    if target == "bracket":
        sv = float(stop_vol if stop_vol is not None else strategy.spec.get("stop_vol", 1.0))
        tv = float(target_vol if target_vol is not None else strategy.spec.get("target_vol", 2.0))
        if not math.isfinite(sv) or sv <= 0 or not math.isfinite(tv) or tv <= 0:
            raise ValueError("stop_vol and target_vol must be positive finite numbers")
        if "vol_ticks" not in strategy.data.spec["features"]:
            raise ValueError("Bracket target requires vol_ticks in the pinned dataset")
        fetch_required = sorted(set(fetch_required) | {"vol_ticks"})

    feature_names = second_model.lagged_feature_names(names, checked_lags)
    width = len(feature_names)
    is_bracket = target == "bracket"

    # Load each clearing date once so expanding walk-forward folds reuse cached examples.
    # Build one estimator-independent readiness mask from the current condition, current
    # strategy prerequisites (including vol_ticks when the strategy declares brackets),
    # target prerequisites, and declared lagged inputs so study, ridge, and GBDT align.
    current_prereqs = set(conditions.names(strategy.clauses))
    if strategy.has_brackets or is_bracket:
        current_prereqs.add("vol_ticks")
    if 0 in checked_lags:
        current_prereqs.update(names)
    current_prereqs = sorted(current_prereqs)

    loaded = {}
    for day in all_days:
        rows = strategy.data.day(day, fetch_required)
        match, defined = conditions.evaluate(
            strategy.clauses, rows.values.__getitem__, eligible=rows.eligible
        )
        base_ready = rows.ready(current_prereqs) & defined
        if is_bracket:
            vol_cur = np.asarray(rows.values["vol_ticks"], dtype=np.float64)
            base_ready = base_ready & (vol_cur > 0.0)
        ordinal = strategy.days[day]["first"] + np.arange(len(base_ready))
        signal = base_ready & match & (ordinal % strategy.stride == 0)
        tick = strategy.days[day]["tick"]
        if not is_bracket:
            labels = second_study.forward_ticks(rows, strategy.horizon, tick)
            keep = signal & np.isfinite(labels)
            y = labels[keep] * strategy.side
            extra = None
        else:
            hit, pnl, reason, ambig = second_model.forward_bracket(
                rows.raw,
                rows.eligible,
                rows.values["vol_ticks"],
                strategy.horizon,
                sv,
                tv,
                strategy.side,
                tick,
                candidates=signal,
            )
            keep = signal & np.isfinite(hit) & np.isfinite(pnl)
            y = hit[keep]
            vol_kept = np.asarray(rows.values["vol_ticks"][keep], dtype=np.float64)
            scale = np.maximum(1.0, vol_kept * math.sqrt(strategy.horizon / 60.0))
            extra = dict(
                pnl_ticks=pnl[keep],
                exit_reason=reason[keep],
                ambiguous=ambig[keep],
                scale=scale,
                stop_dist=np.maximum(1.0, np.rint(sv * scale)),
                target_dist=np.maximum(1.0, np.rint(tv * scale)),
            )
        keep_idx = np.flatnonzero(keep)
        x, _ = second_model.build_lagged_matrix(rows.values, names, checked_lags, keep_idx)
        if len(x):
            lag_ok = np.all(np.isfinite(x), axis=1)
            for lag in checked_lags:
                shifted = keep_idx - lag
                lag_ok &= (shifted >= 0) & rows.eligible[np.maximum(shifted, 0)]
            x = x[lag_ok]
            y = y[lag_ok]
            if extra is not None:
                extra = {k: v[lag_ok] for k, v in extra.items()}
        loaded[day] = (x, y, extra)

    identity = dict(
        format="second-fit.v2",
        algorithm="hist-gbdt" if model_type == "gbdt" else "standardized ridge",
        model_type=model_type,
        target="close-based volatility-scaled bracket excursion (no fills)"
        if is_bracket
        else "side-adjusted close-to-close ticks",
        target_kind=target,
        lags=list(checked_lags),
        features=feature_names,
        period="development",
        test_start=first_test,
        strategy=strategy.spec,
        reference_edition=strategy.data.spec["edition"],
        required_inputs={k: strategy.data.spec["features"][k] for k in fetch_required},
        numpy=np.__version__,
        seed=int(seed),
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
    if model_type == "ridge":
        identity["alpha"] = second_model.ALPHA
    else:
        import sklearn

        identity["sklearn"] = sklearn.__version__
    if is_bracket:
        identity["bracket_spec"] = dict(stop_vol=sv, target_vol=tv)
        identity["bracket_target_definition"] = dict(
            entry="decision_close",
            timeout="horizon_close",
            tick_rounding="nearest_integer_min_1",
            fills=False,
        )
    if walk_forward_days is not None:
        identity["walk_forward_days"] = walk_forward_days

    if walk_forward_days is None:
        train_days = [d for d in all_days if d < first_test]
        test_days = [d for d in all_days if d >= first_test]
        x_train, y_train, extra_train = _concat_days(loaded, train_days, width, is_bracket)
        x_test, y_test, extra_test = _concat_days(loaded, test_days, width, is_bracket)
        if len(y_train) < 2:
            raise ValueError("Fitting needs at least two eligible training examples")
        if len(y_test) == 0:
            raise ValueError(
                "Evaluation needs at least one eligible example on or after test start"
            )
        scored = _fit_and_score(
            model_type,
            target,
            x_train,
            y_train,
            extra_train,
            x_test,
            y_test,
            extra_test,
            feature_names,
            strategy.cost,
            seed,
        )
        identity["fit_through"] = train_days[-1]
        report = dict(
            **identity,
            model=scored["model"],
            train_examples=len(y_train),
            test_examples=len(y_test),
            test=scored["test"],
            baseline=scored["baseline"],
        )
        if is_bracket:
            report["bracket"] = scored["bracket"]
        return _write_frozen(output, identity, report)

    # Expanding-window walk-forward over whole clearing dates (purged automatically at day bounds).
    eval_days = [d for d in all_days if d >= first_test]
    chunks = [
        eval_days[k : k + walk_forward_days] for k in range(0, len(eval_days), walk_forward_days)
    ]
    folds = []
    oos_y, oos_pred, oos_base, oos_extra, oos_expected_gross = [], [], [], [], []
    last_model = None
    last_train_count = 0
    last_fit_through = None

    for fold_idx, test_days in enumerate(chunks):
        train_days = [d for d in all_days if d < test_days[0]]
        x_train, y_train, extra_train = _concat_days(loaded, train_days, width, is_bracket)
        x_test, y_test, extra_test = _concat_days(loaded, test_days, width, is_bracket)
        if len(y_train) < 2 or len(y_test) == 0:
            folds.append(
                dict(
                    fold=fold_idx,
                    fit_through=train_days[-1] if train_days else None,
                    test_start=test_days[0],
                    test_end=test_days[-1],
                    train_examples=len(y_train),
                    test_examples=len(y_test),
                    skipped=True,
                )
            )
            continue
        scored = _fit_and_score(
            model_type,
            target,
            x_train,
            y_train,
            extra_train,
            x_test,
            y_test,
            extra_test,
            feature_names,
            strategy.cost,
            seed,
        )
        fold_entry = dict(
            fold=fold_idx,
            fit_through=train_days[-1],
            test_start=test_days[0],
            test_end=test_days[-1],
            train_examples=len(y_train),
            test_examples=len(y_test),
            skipped=False,
            test=scored["test"],
            baseline=scored["baseline"],
        )
        if is_bracket:
            fold_entry["bracket"] = scored["bracket"]
        folds.append(fold_entry)
        oos_y.append(y_test)
        oos_pred.append(scored["pred"])
        oos_base.append(scored["baseline_pred"])
        if is_bracket:
            oos_extra.append(extra_test)
            oos_expected_gross.append(scored["expected_gross"])
        last_model = scored["model"]
        last_train_count = len(y_train)
        last_fit_through = train_days[-1]

    if not oos_y:
        raise ValueError("Walk-forward evaluation produced no eligible out-of-sample examples")

    pooled_y = np.concatenate(oos_y)
    pooled_pred = np.concatenate(oos_pred)
    pooled_base = np.concatenate(oos_base)
    if not is_bracket:
        pm = second_model.regression_metrics(pooled_y, pooled_pred, pooled_base)
        pooled_test = dict(
            mae_ticks=pm["mae"],
            rmse_ticks=pm["rmse"],
            spearman=pm["spearman"],
            r2=pm["r2"],
        )
        pooled_baseline = dict(
            description="per-fold mean training target",
            mae_ticks=pm["baseline_mae"],
            rmse_ticks=pm["baseline_rmse"],
        )
        pooled_bracket = None
    else:
        merged_extra = {k: np.concatenate([e[k] for e in oos_extra]) for k in _EXTRA_KEYS}
        pooled_expected_gross = np.concatenate(oos_expected_gross)
        pcm = second_model.classification_metrics(pooled_y, pooled_pred, pooled_base)
        pooled_bracket = _bracket_payoff_summary(
            pooled_expected_gross, pooled_y, merged_extra, strategy.cost
        )
        pooled_test = dict(
            brier=pcm["brier"],
            log_loss=pcm["log_loss"],
            brier_skill=pcm["brier_skill"],
            log_loss_skill=pcm["log_loss_skill"],
            actual_rate=pcm["actual_rate"],
            mean_predicted=pcm["mean_predicted"],
            calibration_bins=pcm["calibration_bins"],
            expected_net_ticks_mean=pooled_bracket["expected_net_ticks_mean"],
            realized_net_ticks_mean=pooled_bracket["realized_net_ticks_mean"],
        )
        pooled_baseline = dict(
            description="per-fold training target prevalence",
            prevalence=pcm["prevalence"],
            brier=pcm["baseline_brier"],
            log_loss=pcm["baseline_log_loss"],
        )

    identity["fit_through"] = last_fit_through
    report = dict(
        **identity,
        mode="walk_forward",
        model=last_model,
        folds=folds,
        folds_evaluated=sum(1 for f in folds if not f["skipped"]),
        train_examples=last_train_count,
        test_examples=len(pooled_y),
        test=pooled_test,
        baseline=pooled_baseline,
    )
    if is_bracket:
        report["bracket"] = pooled_bracket
    return _write_frozen(output, identity, report)
