"""The `combine` study: every combination of the switched-on side rules, against a noise
band from the same search with sides flipped on whole dates.

Declared before reading: the search takes every side rule whose switch is on in
`rules.py`, alone and in all-agree combinations of two and three (with `votes`, also the
majority of every three). A combination's side is +1 or -1 where all its rules agree, or
where at least two of three vote for it, and none otherwise. Each side is exited by the
`bracket` study's bracket: stop 1 and target 2 in volatility units, held up to the
horizon, entered at the next minute's open, less the round-trip cost in the same units.
Decisions are every 15 scheduled minutes on the walk-forward test years 2015 to 2022, and
every combination is scored on the same eligible rows: those where every rule of the
search is defined and both sides' brackets have an outcome.

A combination's score is the t statistic of its mean net result per trade, with whole
clearing dates as clusters. The noise band repeats the whole search many times with
every rule's side flipped on each date independently with probability one half, the
same dates for every rule and product, so the rules' frequencies and correlations are
kept and only their direction is made meaningless. Its threshold is the declared quantile
of the best score of each repetition. A combination is a lead when its score clears that
threshold and its
mean net result is more than two date-resampled standard errors above zero. A lead still
needs a robustness check declared before its runs are read, and then the model filter as
its own declared run, before it can be frozen.

Rules need no training, so the years before 2015 are not read. Every run appends its
combinations to `combinations.jsonl` beside the studies, so the number of combinations
ever tried can be set against any lead. These are exploration results without fills.
"""

import fcntl
import itertools
import json
import os
import uuid
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
from strategy_core import research_stats as stats

from . import panel as research
from . import periods, studies, study_traces
from . import rules as registry
from .panel_chart import reviewable

DECLARED = dict(
    horizon=60,
    every=15,
    entry="next_open",
    stops="level",
    cost_model="base",
    first_test=2015,
    last_test=2022,
    max_size=3,
    votes=False,
    draws=1000,
    quantile=0.95,
    seed=2026,
)
DETAIL = 10  # combinations reported by product and by year, best score first


def combinations(ids, max_size=3, votes=False):
    """The declared search over rule ids: `(name, kind, ids)` for each rule alone, every
    all-agree group of two up to `max_size`, and with `votes` every majority of three."""
    ids = list(ids)
    if len(set(ids)) != len(ids):
        raise ValueError("Name each rule once")
    found = [(f"one:{i}", "one", (i,)) for i in ids]
    for size in range(2, max_size + 1):
        found += [
            ("all:" + "+".join(group), "all", group) for group in itertools.combinations(ids, size)
        ]
    if votes:
        found += [
            ("vote:" + "+".join(group), "vote", group) for group in itertools.combinations(ids, 3)
        ]
    return found


def combined(kind, columns):
    """A combination's side from its rules' sides (one row each): all agree, or a
    majority of three. Rows where any rule is unknown are NaN."""
    stacked = np.vstack(columns)
    unknown = np.isnan(stacked).any(axis=0)
    total = np.nan_to_num(stacked).sum(axis=0)
    if kind == "one":
        found = stacked[0]
    elif kind == "all":
        found = np.where(np.abs(total) == len(columns), np.sign(total), 0.0)
    elif kind == "vote":
        # A majority of the rules, counting each side's votes apart: two longs against a
        # short is long, and an abstention is no vote.
        need = len(columns) // 2 + 1
        longs, shorts = (stacked > 0).sum(axis=0), (stacked < 0).sum(axis=0)
        found = np.where(longs >= need, 1.0, np.where(shorts >= need, -1.0, 0.0))
    else:
        raise ValueError(f"Unknown combination kind {kind!r}")
    return np.where(unknown, np.nan, found)


def _finite(value):
    """A float for strict JSON, or None when missing or non-finite."""
    return float(value) if value is not None and np.isfinite(value) else None


def _clean_stat(found):
    """Sanitize a `mean_by_date` dictionary so empty subgroups emit None rather than NaN."""
    return dict(
        mean=_finite(found["mean"]),
        se=_finite(found["se"]),
        rows=int(found["rows"]),
        dates=int(found["dates"]),
    )


