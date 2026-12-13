"""What followed where a condition held: the outcome card of the panel explorer.

Every card is a look at outcomes and is appended to `looks.jsonl` beside the panels, with a
running count. By default a card reads the playground years, June 2010 to December 2018,
with every label that reaches into 2019 purged. The check years, 2019 to 2022, are read
only by a separate action, logged as a check of that condition. Those years already
informed the stored screens and models, so a check is a development comparison, not an
independent one. Nothing outside the development period is read.

Decision rows are every fifth scheduled minute with a known price, as in the screen. A
move is the label `fwd_h` from the next minute's open (or from the close), in the
horizon's volatility units, beside the round-trip cost in the same units. Its direction
comes from the same move rounded to whole ticks of the decision row. These are
exploration results without fills.
"""

import fcntl
import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from strategy_core import conditions

from . import panel as research
from .json_server import Conflict

EVERY = 5
SPLIT = 20190101  # first clearing date of the check years
SPANS = {
    "play": dict(years="2010 to 2018", first=0, last=SPLIT - 1),
    "check": dict(years="2019 to 2022", first=SPLIT, last=99991231),
}
DETAIL = 60  # the horizon the card first breaks down by year and by product
ENTRIES = ("next_open", "close")
READ = re.compile(r"[A-Za-z0-9-]{8,64}")


def _rows(panel):
    state = np.asarray(panel.base("state"))
    index = np.arange(0, len(state), EVERY)
    return index[state[index] >= 0]


def _read(charts, held, clauses, span, entry):
    """One loaded product's decision rows in the span, with the condition and the
    outcomes."""
    from .studies import cost_ticks

    panel = held.panel
    missing = [n for n in conditions.names(clauses) if n not in held.features]
    if missing:
        return None, missing, held
    rows = _rows(panel)
    dates = panel.base("date")  # memory-mapped: read only the rows used
    day = dates[rows].astype(np.int64)
    bounds = SPANS[span]
    inside = (day >= bounds["first"]) & (day <= bounds["last"])
    rows, day = rows[inside], day[inside]
    match, defined, _ = charts.condition(held, conditions.text(clauses))
    vol = panel.feature("vol_ticks")[rows].astype(np.float64)
    cost = cost_ticks(panel)[rows]
    found = dict(
        day=day,
        year=day // 10000,
        match=match[rows],
        defined=defined[rows],
        horizons={},
    )
    last = len(dates) - 1
    tick_grid = panel.base("tick")
    decision_tick = tick_grid[rows].astype(np.float64)
    entry_rows = np.minimum(rows + 1, last)
    entry_tick = tick_grid[entry_rows].astype(np.float64) if entry == "next_open" else decision_tick
    for h in research.HORIZONS:
        end_rows = np.minimum(rows + h, last)
        if span == "play":
            # Purged before reading any outcome label: no play read indexes a row whose
            # entry or horizon reaches a check year.
            keep = dates[end_rows] < SPLIT
            if entry == "next_open":
                keep &= dates[entry_rows] < SPLIT
        else:
            keep = np.ones(len(rows), dtype=bool)
        kept = rows[keep]
        move = np.full(len(rows), np.nan)
        ticks = np.full(len(rows), np.nan)
        volatility = np.full(len(rows), np.nan)
        if len(kept):
            m = panel.label(f"fwd_{h}")[kept].astype(np.float64)
            if entry == "next_open":
                m = m - panel.label("next_open")[kept].astype(np.float64) / np.sqrt(h)
            # Prices sit on the tick grid, so a move rebuilt from two rounded labels is a
            # whole number of ticks plus a residue. Across a tick-size change (such as
            # 6E's halving), count on the finer grid of the decision, entry and endpoint
            # rows so a one-new-tick move is not rounded to flat.
            end_tick = tick_grid[end_rows[keep]].astype(np.float64)
            finer = np.minimum(np.minimum(decision_tick[keep], entry_tick[keep]), end_tick)
            move[keep] = m
            ticks[keep] = np.round(m * vol[keep] * np.sqrt(h) * (decision_tick[keep] / finer))
            volatility[keep] = panel.label(f"lvol_{h}")[kept].astype(np.float64)
        found["horizons"][h] = dict(
            move=move,
            ticks=ticks,
            cost=cost / (vol * np.sqrt(h)),
            volatility=volatility,
        )
    return found, [], held


