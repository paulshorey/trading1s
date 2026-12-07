"""The declared robustness check of the NQ rule, scored from stored `bracket` runs.

This module fits nothing. Its code is not part of a bracket run's identity, so a
correction here scores the same stored runs again.
"""

import hashlib
import json
import shlex
from pathlib import Path

import numpy as np
from strategy_core import research_stats as stats

from . import panel as research
from . import periods, studies, study_traces

PRODUCT = "NQ"  # the only subject this declaration covers
PRODUCTS = ("ES", "NQ", "CL", "GC", "ZN", "6E")  # the fit the lead came from, in order
YEARS = tuple(range(2015, 2023))  # the test years every run must hold
OFFSETS = tuple(range(15))
SEEDS = (7, 11, 23, 37, 51)
SUBJECT = dict(horizon=60, entry="next_open", cost_model="base", stops="gap")
# The 66 panel inputs all six panels held when the check was declared: SHA-256 of their
# sorted names joined by newlines.
INPUTS_DIGEST = "c984f45a05501676e45ea4efe8486c08eeafa82072acecca9a21d1f7a6e1be08"


def declared_runs(inputs):
    """The stored bracket runs the check reads: a label, the products of the fit and the
    options. Every run names all seven options, so its identity is exact."""
    subject = {**SUBJECT, "inputs": list(inputs)}

    def each(label, names, **changes):
        for offset in OFFSETS:
            yield label, names, {**subject, **changes, "offset": offset, "seed": SEEDS[0]}

    runs = [
        *each("pooled", list(PRODUCTS)),
        *each("alone", [PRODUCT]),
        *each("alone_240", [PRODUCT], horizon=240),
        *each("alone_level", [PRODUCT], stops="level"),
    ]
    runs += [("seeds", [PRODUCT], {**subject, "offset": 0, "seed": seed}) for seed in SEEDS[1:]]
    return runs


def _command(names, options, root, out):
    """The command that makes one missing run."""
    words = ["research", "study", "bracket", *names]
    for option, value in options.items():
        if option != "inputs":
            words += [f"--{ {'cost_model': 'cost'}.get(option, option) }", str(value)]
    words += ["--inputs-of", *PRODUCTS, "--panels", str(root), "--out", str(out)]
    return shlex.join(words)


def _pooled(runs, product):
    """One product's policy over several runs of one fit: each run on its own, then all
    runs' decisions together by clearing date, by test year and without the best year."""
    each, days = [], {}
    for run in runs:
        daily = run["daily"][product]
        n, net = sum(daily["n"]), sum(daily["net"])
        held, usd = sum(daily["ledger_n"]), sum(daily["ledger_usd"])
        each.append(
            dict(
                offset=run["offset"],
                seed=run["seed"],
                policy_trades=int(n),
                policy_net=net / n if n else np.nan,
                ledger_trades=int(held),
                ledger_usd=usd,
                usd_per_trade=usd / held if held else np.nan,
                stop_gap_share=run["by_product"][product]["stop_gap_share"],
                stop_gap_units=run["by_product"][product]["stop_gap_units"],
            )
        )
        for day, count, total in zip(daily["date"], daily["n"], daily["net"], strict=True):
            seen = days.setdefault(day, [0.0, 0.0])
            seen[0] += count
            seen[1] += total
    order = np.array(sorted(days), dtype=np.int64)
    count = np.array([days[d][0] for d in order.tolist()])
    total = np.array([days[d][1] for d in order.tolist()])
    years = order // 10000
    # Every declared year is listed. One without a decision is not a number, so it
    # cannot count as positive.
    by_year = {
        y: float(total[years == y].sum() / count[years == y].sum())
        if (years == y).any()
        else np.nan
        for y in YEARS
    }
    best = max(YEARS, key=lambda y: total[years == y].sum())
    rest = years != best
    held = sum(r["ledger_trades"] for r in each)
    return dict(
        runs=each,
        pooled=stats.ratio_by_date(total, count),
        by_year=by_year,
        best_year=best,
        without_best_year=float(total[rest].sum() / count[rest].sum()) if rest.any() else np.nan,
        usd_per_trade=float(sum(r["ledger_usd"] for r in each) / held) if held else np.nan,
    )