def _decisions(panels, chosen, options):
    """Eligible decision rows of every panel: each rule's side, both sides' net result
    and the date and product of each row."""
    h = options["horizon"]
    first, last = options["first_test"], options["last_test"]
    declared_years = list(range(first, last + 1))
    parts, excluded = [], {}
    for panel in panels:
        # Enforce the development period (manifest, dates, end_ns cutoff and rolls)
        # before reading any outcome column.
        reviewable(panel)
        start = date.fromisoformat(panel.manifest["start"])
        end = date.fromisoformat(panel.manifest["end"])
        # A bounded build would answer for fewer dates than the search declares.
        if start > date(first, 1, 1) or end < date(last, 12, 31):
            raise ValueError(
                f"The {panel.product} panel ({start} to {end}) does not cover the test years"
                f" {first} to {last}"
            )
        all_dates = np.asarray(panel.base("date"))
        rows = studies._rows(panel, options["every"])
        years = all_dates[rows] // 10000
        present = set(np.unique(years).tolist())
        missing_years = [y for y in declared_years if y not in present]
        if missing_years:
            raise ValueError(
                f"The {panel.product} panel does not cover the test years {first} to {last}"
                f" (missing {missing_years})"
            )
        # Drop decisions whose full horizon reaches into a clearing date past `last_test`.
        in_span = (years >= first) & (years <= last)
        in_span &= (rows + h < len(all_dates)) & (
            all_dates[np.minimum(rows + h, len(all_dates) - 1)] // 10000 <= last
        )
        rows = rows[in_span]
        sides = np.vstack([registry.sides(rule, panel, rows) for rule in chosen])
        net = []
        cost = studies.cost_ticks(panel, options["cost_model"])[rows] / (
            np.asarray(panel.feature("vol_ticks"), np.float64)[rows] * np.sqrt(h)
        )
        for direction in (1.0, -1.0):
            gross = studies._bracket(
                panel, rows, np.full(len(rows), direction), h, options["entry"], options["stops"]
            )[0]
            net.append(gross - cost)
        keep = ~np.isnan(sides).any(axis=0) & ~np.isnan(net[0]) & ~np.isnan(net[1])
        if not keep.any():
            missing = [r["id"] for r, s in zip(chosen, sides, strict=True) if np.isnan(s).all()]
            excluded[panel.product] = missing
            continue
        parts.append(
            dict(
                product=panel.product,
                date=np.asarray(panel.base("date"))[rows[keep]].astype(np.int64),
                sides=sides[:, keep],
                long=net[0][keep],
                short=net[1][keep],
            )
        )
    if not parts:
        raise ValueError("No panel has an eligible decision for every rule of the search")
    return parts, excluded


def _sums(side, long, short, day, size):
    """Per-date sums for one combination: the net result as drawn (P), as flipped (Q),
    and the trade count. A flipped long is a short and the reverse."""
    up, down = side > 0, side < 0
    taken = up | down

    def total(values, mask):
        return np.bincount(day[mask], values[mask], minlength=size)

    drawn = total(long, up) + total(short, down)
    flipped = total(short, up) + total(long, down)
    return drawn, flipped, np.bincount(day[taken], minlength=size).astype(np.float64)


def _scores(drawn, flipped, count, flip):
    """Clustered t statistics of each combination's mean net per trade, with whole dates
    flipped where `flip` is 1. Arrays are combinations by dates; `flip` is dates by draws
    (or one column for the result as drawn)."""
    trades = count.sum(axis=1)[:, None]
    active_dates = (count > 0).sum(axis=1)[:, None]
    gap = flipped - drawn
    s = drawn.sum(axis=1)[:, None] + gap @ flip
    s2 = (drawn**2).sum(axis=1)[:, None] + (flipped**2 - drawn**2) @ flip
    sn = (drawn * count).sum(axis=1)[:, None] + (gap * count) @ flip
    n2 = (count**2).sum(axis=1)[:, None]
    # Bound potential cancellation from both the drawn/flipped rewrite and s2 - mean^2*n2.
    mag2 = (drawn**2 + flipped**2).sum(axis=1)[:, None]
    eligible = (trades > 0) & (active_dates >= 2)
    with np.errstate(invalid="ignore", divide="ignore"):
        mean = s / trades
        spread = s2 - 2 * mean * sn + mean**2 * n2
        safe_floor = np.maximum((1e-9 * np.abs(s)) ** 2, 1e-10 * (mag2 + mean**2 * n2))
        fast_ok = eligible & (spread > safe_floor)
        out = np.where(fast_ok, s / np.sqrt(spread), np.nan)
    # Any eligible entry whose expanded variance could be affected by floating-point
    # cancellation is recomputed directly from centered per-date residuals.
    suspect = eligible & ~fast_ok
    if suspect.any():
        ks, js = np.nonzero(suspect)
        for k, j in zip(ks.tolist(), js.tolist(), strict=True):
            y = np.where(flip[:, j] > 0.5, flipped[k], drawn[k])
            c = count[k]
            exact_s = float(y.sum())
            exact_mean = exact_s / float(c.sum())
            resid = y - exact_mean * c
            exact_spread = float((resid * resid).sum())
            exact_scale = float((y * y).sum() + (exact_mean**2) * (c * c).sum())
            exact_floor = max((1e-9 * abs(exact_s)) ** 2, 1e-18 * exact_scale)
            if exact_spread > exact_floor:
                out[k, j] = exact_s / float(np.sqrt(exact_spread))
    return out


