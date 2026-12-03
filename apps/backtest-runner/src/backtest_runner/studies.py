"""Exploration studies on the research panel: where could a forecast exceed its cost?

Each study reads stored panels of the development period, writes a JSON summary under
`data/research/studies/`, and declares its screen in the summary. Results rank ideas.
They use no fills and are not evidence of an executable edge.
"""

import hashlib
import json
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
from strategy_core import reference_calendar as rc
from strategy_core import research_stats as stats
from strategy_core import research_trades as trades

from . import panel as research
from .databento_common import ROOT

STUDIES = ROOT / "data/research/studies"
ERAS = {"2010-2014": (2010, 2014), "2015-2018": (2015, 2018), "2019-2022": (2019, 2022)}
SLIP_TICKS, FEE_USD = 1.0, 2.50  # per side, the simulator's base assumptions
EVENTS = (
    "fomc_statement",
    "us_employment",
    "us_cpi",
    "us_gdp",
    "us_retail_sales",
    "us_ism_manufacturing",
    "us_jobless_claims",
    "eia_petroleum",
    "nyse_open",
    "nyse_close",
    "london_open",
)
WINDOWS = ((-30, 0), (0, 5), (5, 30), (30, 120))  # minutes around the event


# Median quoted spread over one-minute volatility, 08:00 to 15:00 Chicago, from the
# `spreads` study 437c0bd94a0c (nine days, December 2025 to August 2026). ZN has no
# top-of-book archive here: its spread is taken as one tick.
SPREAD_OVER_VOL = {"ES": 0.109, "NQ": 0.055, "CL": 0.208, "GC": 0.199, "6E": 0.498, "ZN": 0.0}


def _multiplier(product):
    """US dollars for one price unit of one contract."""
    return {r["product"]: float(r["multiplier"]) for r in rc.rows("product_terms.csv")}[product]


def cost_ticks(panel, model="base"):
    """Round-trip cost in ticks at each row: slippage both ways plus two fees.

    `base` charges one adverse tick a side. `spread` is a stress: it charges each side
    the larger of one tick and the whole quoted spread implied by the row's volatility,
    twice the half spread a market order crosses. It is never below the base and grows
    where volatility, and so the spread, is high. Its ratios were measured on
    confirmation-period quotes, so it checks a candidate and must not select one.
    """
    fees = 2 * FEE_USD / (np.asarray(panel.base("tick")) * _multiplier(panel.product))
    if model == "base":
        return 2 * SLIP_TICKS + fees
    if model != "spread":
        raise ValueError("Choose the base or the spread cost model")
    vol = np.asarray(panel.feature("vol_ticks"), np.float64)
    return 2 * np.maximum(SLIP_TICKS, SPREAD_OVER_VOL[panel.product] * vol) + fees


def _entry_shift(panel, rows, horizon, entry):
    """What entering at the next minute's first price takes from a long, in the label's
    units. Zero when the decision is priced at its own close."""
    if entry == "close":
        return np.zeros(len(rows))
    if entry != "next_open":
        raise ValueError("Choose entry at the close or at the next_open")
    return np.asarray(panel.label("next_open"))[rows].astype(np.float64) / np.sqrt(horizon)


def _rows(panel, every):
    """Decision rows: every `every`-th scheduled minute with a known price."""
    index = np.arange(0, len(panel.base("state")), every)
    return index[np.asarray(panel.base("state"))[index] >= 0]


def _years(panel, rows):
    return np.asarray(panel.base("date"))[rows] // 10000


