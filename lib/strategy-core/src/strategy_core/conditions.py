"""Conditions over decision-time inputs, and what followed where they held.

A condition is a conjunction of clauses such as `mom_60 > 0; rsi_15 < 40`. It holds at a
row only where every input it names is known and every clause is true, so a missing input
never counts as a match or as a miss: such a row is outside the condition's domain.

These are exploration tools. An outcome summary has no fills and counts as one look at
the outcomes of that condition: the caller must record it.
"""

import re

import numpy as np

from .research_stats import ratio_by_date

OPERATORS = {
    ">=": np.greater_equal,
    "<=": np.less_equal,
    "!=": np.not_equal,
    ">": np.greater,
    "<": np.less,
    "=": np.equal,
}
MAX_CLAUSES = 8
_CLAUSE = re.compile(r"^\s*([A-Za-z][A-Za-z0-9_.]*)\s*(>=|<=|!=|>|<|=)\s*(\S+)\s*$")


def parse(text):
    """Clauses `(input, operator, value)` from text such as `mom_60 > 0; rsi_15 < 40`."""
    parts = [part for part in str(text).split(";") if part.strip()]
    if not parts:
        raise ValueError("Give at least one clause, such as mom_60 > 0")
    if len(parts) > MAX_CLAUSES:
        raise ValueError(f"Give at most {MAX_CLAUSES} clauses")
    clauses = []
    for part in parts:
        found = _CLAUSE.match(part)
        if not found:
            raise ValueError(f"Write each clause as input, operator, number: {part.strip()!r}")
        name, operator, raw = found.groups()
        try:
            value = float(raw)
        except ValueError:
            raise ValueError(f"{raw!r} is not a number") from None
        if not np.isfinite(value):
            raise ValueError(f"{raw!r} is not a finite number")
        clauses.append((name, operator, value))
    return clauses


def number(value):
    """The shortest text that reads back as exactly this number."""
    value = float(value)
    return str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(value)


def text(clauses):
    """The canonical text of clauses, the form logged, cached and compared. It is lossless:
    parsing it gives the same clauses."""
    return "; ".join(f"{name} {operator} {number(value)}" for name, operator, value in clauses)


def key(clauses):
    """An identity of a condition that ignores the order of its clauses and repeats, so
    clauses entered in another order count as the same condition."""
    return text(sorted(set(clauses)))


def names(clauses):
    return list(dict.fromkeys(name for name, _, _ in clauses))


def evaluate(clauses, column, rows=None):
    """Where the condition holds and where it is defined, as two boolean arrays.

    `column(name)` returns an input's values; `rows` selects rows of it (all by default).
    """
    match = defined = None
    for name, operator, value in clauses:
        values = np.asarray(column(name), np.float64)
        if rows is not None:
            values = values[rows]
        known = np.isfinite(values)
        true = OPERATORS[operator](np.where(known, values, 0.0), value) & known
        match = true if match is None else match & true
        defined = known if defined is None else defined & known
    return match, defined


def runs(match):
    """First and last index of each run of consecutive true values."""
    edges = np.diff(np.r_[False, np.asarray(match, bool), False].astype(np.int8))
    return np.flatnonzero(edges == 1), np.flatnonzero(edges == -1) - 1


def _finite(value):
    return float(value) if value is not None and np.isfinite(value) else None


def summary(move, cost, volatility, day, mask, ticks=None, resamples=500, seed=2026):
    """Mean move, share up, mean cost and mean forward volatility over the rows in `mask`,
    each with a standard error from resampling whole dates.

    `day` is each row's date as a small integer code (see `date_codes`). `move` and
    `cost` are in the horizon's volatility units. `ticks`, when given, is the same move in
    whole ticks and decides direction, since a move rebuilt from rounded labels can miss
    zero by a little. `up` is the share of moves that were not flat that rose, and `flat`
    the share of flat moves. Rows with an unknown move are left out. A statistic with
    nothing to measure, such as the up share when every move was flat, is None, and so is
    a standard error from fewer than two dates, which resampling cannot estimate."""
    keep = mask & np.isfinite(move)
    if ticks is not None:
        keep &= np.isfinite(ticks)
    if not keep.any():
        return dict(rows=0, dates=0)
    codes = day[keep]
    size = int(codes.max()) + 1
    count = np.bincount(codes, minlength=size).astype(np.float64)
    used = count > 0

    def by_date(values, weights=None):
        base = count if weights is None else np.bincount(codes, weights, minlength=size)
        total = np.bincount(codes, values * (1 if weights is None else weights), minlength=size)
        return ratio_by_date(total[used & (base > 0)], base[used & (base > 0)], resamples, seed)

    sign = np.sign(move[keep] if ticks is None else ticks[keep])
    moved = (sign != 0).astype(np.float64)
    mean = by_date(move[keep])
    up = by_date((sign > 0).astype(np.float64), moved)
    flat = by_date(1.0 - moved)

    def spread(found):
        return _finite(found["se"]) if found["dates"] >= 2 else None

    result = dict(
        rows=mean["rows"],
        dates=mean["dates"],
        mean=_finite(mean["mean"]),
        mean_se=spread(mean),
        up=_finite(up["mean"]) if moved.any() else None,
        up_se=spread(up) if moved.any() else None,
        flat=_finite(flat["mean"]),
    )
    for name, values in (("cost", cost[keep]), ("volatility", volatility[keep])):
        known = np.isfinite(values)
        result[name] = float(values[known].mean()) if known.any() else None
    return result


def date_codes(dates):
    """Each row's date as an index into the sorted distinct dates."""
    return np.unique(np.asarray(dates), return_inverse=True)[1]