def chosen_rules(rule_ids=None, catalog=None):
    """The rules of a search: the switched-on ones, or a subset of them named by id, in
    registry order so that a combination has one name whatever order they were given in.
    `catalog` replaces the registry, for tests."""
    catalog = registry.RULES if catalog is None else catalog
    on = registry.switched_on(catalog)
    if rule_ids is None:
        chosen = on
    else:
        known = registry.by_id(catalog)
        for rule_id in rule_ids:
            if rule_id not in known:
                raise ValueError(f"No rule {rule_id} in the registry")
            if known[rule_id]["switch"] != "on":
                raise ValueError(f"Rule {rule_id} is switched off: switch it on in rules.py")
        chosen = [rule for rule in on if rule["id"] in set(rule_ids)]
    if not chosen:
        raise ValueError("Switch on at least one side rule")
    return chosen


def _options(options):
    """The declared options with any changes, refused when a run could not honour them."""
    options = DECLARED | options
    if set(options) - set(DECLARED):
        raise ValueError(f"Unknown options {sorted(set(options) - set(DECLARED))}")
    if options["horizon"] not in research.HORIZONS:
        raise ValueError(f"Choose a horizon from {list(research.HORIZONS)}")
    if not 1 <= options["max_size"] <= 3:
        raise ValueError("Combine one to three rules")
    if options["draws"] < 100:
        raise ValueError("Give at least 100 noise-band draws")
    if not 0.5 <= options["quantile"] < 1:
        raise ValueError("Give a band quantile from 0.5 to below 1")
    if options["cost_model"] != "base":
        raise ValueError(
            "Combine studies use the base cost model; spread costs are reserved for"
            " candidate checks"
        )
    if options["entry"] not in ("close", "next_open"):
        raise ValueError("Choose entry at the close or at the next_open")
    if options["stops"] not in ("level", "gap"):
        raise ValueError("Choose stops filled at their level or at the gap")
    if options["first_test"] > options["last_test"]:
        raise ValueError("The first test year comes after the last")
    dev_start, dev_end = periods.DEVELOPMENT
    if options["first_test"] < dev_start.year or options["last_test"] > dev_end.year:
        raise ValueError(
            f"Combine test years must stay inside the development period "
            f"({dev_start.year} to {dev_end.year})"
        )
    return options


def _declaration(options):
    """Build the stored declaration from the effective options plus the fixed scoring
    and lead-screen rules."""
    entry_label = "the next minute's open" if options["entry"] == "next_open" else "the close"
    stop_label = "level stops" if options["stops"] == "level" else "gap stops"
    vote_label = ", plus majorities of three" if options["votes"] else ""
    scoring = __doc__.split("Declared before reading:")[1].split("\n\n")[1].strip()
    return (
        f"Search switched-on side rules alone and in all-agree groups up to size "
        f"{options['max_size']}{vote_label}. Exits use the bracket study's bracket "
        f"(stop {research.STOP:g}, target {research.TARGET:g} in volatility units, "
        f"{stop_label}, horizon {options['horizon']} scheduled minutes, entered at "
        f"{entry_label}, less {options['cost_model']} round-trip cost). Decisions are "
        f"every {options['every']} scheduled minutes on test years "
        f"{options['first_test']} to {options['last_test']} whose full horizon stays "
        f"within {options['last_test']}, scored on identical eligible rows across all "
        f"combinations (noise band: {options['draws']} whole-date flips, quantile "
        f"{options['quantile']:g}, seed {options['seed']}).\n\n{scoring}"
    )