def _marks(found):
    """The four declared pass marks for one fit."""
    pooled, runs = found["pooled"], found["runs"]
    # Dates that all return the same have no spread to measure: the resampled standard
    # error is then rounding noise, and it counts as zero.
    measured = pooled["se"] > 1e-9 * abs(pooled["mean"])
    marks = dict(
        pooled_above_two_se=bool(measured and pooled["mean"] > 2 * pooled["se"]),
        offsets_positive=sum(r["policy_net"] > 0 for r in runs),
        ledgers_positive=sum(r["usd_per_trade"] > 0 for r in runs),
        years_positive=sum(v > 0 for v in found["by_year"].values()),
        positive_without_best_year=bool(found["without_best_year"] > 0),
    )
    if len(runs) != len(OFFSETS):
        raise ValueError(f"A fit needs one run at each of the {len(OFFSETS)} offsets")
    marks["passed"] = bool(
        marks["pooled_above_two_se"]
        and marks["offsets_positive"] >= 12
        and marks["ledgers_positive"] >= 12
        and marks["years_positive"] >= 6
        and marks["positive_without_best_year"]
    )
    return marks


def check(panels, root=research.PANELS, out=studies.STUDIES):
    """Does NQ's model-filtered trend rule survive changes that should not matter?

    Declared before reading: the subject is NQ's 60-minute bracket policy entered at the
    next open, at base cost, with a stop filled at the worse of its level and that
    minute's first price. It is run at each of the fifteen decision offsets inside the
    quarter hour, once fitted on the six products ES, NQ, CL, GC, ZN and 6E and once on
    NQ alone. Both fits use the 66 panel inputs all six panels hold, pinned by a digest
    of their names and none of them measured on another product, so the fits differ only
    in the rows they train on. Every run must cover the whole development period and the
    test years 2015 to 2022. For each fit, all four marks must hold:

    1. Over the fifteen offsets together, the policy's mean net result per decision is
       more than two standard errors above zero, resampling whole clearing dates. A
       standard error of zero does not pass.
    2. At least twelve of the fifteen offsets have a positive mean net result.
    3. At least twelve of the fifteen one-position ledgers earn a positive amount a trade.
    4. In volatility units, at least six of the eight test years are positive, and the
       mean stays positive without the year that contributes most. A year without a
       decision is not positive.

    The check passes when both fits pass. Reported beside it without a mark: the
    240-minute horizon and the stop filled at its level (both fitted on NQ alone), model
    seeds 7, 11, 23, 37 and 51 fitted on NQ alone at offset zero, how often a stop's
    minute opened beyond the stop, and the other five products of the six-product fit.

    A pass does not undo the choice of NQ from six products on the same data. It says
    the result is not an accident of the sampled minutes, of one fit or of one year.
    """
    if tuple(p.product for p in panels) != PRODUCTS:
        raise ValueError(f"Give the declared products in order: {' '.join(PRODUCTS)}")
    by_name = {p.product: p for p in panels}
    span = [str(d) for d in periods.DEVELOPMENT]
    for p in panels:
        if [p.manifest["start"], p.manifest["end"]] != span:
            raise ValueError(f"The {p.product} panel does not cover the development period")
    inputs = studies._inputs(panels)
    if hashlib.sha256("\n".join(inputs).encode()).hexdigest() != INPUTS_DIGEST:
        raise ValueError("The six panels do not share the declared inputs")
    labelled, missing, evidence = {}, [], []
    for label, names, options in declared_runs(inputs):
        fit = [by_name[n] for n in names]
        identity = studies._identity("bracket", fit, options)
        study_id = studies._study_id(identity)
        folder = Path(out) / f"bracket-{study_id[:12]}"
        before = study_traces.committed_summary_bytes(folder)
        found = studies.stored("bracket", fit, out, **options)
        if found is None:
            missing.append(_command(names, options, root, out))
            continue
        # Score the object parsed directly from `before` (the exact bytes hashed into
        # `evidence`), validate its identity, and re-read `after` to catch concurrent
        # replacement or an A -> B -> A interleaving.
        after = study_traces.committed_summary_bytes(folder)
        if before is None or after != before:
            raise ValueError(f"A stored {label} run changed while it was read")
        scored = json.loads(before)
        if {k: scored.get(k) for k in identity} != json.loads(json.dumps(identity)):
            raise ValueError(
                f"{folder / 'summary.json'} was not made by this study on these inputs"
            )
        if json.dumps(found, sort_keys=True, default=float) != json.dumps(
            scored, sort_keys=True, default=float
        ):
            raise ValueError(f"A stored {label} run changed while it was read")
        if tuple(f["test_year"] for f in scored["folds"]) != YEARS:
            raise ValueError(f"A stored {label} run does not hold the test years 2015 to 2022")
        if scored["inputs"] != inputs:
            raise ValueError(f"A stored {label} run did not use the declared inputs")
        labelled.setdefault(label, []).append(scored)
        evidence.append(
            dict(
                label=label,
                offset=options["offset"],
                seed=options["seed"],
                summary=folder.name,
                sha256=hashlib.sha256(before).hexdigest(),
            )
        )
    if missing:
        raise ValueError(f"{len(missing)} bracket runs are not stored yet:\n" + "\n".join(missing))
    fits = {label: _pooled(labelled[label], PRODUCT) for label in ("pooled", "alone")}
    marks = {label: _marks(found) for label, found in fits.items()}
    seeds = [labelled["alone"][0], *labelled["seeds"]]
    return dict(
        declared=check.__doc__.split("Declared before reading:")[1].strip(),
        product=PRODUCT,
        subject=SUBJECT,
        products=list(PRODUCTS),
        inputs=inputs,
        offsets=list(OFFSETS),
        evidence=evidence,
        fits=fits,
        marks=marks,
        passed=bool(all(m["passed"] for m in marks.values())),
        reported=dict(
            alone_240=_pooled(labelled["alone_240"], PRODUCT),
            alone_level=_pooled(labelled["alone_level"], PRODUCT),
            seeds=_pooled(seeds, PRODUCT)["runs"],
            other_products={
                name: {
                    k: v
                    for k, v in _pooled(labelled["pooled"], name).items()
                    if k in ("pooled", "by_year", "usd_per_trade")
                }
                for name in PRODUCTS
                if name != PRODUCT
            },
        ),
    )


def run(products, root=research.PANELS, out=studies.STUDIES):
    """Score the stored runs on the latest development panels and store the verdict. The
    summaries it read are part of its identity, so a verdict from other runs never
    replaces this one."""
    panels = [research.latest(p, "development", root) for p in products]
    found = check(panels, root, out)
    out_path = Path(out)
    for item in found["evidence"]:
        raw = study_traces.committed_summary_bytes(out_path / item["summary"])
        if raw is not None and hashlib.sha256(raw).hexdigest() == item["sha256"]:
            study_traces.archive_bytes(out_path, raw)
            continue
        archived = out_path / study_traces.EVIDENCE_DIR / f"{item['sha256']}.json"
        if archived.is_file():
            archived_raw = archived.read_bytes()
            if hashlib.sha256(archived_raw).hexdigest() == item["sha256"]:
                study_traces.archive_bytes(out_path, archived_raw)
                continue
        raise ValueError(
            f"Evidence summary {item['summary']} ({item['sha256'][:12]}) "
            "changed before verdict publication"
        )
    identity = studies._identity("robustness", panels, {}, also=(__file__,))
    return studies._keep(identity | dict(evidence=found["evidence"]), found, out)