def cost_map(panels):
    """Round-trip cost divided by the typical move over each horizon, by product, year
    and Chicago hour. A ratio near or above 1 leaves no room for an edge."""
    found = []
    for panel in panels:
        vol = np.asarray(panel.feature("vol_ticks"), np.float64)
        cost = cost_ticks(panel)
        known = ~np.isnan(vol)
        hours = research._clock_slots(np.asarray(panel.base("end_ns")) - research.MINUTE) // 60
        table = pd.DataFrame(
            {
                "year": np.asarray(panel.base("date"))[known] // 10000,
                "hour": hours[known],
                "vol": vol[known],
                "cost": cost[known],
                "volume": np.asarray(panel.base("volume"))[known],
            }
        )
        for (year, hour), part in table.groupby(["year", "hour"]):
            row = dict(
                product=panel.product,
                year=int(year),
                hour=int(hour),
                vol_ticks=float(part["vol"].median()),
                cost_ticks=float(part["cost"].median()),
                volume_per_minute=float(part["volume"].mean()),
            )
            for h in (*research.HORIZONS, 1380):
                row[f"ratio_{h}"] = float((part["cost"] / (part["vol"] * np.sqrt(h))).median())
            found.append(row)
    table = pd.DataFrame(found)
    busy = table[table["hour"].between(8, 14)]
    summary = (
        busy.groupby("product")[["vol_ticks", "cost_ticks", *[c for c in table if "ratio" in c]]]
        .median()
        .round(3)
        .reset_index()
        .to_dict("records")
    )
    return dict(
        assumptions=dict(slip_ticks_per_side=SLIP_TICKS, fee_usd_per_side=FEE_USD),
        note="Medians over Chicago hours 08 to 14, all development years",
        by_product=summary,
        rows=found,
    )