def plan(rule_ids=None, catalog=None, **options):
    """The search a run would make, without reading any panel or outcome: the declared
    options, the rules with their inputs, and every combination's name."""
    options = _options(options)
    chosen = chosen_rules(rule_ids, catalog)
    search = combinations([r["id"] for r in chosen], options["max_size"], options["votes"])
    return dict(
        options=options,
        rules=[dict(id=r["id"], inputs=r["inputs"], form=r["form"]) for r in chosen],
        combinations=len(search),
        names=[name for name, _, _ in search],
    )


def combine(panels, rule_ids=None, catalog=None, **options):
    """Run the declared search on the panels. `rule_ids` replaces the switched-on rules
    with named ones."""
    options = _options(options)
    chosen = chosen_rules(rule_ids, catalog)
    search = combinations([r["id"] for r in chosen], options["max_size"], options["votes"])
    parts, excluded = _decisions(panels, chosen, options)
    day_of = np.concatenate([p["date"] for p in parts])
    dates, day = np.unique(day_of, return_inverse=True)
    product = np.concatenate([np.full(len(p["date"]), p["product"]) for p in parts])
    sides = np.hstack([p["sides"] for p in parts])
    long = np.concatenate([p["long"] for p in parts])
    short = np.concatenate([p["short"] for p in parts])
    index = {r["id"]: k for k, r in enumerate(chosen)}

    def side_of(kind, group):
        return combined(kind, [sides[index[i]] for i in group])

    drawn, flipped, count = (
        np.vstack(found)
        for found in zip(
            *(
                _sums(side_of(kind, group), long, short, day, len(dates))
                for _, kind, group in search
            ),
            strict=True,
        )
    )
    score = _scores(drawn, flipped, count, np.zeros((len(dates), 1)))[:, 0]
    if not np.isfinite(score).any():
        raise ValueError("Too little evidence: no combination has a score on these rows")
    rng = np.random.default_rng(options["seed"])
    best = []
    for start in range(0, options["draws"], 100):
        flip = rng.integers(0, 2, size=(len(dates), min(100, options["draws"] - start)))
        scores = _scores(drawn, flipped, count, flip.astype(float))
        if not np.isfinite(scores).any(axis=0).all():
            raise ValueError("Too little evidence: a noise-band draw has no score")
        best.append(np.nanmax(scores, axis=0))
    best = np.concatenate(best)
    threshold = float(np.quantile(best, options["quantile"]))
    trades = count.sum(axis=1)
    mean = drawn.sum(axis=1) / np.maximum(trades, 1)
    order = np.argsort(-np.nan_to_num(score, nan=-np.inf), kind="stable")
    table = [
        dict(
            name=search[k][0],
            kind=search[k][1],
            rules=list(search[k][2]),
            trades=int(trades[k]),
            mean=float(mean[k]) if trades[k] else None,
            t=float(score[k]) if np.isfinite(score[k]) else None,
        )
        for k in order
    ]

    declared_years = list(range(options["first_test"], options["last_test"] + 1))
    day_years = day_of // 10000
    products_in_parts = list(dict.fromkeys(product.tolist()))

    def detail(k):
        side = side_of(search[k][1], search[k][2])
        net = np.where(side > 0, long, np.where(side < 0, short, np.nan))
        overall = _clean_stat(stats.mean_by_date(net, day_of))
        measured = (
            overall["dates"] >= 2
            and overall["mean"] is not None
            and overall["se"] is not None
            and overall["se"] > 1e-9 * abs(overall["mean"])
        )
        return dict(
            name=search[k][0],
            mean=overall["mean"],
            se=overall["se"],
            screen=bool(measured and overall["mean"] > 2 * overall["se"]),
            clears_band=bool(np.isfinite(score[k]) and score[k] > threshold),
            by_product={
                p: _clean_stat(stats.mean_by_date(np.where(product == p, net, np.nan), day_of))
                for p in products_in_parts
            },
            by_year={
                y: _clean_stat(stats.mean_by_date(np.where(day_years == y, net, np.nan), day_of))
                for y in declared_years
            },
        )

    # The best few by score, and every combination that clears the band, so that each
    # possible lead is checked against its own screen.
    shown = [
        k
        for rank, k in enumerate(order)
        if np.isfinite(score[k]) and (rank < DETAIL or score[k] > threshold)
    ]
    detailed = [detail(k) for k in shown]
    leads = [d["name"] for d in detailed if d["screen"] and d["clears_band"]]
    return dict(
        declared=_declaration(options),
        rules=[r["id"] for r in chosen],
        combinations=len(search),
        eligible={
            p: {y: int(((product == p) & (day_years == y)).sum()) for y in declared_years}
            for p in products_in_parts
        },
        excluded=excluded,
        dates=len(dates),
        band=dict(
            draws=options["draws"],
            quantile=options["quantile"],
            threshold=threshold,
            best={str(q): float(np.quantile(best, q)) for q in (0.5, 0.9, 0.95, 0.99)},
        ),
        table=table,
        detail=detailed,
        leads=leads,
        units="volatility over the horizon; net subtracts the round-trip cost",
    )