def outcomes(
    charts, products, where, span="play", entry="next_open", looks=None, revision=None, read=None
):
    """The outcome card of a condition over the given products, logged as one look.

    `revision`, when given, is the panel revision the caller drew for the first product;
    a card from a rebuilt panel is refused before anything is logged. `read`, when given,
    names the reader's request: a retry with an already-logged read ID, after an answer
    was lost, is the same look and is not logged again. Once logged, a retry must repeat
    the condition, span, entry, requested products, every requested panel's revision and
    the computed card digest; otherwise it is refused with 409."""
    if read is not None and not READ.fullmatch(read):
        raise ValueError("A read ID is 8 to 64 letters, digits or hyphens")
    if span not in SPANS:
        raise ValueError("Choose the play years or the check years")
    if entry not in ENTRIES:
        raise ValueError("Choose entry at the next_open or at the close")
    products = list(dict.fromkeys(products))
    if not products:
        raise ValueError("Choose at least one product")
    clauses = conditions.parse(where)
    if not conditions.is_numeric_only(clauses):
        raise ValueError(
            "Feature-to-feature and temporal condition operators require one-second decision data"
        )
    text = conditions.text(clauses)
    parts, skipped, panels = {}, {}, {}
    # Each product is loaded once, so the revision checked is the one the card reads.
    loaded = {product: charts._load(product) for product in products}
    if revision is not None and loaded[products[0]].revision != revision:
        raise Conflict(f"The {products[0]} panel was rebuilt: reload the page")
    revisions = {}
    for product, held in loaded.items():
        found, missing, held = _read(charts, held, clauses, span, entry)
        panels[product] = held.panel.manifest["panel_id"]
        revisions[product] = held.revision
        if found is None:
            skipped[product] = missing
        else:
            parts[product] = found
    if not parts:
        raise ValueError("No chosen product has every input the condition names")

    def joined(key):
        return np.concatenate([part[key] for part in parts.values()])

    # Each horizon's outcomes are joined once and shared by all its summaries.
    outcome = {
        h: {
            key: np.concatenate([part["horizons"][h][key] for part in parts.values()])
            for key in ("move", "cost", "volatility", "ticks")
        }
        for h in research.HORIZONS
    }

    # Products share calendar dates, and a date's moves are related across products, so
    # whole dates are resampled together.
    day, year = joined("day"), joined("year")
    codes = conditions.date_codes(day)
    match, defined = joined("match"), joined("defined")
    owner = np.concatenate([np.full(len(part["day"]), p) for p, part in parts.items()])

    def card(h, mask):
        found = outcome[h]
        return conditions.summary(
            found["move"], found["cost"], found["volatility"], codes, mask, ticks=found["ticks"]
        )

    horizons = {
        str(h): dict(match=card(h, match), base=card(h, defined)) for h in research.HORIZONS
    }
    # Every horizon is broken down by year and by product within the same look.
    by_year = {
        str(h): [
            dict(
                year=int(y), match=card(h, match & (year == y)), base=card(h, defined & (year == y))
            )
            for y in np.unique(year[defined])
        ]
        for h in research.HORIZONS
    }
    by_product = {
        str(h): [
            dict(
                product=p, match=card(h, match & (owner == p)), base=card(h, defined & (owner == p))
            )
            for p in parts
        ]
        for h in research.HORIZONS
    }
    record = dict(
        at=datetime.now(UTC).isoformat(timespec="seconds"),
        condition=text,
        span=span,
        entry=entry,
        products=list(parts),
        requested=products,
        panels={p: panels[p] for p in parts},
        # Every requested product's revision, skipped ones too: a retry must repeat them.
        revisions=revisions,
        rows=int((match & np.isfinite(outcome[DETAIL]["move"])).sum()),
    )
    if read is not None:
        record["read"] = read
    card = dict(
        condition=text,
        span=span,
        years=SPANS[span]["years"],
        entry=entry,
        every=EVERY,
        products=list(parts),
        skipped=skipped,
        panels=record["panels"],
        decisions=int(defined.sum()),
        matches=int(match.sum()),
        dates=len(np.unique(day[match])),
        horizons=horizons,
        detail=DETAIL,
        by_year=by_year,
        by_product=by_product,
        note=(
            "Exploration without fills. Moves and cost are in the horizon's volatility units;"
            " forward volatility is the log of realized volatility over the horizon to the"
            " decision's volatility scale."
        ),
    )
    # A card that cannot be sent is not shown, so it must not count as a look. Its digest
    # pins the computed evidence so a retry after changed assumptions cannot reuse the look.
    payload = json.dumps(card, sort_keys=True, allow_nan=False)
    record["digest"] = hashlib.sha256(payload.encode()).hexdigest()
    card["look"] = log_look(looks or Path(charts.root).parent / "looks.jsonl", record)
    return card


def log_look(path, record):
    """Append one look and return the running counts: all looks, and this condition's
    looks and checks. A condition is the same in any order of its clauses. A record whose
    `read` is already logged is a retry of that look: nothing is appended and its counts
    are returned again. A truncated line left by an interrupted append (which could never
    have returned a card) is kept for diagnosis, skipped in counts, and followed by a
    newline before the next record."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            handle.seek(0)
            text = handle.read()
            earlier = []
            for line in text.splitlines():
                if not line.strip():
                    continue
                try:
                    earlier.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
            read = record.get("read")
            retried = next(
                (k for k, r in enumerate(earlier) if read is not None and r.get("read") == read),
                None,
            )
            if retried is None:
                lead = "\n" if text and not text.endswith("\n") else ""
                handle.write(lead + json.dumps(record, separators=(",", ":")) + "\n")
                handle.flush()
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
    if retried is not None:
        first = earlier[retried]
        if _identity(first) != _identity(record):
            raise Conflict("That read ID belongs to another card: read the outcomes again")
        return _counts(earlier[:retried], first)
    return _counts(earlier, record)


def _identity(record):
    """What a retried read must repeat to be the same look: the condition, the span, the
    entry, the requested products in order, the panel revision of each and the digest of
    the computed card."""
    return (
        _key(record["condition"]),
        record.get("span"),
        record.get("entry"),
        record.get("requested"),
        record.get("revisions"),
        record.get("digest"),
    )


def _key(condition):
    return conditions.key(conditions.parse(condition))


def _counts(earlier, record):
    this = _key(record["condition"])
    same = [r for r in earlier if r.get("condition") and _key(r["condition"]) == this]
    return dict(
        number=len(earlier) + 1,
        condition_looks=len(same) + 1,
        condition_checks=sum(r.get("span") == "check" for r in same) + (record["span"] == "check"),
    )