def screen(panels, every=5, resamples=300, only=None, entry="close"):
    """Rank correlation of every input with forward movement and forward volatility.

    Declared before reading: an input passes for a label when the pooled correlation is
    at least four standard errors from zero, has the same sign in all three eras, and has
    that sign in at least five of six products. Direction also needs |ic| >= 0.01 and
    volatility |ic| >= 0.05.
    """
    targets = [f"{kind}_{h}" for kind in ("fwd", "lvol") for h in research.HORIZONS]
    names = sorted(set.intersection(*(set(p.feature_names) for p in panels)))
    names = [n for n in names if only is None or n in only]
    loaded = []
    for panel in panels:
        rows = _rows(panel, every)
        loaded.append((panel, rows, np.asarray(panel.base("date"))[rows]))
    found = []
    for target in targets:
        labels = [np.asarray(p.label(target))[rows].astype(np.float64) for p, rows, _ in loaded]
        if target.startswith("fwd"):  # optionally measure the move from the next first price
            horizon = int(target.split("_")[1])
            labels = [
                y - _entry_shift(p, rows, horizon, entry)
                for y, (p, rows, _) in zip(labels, loaded, strict=True)
            ]
        for name in names:
            parts = [
                stats.ranked_sums(np.asarray(p.feature(name))[rows].astype(np.float64), y, dates)
                for (p, rows, dates), y in zip(loaded, labels, strict=True)
            ]
            pooled = stats.pooled_correlation(parts, resamples)
            eras = {
                era: stats.pooled_correlation(
                    parts, 1, keep=lambda d, lo=lo, hi=hi: (d // 10000 >= lo) & (d // 10000 <= hi)
                )["ic"]
                for era, (lo, hi) in ERAS.items()
            }
            each = {
                p.product: stats.pooled_correlation([part], 1)["ic"]
                for (p, _, _), part in zip(loaded, parts, strict=True)
            }
            sign = np.sign(pooled["ic"])
            floor = 0.01 if target.startswith("fwd") else 0.05
            passed = bool(
                pooled["se"] > 0
                and abs(pooled["ic"]) >= max(4 * pooled["se"], floor)
                and all(np.sign(v) == sign for v in eras.values())
                and sum(np.sign(v) == sign for v in each.values()) >= len(each) - 1
            )
            found.append(
                dict(feature=name, label=target, **pooled, eras=eras, products=each, passed=passed)
            )
    return dict(
        declared=screen.__doc__.split("Declared before reading:")[1].strip(),
        sampling=f"every {every} scheduled minutes with a known price",
        entry=entry,
        pairs_tested=len(found),
        passed=sorted((r for r in found if r["passed"]), key=lambda r: -abs(r["ic"] / r["se"])),
        rows=found,
    )


def event_study(panels):
    """Movement around each event type: how large, which way, and does the first reaction
    continue? Returns are in the decision minute's volatility units."""
    found = []
    for panel in panels:
        ends = np.asarray(panel.base("end_ns"))
        cont = np.asarray(panel.base("continuous"))
        sigma = np.asarray(panel.base("sigma"))
        group = np.asarray(panel.base("group"))
        first = date.fromisoformat(panel.manifest["start"])
        last = date.fromisoformat(panel.manifest["end"])
        for event in EVENTS:
            if event not in rc.event_types() or not rc.applies(event, panel.product):
                continue
            stamps = np.array(
                [int(o.at.timestamp()) * research.NS for o in rc.occurrences(event, first, last)]
            )
            at = np.searchsorted(ends, stamps, side="right") - 1  # last minute closed by then
            near = (at >= 30) & (at < len(ends) - 121)
            near &= np.abs(ends[np.clip(at, 0, len(ends) - 1)] - stamps) < research.MINUTE
            at = at[near]
            ok = (group[at - 30] == group[at + 120]) & (group[at] > 0)
            at = at[ok]
            if len(at) < 30:
                continue
            row = dict(product=panel.product, event=event, occurrences=len(at))
            moves = {}
            for lo, hi in WINDOWS:
                move = (cont[at + hi] - cont[at + lo]) / (sigma[at] * np.sqrt(hi - lo))
                moves[(lo, hi)] = move
                key = f"{lo}_{hi}"
                row[f"abs_{key}"] = float(np.mean(np.abs(move)))
                row[f"mean_{key}"] = float(np.mean(move))
                row[f"t_{key}"] = float(np.mean(move) / (np.std(move) / np.sqrt(len(move))))
            for later in ((5, 30), (30, 120)):
                a, b = moves[(0, 5)], moves[later]
                row[f"continuation_{later[0]}_{later[1]}"] = float(np.corrcoef(a, b)[0, 1])
            row["continuation_se"] = float(1 / np.sqrt(len(at)))
            found.append(row)
    return dict(
        note="abs: mean |move| (0.80 for a normal move at the usual scale). continuation: "
        "correlation of the first five minutes after the event with the later window",
        rows=found,
    )


def _matrix(panels, every, names):
    """Pooled decision rows: features, product code, dates and the panels' row indices."""
    blocks, codes, dates, picks = [], [], [], []
    for code, panel in enumerate(panels):
        rows = _rows(panel, every)
        blocks.append(np.column_stack([np.asarray(panel.feature(n))[rows] for n in names]))
        codes.append(np.full(len(rows), code, np.float32))
        dates.append(np.asarray(panel.base("date"))[rows])
        picks.append(rows)
    x = np.column_stack([np.concatenate(blocks), np.concatenate(codes)])
    return x, np.concatenate(dates), picks


class _Fitted:
    """A model fitted on the columns that hold at least one training value."""

    def __init__(self, model, x, y, train):
        known = train & ~np.isnan(y)
        self.columns = ~np.isnan(x[known]).all(axis=0)
        self.model = model.fit(x[known][:, self.columns], y[known])

    def predict(self, x):
        return self.model.predict(x[:, self.columns])

    def chance(self, x):
        return self.model.predict_proba(x[:, self.columns])[:, 1]


def _fit(model, x, y, train):
    return _Fitted(model, x, y, train)


def _regressor():
    return HistGradientBoostingRegressor(
        max_iter=200,
        learning_rate=0.05,
        min_samples_leaf=200,
        l2_regularization=1.0,
        random_state=7,
    )


def _folds(dates, first_test):
    """Walk-forward folds by calendar year: each test year with a mask of the rows that
    may train its model. Training covers every earlier year and stops two clearing dates
    before its last one. The longest label spans 240 scheduled minutes, less than one
    clearing date, so no training label reaches into the test year."""
    years = dates // 10000
    for train_years, test_year in stats.walk_forward_years(years, first_test):
        train = np.isin(years, train_years)
        yield train & (dates < np.unique(dates[train])[-2]), test_year


def volatility_model(panels, horizon=60, every=15, first_test=2015):
    """Forecast the log ratio of forward realized volatility to the current scale.

    Declared before reading: walk forward by year from `first_test`, training on all
    earlier years with the last two clearing dates of the training span removed. Compare
    with the training mean, and with the training mean for each product and Chicago
    quarter hour (the clock baseline). Fit once on all inputs and once without the clock,
    session and event inputs, to see what the clock and calendar add.
    """
    target = f"lvol_{horizon}"
    names = sorted(set.intersection(*(set(p.feature_names) for p in panels)))
    plain = [n for n in names if not n.endswith("_s") and not n.startswith("clock")]
    x, dates, picks = _matrix(panels, every, names)
    y = np.concatenate([np.asarray(p.label(target))[r] for p, r in zip(panels, picks, strict=True)])
    slot = np.concatenate(
        [
            research._clock_slots(np.asarray(p.base("end_ns"))[r] - research.MINUTE) // 15
            for p, r in zip(panels, picks, strict=True)
        ]
    )
    key = x[:, -1].astype(int) * 100 + slot
    years = dates // 10000
    columns = [names.index(n) for n in plain] + [len(names)]
    folds = []
    for train, test_year in _folds(dates, first_test):
        test = (years == test_year) & ~np.isnan(y)
        mean = float(np.nanmean(y[train]))
        clock = pd.Series(y[train]).groupby(key[train]).mean()
        clock_prediction = pd.Series(key[test]).map(clock).fillna(mean).to_numpy()
        full = _fit(_regressor(), x, y, train).predict(x[test])
        reduced = _fit(_regressor(), x[:, columns], y, train).predict(x[test][:, columns])
        folds.append(
            dict(
                test_year=int(test_year),
                rows=int(test.sum()),
                r2_clock=stats.r_squared(clock_prediction, y[test], mean),
                r2_model=stats.r_squared(full, y[test], mean),
                r2_model_without_calendar=stats.r_squared(reduced, y[test], mean),
                r2_model_over_clock=stats.r_squared(full, y[test], clock_prediction),
            )
        )
    return dict(
        declared=volatility_model.__doc__.split("Declared before reading:")[1].strip(),
        target=target,
        sampling=f"every {every} scheduled minutes",
        inputs=len(names) + 1,
        folds=folds,
        mean=_fold_means(folds),
    )


def _fold_means(folds):
    keys = [k for k in folds[0] if k not in ("test_year", "rows")]
    return {k: float(np.mean([f[k] for f in folds])) for k in keys}


def bracket_model(panels, horizon=60, every=15, first_test=2015, entry="close", cost_model="base"):
    """Does a model pick the trend rule's better trades, after costs?

    Declared before reading: the rule takes the side of the 60-minute change when the
    240-minute change agrees. The outcome is that side's bracket result over the horizon
    in volatility units (1 stop, 2 target, else the move at the horizon), less the
    round-trip cost in the same units. Walk forward by year from `first_test`. A
    regressor forecasts the gross result and a classifier the chance of reaching the
    target. The policy takes a rule trade when the forecast exceeds its cost. Report the
    rule's every trade and the policy's trades on the test years, with standard errors
    from resampling whole clearing dates. The policy passes when its mean net result is
    more than two standard errors above zero. That test is on every decision, and
    decisions overlap. The ledger of one position at a time is reported beside it and
    has no pass mark of its own.

    A decision whose horizon reaches a roll or unknown coverage has no outcome and is
    left out, in the ledger too. That drops it for a reason not known at the decision.
    """
    names = sorted(set.intersection(*(set(p.feature_names) for p in panels)))
    x, dates, picks = _matrix(panels, every, names)
    fast, slow = x[:, names.index("mom_60")], x[:, names.index("mom_240")]
    side = np.where(np.sign(fast) == np.sign(slow), np.sign(fast), 0.0)
    gross, hit, last, dollars = [], [], [], []
    start = 0
    for p, r in zip(panels, picks, strict=True):
        found = _bracket(p, r, side[start : start + len(r)], horizon, entry)
        gross.append(found[0])
        hit.append(found[1])
        last.append(found[2])
        dollars.append(
            np.asarray(p.base("sigma"), np.float64)[r] * np.sqrt(horizon) * _multiplier(p.product)
        )
        start += len(r)
    gross, hit, last = np.concatenate(gross), np.concatenate(hit), np.concatenate(last)
    dollars = np.concatenate(dollars)  # US dollars of one unit of result, for one contract
    product = np.concatenate(
        [np.full(len(r), p.product) for p, r in zip(panels, picks, strict=True)]
    )
    where = np.concatenate(list(picks))
    cost = np.concatenate(
        [
            cost_ticks(p, cost_model)[r]
            / (np.asarray(p.feature("vol_ticks"))[r] * np.sqrt(horizon))
            for p, r in zip(panels, picks, strict=True)
        ]
    )
    ticks = np.concatenate(
        [
            np.asarray(p.feature("vol_ticks"))[r] * np.sqrt(horizon)
            for p, r in zip(panels, picks, strict=True)
        ]
    )
    x = np.column_stack([x, side])
    years = dates // 10000
    usable = (side != 0) & ~np.isnan(gross) & ~np.isnan(cost)
    folds, kept = [], []
    for train, test_year in _folds(dates, first_test):
        train = train & usable
        test = (years == test_year) & usable
        forecast = _fit(_regressor(), x, gross, train).predict(x[test])
        classifier = HistGradientBoostingClassifier(
            max_iter=200,
            learning_rate=0.05,
            min_samples_leaf=200,
            l2_regularization=1.0,
            random_state=7,
        )
        chance = _fit(classifier, x, (hit > 0).astype(float), train).chance(x[test])
        reached = (hit[test] > 0).astype(float)
        prevalence = float((hit[train] > 0).mean())
        take = forecast > cost[test]
        net = gross[test] - cost[test]
        folds.append(
            dict(
                test_year=int(test_year),
                rule_trades=int(test.sum()),
                rule_gross=float(gross[test].mean()),
                rule_net=float(net.mean()),
                policy_trades=int(take.sum()),
                policy_gross=float(gross[test][take].mean()) if take.any() else np.nan,
                policy_net=float(net[take].mean()) if take.any() else np.nan,
                brier_model=stats.brier(chance, reached),
                brier_prevalence=stats.brier(np.full(len(reached), prevalence), reached),
                forecast_ic=float(
                    pd.Series(forecast).corr(pd.Series(gross[test]), method="spearman")
                ),
            )
        )
        kept.append(
            (
                dates[test],
                net,
                take,
                ticks[test],
                gross[test],
                product[test],
                where[test],
                last[test],
                dollars[test],
            )
        )
    all_dates = np.concatenate([k[0] for k in kept])
    net = np.concatenate([k[1] for k in kept])
    take = np.concatenate([k[2] for k in kept])
    gross_all = np.concatenate([k[4] for k in kept])
    net_ticks = net * np.concatenate([k[3] for k in kept])
    rule = stats.mean_by_date(net, all_dates)
    policy = stats.mean_by_date(np.where(take, net, np.nan), all_dates)
    names_of = np.concatenate([k[5] for k in kept])
    by_product = {}
    for name in dict.fromkeys(names_of.tolist()):
        mine = names_of == name
        chosen = stats.mean_by_date(np.where(take & mine, net, np.nan), all_dates)
        by_product[name] = dict(
            rule_net=float(net[mine].mean()),
            policy_trades=int((take & mine).sum()),
            policy_net=chosen["mean"],
            policy_se=chosen["se"],
            policy_net_ticks=float(net_ticks[take & mine].mean())
            if (take & mine).any()
            else np.nan,
        )
    ledger = _ledger(
        names_of,
        np.concatenate([k[6] for k in kept]),
        np.concatenate([k[7] for k in kept]),
        take,
        net * np.concatenate([k[8] for k in kept]),
        all_dates,
    )
    return dict(
        declared=bracket_model.__doc__.split("Declared before reading:")[1].strip(),
        horizon=horizon,
        entry=entry,
        cost_model=cost_model,
        by_product=by_product,
        ledger=ledger,
        sampling=f"every {every} scheduled minutes",
        units="volatility over the horizon; net subtracts the round-trip cost",
        folds=folds,
        rule=dict(**rule, gross=float(gross_all.mean()), net_ticks=float(net_ticks.mean())),
        policy=dict(
            **policy,
            gross=float(gross_all[take].mean()) if take.any() else np.nan,
            net_ticks=float(net_ticks[take].mean()) if take.any() else np.nan,
            share_of_rule_trades=float(take.mean()),
        ),
        passed=bool(policy["se"] > 0 and policy["mean"] > 2 * policy["se"]),
    )


def direction_model(
    panels, horizon=60, every=15, first_test=2015, entry="close", cost_model="base"
):
    """Is forward direction forecastable at all, and enough to pay its cost?

    Declared before reading: forecast the close change over the horizon in volatility
    units from every input, walking forward by year from `first_test` with the last two
    clearing dates of each training span removed. Report the out-of-sample rank
    correlation with its date-resampled standard error. Then take the test decisions
    whose absolute forecast is at least the ninetieth percentile of the model's absolute
    forecasts on its own training rows, a bar fixed before the test year. Trade the
    forecast's side and report the mean result less the round-trip cost. It passes when
    that net mean is more than two standard errors above zero.
    """
    names = sorted(set.intersection(*(set(p.feature_names) for p in panels)))
    x, dates, picks = _matrix(panels, every, names)
    y = np.concatenate(
        [
            np.asarray(p.label(f"fwd_{horizon}"))[r] - _entry_shift(p, r, horizon, entry)
            for p, r in zip(panels, picks, strict=True)
        ]
    ).astype(np.float64)
    cost = np.concatenate(
        [
            cost_ticks(p, cost_model)[r]
            / (np.asarray(p.feature("vol_ticks"))[r] * np.sqrt(horizon))
            for p, r in zip(panels, picks, strict=True)
        ]
    )
    years = dates // 10000
    folds, kept = [], []
    for train, test_year in _folds(dates, first_test):
        test = (years == test_year) & ~np.isnan(y) & ~np.isnan(cost)
        fitted = _fit(_regressor(), x, y, train)
        forecast = fitted.predict(x[test])
        strong = np.abs(forecast) >= np.quantile(np.abs(fitted.predict(x[train])), 0.9)
        net = np.sign(forecast) * y[test] - cost[test]
        folds.append(
            dict(
                test_year=int(test_year),
                rows=int(test.sum()),
                ic=float(pd.Series(forecast).corr(pd.Series(y[test]), method="spearman")),
                strong_share=float(strong.mean()),
                strong_gross=float((np.sign(forecast) * y[test])[strong].mean())
                if strong.any()
                else np.nan,
                strong_net=float(net[strong].mean()) if strong.any() else np.nan,
            )
        )
        kept.append((dates[test], forecast, y[test], np.where(strong, net, np.nan)))
    all_dates = np.concatenate([k[0] for k in kept])
    forecast = np.concatenate([k[1] for k in kept])
    realized = np.concatenate([k[2] for k in kept])
    pooled = stats.pooled_correlation([stats.ranked_sums(forecast, realized, all_dates)])
    strong = stats.mean_by_date(np.concatenate([k[3] for k in kept]), all_dates)
    return dict(
        declared=direction_model.__doc__.split("Declared before reading:")[1].strip(),
        horizon=horizon,
        entry=entry,
        cost_model=cost_model,
        sampling=f"every {every} scheduled minutes",
        folds=folds,
        out_of_sample_ic=pooled,
        strong_forecasts_net=strong,
        passed=bool(strong["se"] > 0 and strong["mean"] > 2 * strong["se"]),
    )


CALIBRATION_DAYS = (  # one mid-month Wednesday a month, before the holdout
    "20251210",
    "20260114",
    "20260211",
    "20260311",
    "20260415",
    "20260513",
    "20260610",
    "20260715",
    "20260812",
)


def spread_calibration(panels, archive):
    """Measure the quoted spread of the busiest outright in a top-of-book archive, to
    check the one-adverse-tick cost assumption.

    For each sampled day: the time-weighted spread in ticks between 08:00 and 15:00
    Chicago, the share of that time at one tick, the one-minute volatility of the
    mid-price in ticks, and their ratio. Quotes only: no outcome of any rule is read.
    """
    import databento as db

    from . import periods

    chicago = rc.zone("America/Chicago")
    products = [p.product for p in panels]
    # Logged before any file is opened, so a run that fails part-way is still on record.
    periods.record_confirmation_read(
        "cost calibration from quoted spreads; no rule outcome read",
        dict(products=list(products), days=list(CALIBRATION_DAYS)),
    )
    found = []
    for product in products:
        folders = sorted(Path(archive).glob(f"{product}--*"))
        for day in CALIBRATION_DAYS:
            files = [f / f"glbx-mdp3-{day}.mbp-1.dbn.zst" for f in folders]
            files = [f for f in files if f.exists()]
            if not files:
                continue
            when = date(int(day[:4]), int(day[4:6]), int(day[6:]))
            tick = float(rc.product_term(product, when)[0]["tick_size"])
            rows = db.DBNStore.from_file(files[0]).to_ndarray()
            ids, counts = np.unique(rows["instrument_id"], return_counts=True)
            rows = rows[rows["instrument_id"] == ids[np.argmax(counts)]]
            bid = rows["bid_px_00"].astype(np.float64) / research.NS
            ask = rows["ask_px_00"].astype(np.float64) / research.NS
            stamps = rows["ts_recv"].astype(np.int64)
            held = np.r_[np.diff(stamps), 0] / research.NS
            local = pd.to_datetime(stamps, utc=True).tz_convert(chicago)
            ok = (rows["bid_px_00"] < 2**62) & (rows["ask_px_00"] < 2**62) & (ask > bid)
            ok &= (local.hour >= 8) & (local.hour < 15) & (held < 60)
            if ok.sum() < 1000:
                continue
            spread = (ask[ok] - bid[ok]) / tick
            weight = held[ok]
            mid = pd.Series((ask[ok] + bid[ok]) / 2 / tick, index=local[ok])
            minute = mid.resample("1min").last().dropna().diff().dropna()
            vol = float(np.sqrt(np.mean(minute**2)))
            mean = float((spread * weight).sum() / weight.sum())
            found.append(
                dict(
                    product=product,
                    day=str(when),
                    spread_ticks=mean,
                    share_one_tick=float(weight[np.isclose(spread, 1)].sum() / weight.sum()),
                    vol_ticks=vol,
                    spread_over_vol=mean / vol,
                )
            )
    table = pd.DataFrame(found)
    summary = (
        table.groupby("product")[["spread_ticks", "share_one_tick", "vol_ticks", "spread_over_vol"]]
        .median()
        .round(3)
        .reset_index()
        .to_dict("records")
    )
    return dict(
        note="Medians over the sampled days. A market order pays about half the spread a "
        "side, so the simulator's one adverse tick a side matches a two-tick spread.",
        by_product=summary,
        rows=found,
    )


def _bracket(panel, rows, side, horizon, entry):
    """Each decision's bracket trade on its side: the result in volatility units, the
    ending (+1 target, -1 stop, 0 neither) and the row where it ends. Missing where there
    is no side or the horizon leaves the decision's contract or known coverage.

    The stop and target stay anchored on the decision close. `close` enters there.
    `next_open` enters at the next minute's first price, which is the carried last trade
    when that minute has none. An entry already beyond the stop or the target is closed
    at once for no gain or loss, and still pays its cost.
    """
    if entry not in ("close", "next_open"):
        raise ValueError("Choose entry at the close or at the next_open")
    cont = np.asarray(panel.base("continuous"), np.float64)
    offset = np.asarray(panel.base("close"), np.float64) - cont
    known = (side != 0) & ~np.isnan(np.asarray(panel.label(f"fwd_{horizon}"))[rows])
    at = rows[known]
    paid = cont[at]
    if entry == "next_open":
        paid = (np.asarray(panel.base("open"), np.float64) - offset)[at + 1]
    unit = np.asarray(panel.base("sigma"), np.float64)[at] * np.sqrt(horizon)
    found = trades.bracket_trades(
        np.asarray(panel.base("high"), np.float64) - offset,
        np.asarray(panel.base("low"), np.float64) - offset,
        cont,
        paid,
        cont[at],
        unit,
        at,
        side[known],
        horizon,
        research.STOP,
        research.TARGET,
    )
    result = np.full(len(rows), np.nan)
    ending = np.full(len(rows), np.nan)
    last = np.full(len(rows), -1, np.int64)
    result[known], ending[known], last[known] = found
    return result, ending, last


def _ledger(product, rows, last, take, usd, dates):
    """The policy's trades as one position at a time for each product: a decision is
    taken only when the previous trade of that product has ended. Results are in US
    dollars for one contract, by the trade's decision date. A product's drawdown follows
    its trades in order. The combined drawdown is on daily totals over all products, so
    it does not depend on the order of trades inside a date."""
    found, everything = {}, []
    for name in dict.fromkeys(product.tolist()):
        mine = np.flatnonzero((product == name) & take)
        mine = mine[np.argsort(rows[mine], kind="stable")]
        kept = mine[trades.sequential(rows[mine], last[mine])]
        dollars = usd[kept]
        years = dates[kept] // 10000
        found[name] = dict(
            trades=len(kept),
            net_usd=float(dollars.sum()),
            usd_per_trade=float(dollars.mean()) if len(kept) else np.nan,
            winners=float((dollars > 0).mean()) if len(kept) else np.nan,
            drawdown_usd=trades.drawdown(dollars),
            by_year={int(y): float(dollars[years == y].sum()) for y in np.unique(years)},
        )
        everything.append((dates[kept], dollars))
    all_dates = np.concatenate([e[0] for e in everything])
    dollars = np.concatenate([e[1] for e in everything])
    days, day = np.unique(all_dates, return_inverse=True)
    daily = np.bincount(day, weights=dollars, minlength=len(days))
    mean = stats.mean_by_date(dollars, all_dates)
    found["all"] = dict(
        trades=len(dollars),
        net_usd=float(dollars.sum()),
        usd_per_trade=mean["mean"],
        usd_per_trade_se=mean["se"],
        daily_drawdown_usd=trades.drawdown(daily),
        by_year={int(y): float(daily[days // 10000 == y].sum()) for y in np.unique(days // 10000)},
    )
    return found


STUDY = {
    "cost": cost_map,
    "screen": screen,
    "events": event_study,
    "volatility": volatility_model,
    "bracket": bracket_model,
    "direction": direction_model,
    "spreads": spread_calibration,
}


def run(name, products, root=research.PANELS, out=STUDIES, **options):
    """Run one study on the latest development panels and store its summary."""
    panels = [research.latest(p, "development", root) for p in products]
    result = STUDY[name](panels, **options)
    code = hashlib.sha256()
    for module in (Path(__file__), Path(stats.__file__), Path(trades.__file__)):
        code.update(module.read_bytes())
    identity = dict(
        study=name,
        panels={p.product: p.manifest["panel_id"] for p in panels},
        peers={p.product: p.manifest.get("peers", {}) for p in panels},
        options=options,
        code=code.hexdigest(),
    )
    study_id = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    folder = Path(out) / f"{name}-{study_id[:12]}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "summary.json").write_text(json.dumps(identity | result, indent=1, default=float))
    return dict(study=name, folder=str(folder), study_id=study_id)