def _publish(identity, result, out):
    """Publish a combine summary atomically through a sibling temporary file so an
    interrupted retry never truncates a previously published summary, archiving both
    overwritten and new summary bytes under `<out>/evidence/`."""
    study_id = studies._study_id(identity)
    out = Path(out)
    folder = out / f"{identity['study']}-{study_id[:12]}"
    folder.mkdir(parents=True, exist_ok=True)
    summary_path = folder / "summary.json"
    if summary_path.is_file():
        study_traces.archive_bytes(out, summary_path.read_bytes())
    payload = json.dumps(identity | result, indent=1, allow_nan=False).encode("utf-8")
    study_traces.archive_bytes(out, payload)
    staging = folder / f".partial-{uuid.uuid4().hex[:12]}.json"
    try:
        with open(staging, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staging, summary_path)
    except BaseException:
        staging.unlink(missing_ok=True)
        raise
    return dict(study=identity["study"], folder=str(folder), study_id=study_id)


def run(products, root=research.PANELS, out=studies.STUDIES, rule_ids=None, **options):
    """Run and store the study on the latest development panels, and count its
    combinations in `combinations.jsonl` beside the studies."""
    panels = [research.latest(p, "development", root) for p in products]
    options = _options(options)
    rules = [r["id"] for r in chosen_rules(rule_ids)]
    named = dict(options, rules=rules) if rule_ids is not None else options
    identity = studies._identity("combine", panels, named, also=(registry.__file__, __file__))
    result = combine(panels, rule_ids=rule_ids, **options)
    attempted = [row["name"] for row in result["table"]]
    scored = [row["name"] for row in result["table"] if row["t"] is not None]
    # Counted and published under one exclusive ledger lock: a run that stops during
    # publication is an attempt on record without corrupting any earlier summary, and
    # overlapping runs publish in ledger order so counts never move backward.
    kept = {}

    def publish_with(count):
        kept.update(_publish(identity, result | dict(count=count), out))

    count = count_run(
        Path(out).parent / "combinations.jsonl",
        dict(
            at=datetime.now(UTC).isoformat(timespec="seconds"),
            study_id=studies._study_id(identity),
            products=list(products),
            names=attempted,
            scored=scored,
        ),
        publish=publish_with,
    )
    return kept | dict(count=count, leads=result["leads"])


def count_run(path, record, publish=None):
    """Append one run's combinations and return the running counts: runs, combinations
    attempted in all runs, combinations with a finite score (None if an older ledger line
    omitted `scored`), distinct combinations ever tried, and lines that could not be
    read. When `publish` is given, it runs while the ledger lock is still held so
    overlapping runs publish summaries in ledger order."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            handle.seek(0)
            text = handle.read()
            earlier, unreadable = [], 0
            for line in text.splitlines():
                if not line.strip():
                    continue
                try:
                    earlier.append(json.loads(line))
                except json.JSONDecodeError:
                    unreadable += 1
            # Start on a new line after a line an interrupted append left unfinished.
            lead = "\n" if text and not text.endswith("\n") else ""
            handle.write(lead + json.dumps(record, separators=(",", ":"), allow_nan=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
            every = [*earlier, record]
            all_have_scored = all("scored" in r for r in every)
            count = dict(
                runs=len(every) + unreadable,
                attempted=sum(len(r["names"]) for r in every),
                scored=sum(len(r["scored"]) for r in every) if all_have_scored else None,
                distinct=len({name for r in every for name in r["names"]}),
                unreadable=unreadable,
            )
            if publish is not None:
                publish(count)
            return count
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
