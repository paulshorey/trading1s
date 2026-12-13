"""Conditions over decision-time inputs, and what followed where they held.

A condition is a conjunction of clauses such as `mom_60 > 0; rsi_15 < 40`,
feature-to-feature comparisons (`rsi_15 > rsi_60`), and causal temporal clauses
(`was_true(rsi_15 < 30, 300)`, `crossed_above(rsi_15, 30)`, `crossed_below(rsi_15, rsi_60)`,
`flipped(bull_div_low_15, 1, 60)`). It holds at a row only where every clause is defined
and true, so a missing input never counts as a match or as a miss: such a row is outside
the condition's domain.

Feature-to-feature and temporal clauses are supported on one-second decision series;
the archived minute panel accepts numeric comparisons (`input op number`) only.
Temporal clauses operate on scheduled decision seconds within a clearing date. Every
temporal clause requires a complete, finite causal lookback window in the evaluated
series — `[t - window, t]` for `was_true`, `[t - 1, t]` for `crossed_above`/`crossed_below`,
and `[t - window - 1, t]` for `flipped` — so missing history or truncated session prefixes
never bias defined counts or match shares, and every defined row also has finite current
operands at `t`.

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
_IDENT = re.compile(r"^[A-Za-z][A-Za-z0-9_.]*$")
_CLAUSE = re.compile(r"^\s*([A-Za-z][A-Za-z0-9_.]*)\s*(>=|<=|!=|>|<|=)\s*(\S+)\s*$")
_CALL = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*\((.*)\)\s*$")
_WINDOW = re.compile(r"^\d+$")


def _parse_ident(raw):
    token = raw.strip()
    try:
        float(token)
    except ValueError:
        pass
    else:
        raise ValueError(f"{token!r} is not a valid input name")
    if not _IDENT.fullmatch(token):
        raise ValueError(f"{token!r} is not a valid input name")
    return token


def _parse_number(raw):
    token = raw.strip()
    try:
        value = float(token)
    except ValueError:
        raise ValueError(f"{token!r} is not a number") from None
    if not np.isfinite(value):
        raise ValueError(f"{token!r} is not a finite number")
    return value


def _parse_rhs(raw):
    token = raw.strip()
    try:
        value = float(token)
    except ValueError:
        if _IDENT.fullmatch(token):
            return token
        raise ValueError(f"{token!r} is not a number or input name") from None
    if not np.isfinite(value):
        raise ValueError(f"{token!r} is not a finite number")
    return value


def _parse_window(raw):
    token = raw.strip()
    if not _WINDOW.fullmatch(token):
        raise ValueError(f"Window seconds must be a non-negative integer: {token!r}")
    return int(token)


def _parse_simple(part):
    found = _CLAUSE.match(part)
    if not found:
        raise ValueError(f"Write each clause as input, operator, number or input: {part.strip()!r}")
    name, operator, raw = found.groups()
    return (_parse_ident(name), operator, _parse_rhs(raw))


def _parse_clause(part):
    call = _CALL.match(part)
    if call:
        func, raw_args = call.groups()
        args = [a.strip() for a in raw_args.split(",")]
        if func == "was_true":
            if len(args) != 2:
                raise ValueError(f"was_true requires (clause, window_seconds): {part.strip()!r}")
            return ("was_true", _parse_simple(args[0]), _parse_window(args[1]))
        if func in ("crossed_above", "crossed_below"):
            if len(args) != 2:
                raise ValueError(f"{func} requires (input, threshold_or_input): {part.strip()!r}")
            return (func, _parse_ident(args[0]), _parse_rhs(args[1]))
        if func == "flipped":
            if len(args) != 3:
                raise ValueError(
                    f"flipped requires (input, target_value, window_seconds): {part.strip()!r}"
                )
            return (
                "flipped",
                _parse_ident(args[0]),
                _parse_number(args[1]),
                _parse_window(args[2]),
            )
        raise ValueError(f"Unknown condition function: {func!r}")
    return _parse_simple(part)


def _is_simple(clause):
    return len(clause) == 3 and isinstance(clause[1], str) and clause[1] in OPERATORS


def has_temporal(clauses):
    """Whether any clause requires sequential lookback over scheduled decision seconds."""
    return any(not _is_simple(clause) for clause in clauses)


def is_numeric_only(clauses):
    """Whether every clause is a point-in-time numeric comparison (`input op number`)."""
    return all(_is_simple(clause) and not isinstance(clause[2], str) for clause in clauses)


def parse(text):
    """Parse condition clauses such as `mom_60 > 0; rsi_15 > rsi_60; was_true(rsi_15 < 30, 60)`."""
    parts = [part for part in str(text).split(";") if part.strip()]
    if not parts:
        raise ValueError("Give at least one clause, such as mom_60 > 0")
    if len(parts) > MAX_CLAUSES:
        raise ValueError(f"Give at most {MAX_CLAUSES} clauses")
    return [_parse_clause(part) for part in parts]


def number(value):
    """The shortest text that reads back as exactly this number."""
    value = float(value)
    return str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(value)


def _format_rhs(rhs):
    return rhs if isinstance(rhs, str) else number(rhs)


def _format_clause(clause):
    if _is_simple(clause):
        name, operator, rhs = clause
        return f"{name} {operator} {_format_rhs(rhs)}"
    kind = clause[0]
    if kind == "was_true":
        _, inner, window = clause
        return f"was_true({_format_clause(inner)}, {int(window)})"
    if kind in ("crossed_above", "crossed_below"):
        _, lhs, rhs = clause
        return f"{kind}({lhs}, {_format_rhs(rhs)})"
    if kind == "flipped":
        _, lhs, target, window = clause
        return f"flipped({lhs}, {number(target)}, {int(window)})"
    raise ValueError(f"Unknown clause: {clause!r}")


def text(clauses):
    """The canonical text of clauses, the form logged, cached and compared. It is lossless:
    parsing it gives the same clauses."""
    return "; ".join(_format_clause(clause) for clause in clauses)


def _sort_key(clause):
    if _is_simple(clause):
        name, operator, rhs = clause
        if isinstance(rhs, str):
            return (1, name, operator, rhs)
        return (0, name, operator, float(rhs))
    kind = clause[0]
    if kind == "was_true":
        _, inner, window = clause
        return (2, _sort_key(inner), int(window))
    if kind in ("crossed_above", "crossed_below"):
        _, lhs, rhs = clause
        if isinstance(rhs, str):
            return (4, kind, lhs, rhs)
        return (3, kind, lhs, float(rhs))
    if kind == "flipped":
        _, lhs, target, window = clause
        return (5, lhs, float(target), int(window))
    raise ValueError(f"Unknown clause: {clause!r}")


def key(clauses):
    """An identity of a condition that ignores the order of its clauses and repeats, so
    clauses entered in another order count as the same condition."""
    return text(sorted(set(clauses), key=_sort_key))


def _clause_names(clause):
    if _is_simple(clause):
        name, _, rhs = clause
        return (name, rhs) if isinstance(rhs, str) else (name,)
    kind = clause[0]
    if kind == "was_true":
        return _clause_names(clause[1])
    if kind in ("crossed_above", "crossed_below"):
        _, lhs, rhs = clause
        return (lhs, rhs) if isinstance(rhs, str) else (lhs,)
    if kind == "flipped":
        return (clause[1],)
    raise ValueError(f"Unknown clause: {clause!r}")


def names(clauses):
    found = []
    for clause in clauses:
        found.extend(_clause_names(clause))
    return list(dict.fromkeys(found))


def _window_any(mask, window):
    """Causal rolling OR over [max(0, t - window), t] inclusive."""
    arr = np.asarray(mask, dtype=bool)
    n = len(arr)
    if n == 0:
        return np.zeros(0, dtype=bool)
    if window <= 0:
        return arr.copy()
    width = min(int(window), n) + 1
    csum = np.empty(n + 1, dtype=np.int64)
    csum[0] = 0
    np.cumsum(arr, dtype=np.int64, out=csum[1:])
    idx = np.arange(1, n + 1, dtype=np.int64)
    start = np.maximum(0, idx - width)
    return (csum[idx] - csum[start]) > 0


def _window_all(mask, window):
    """Causal rolling AND requiring all (window + 1) rows in [t - window, t] to be true."""
    arr = np.asarray(mask, dtype=bool)
    n = len(arr)
    if n == 0:
        return np.zeros(0, dtype=bool)
    if window <= 0:
        return arr.copy()
    width = window + 1
    if n < width:
        return np.zeros(n, dtype=bool)
    csum = np.empty(n + 1, dtype=np.int64)
    csum[0] = 0
    np.cumsum(arr, dtype=np.int64, out=csum[1:])
    out = np.zeros(n, dtype=bool)
    out[window:] = (csum[width:] - csum[:-width]) == width
    return out


def _eval_simple(clause, get_col):
    name, operator, rhs = clause
    lhs = get_col(name)
    if isinstance(rhs, str):
        other = get_col(rhs)
        known = np.isfinite(lhs) & np.isfinite(other)
        true = OPERATORS[operator](np.where(known, lhs, 0.0), np.where(known, other, 0.0)) & known
        return true, known
    known = np.isfinite(lhs)
    true = OPERATORS[operator](np.where(known, lhs, 0.0), rhs) & known
    return true, known


def _eval_clause(clause, get_col):
    if _is_simple(clause):
        return _eval_simple(clause, get_col)
    kind = clause[0]
    if kind == "was_true":
        _, inner, window = clause
        inner_match, inner_defined = _eval_simple(inner, get_col)
        defined = _window_all(inner_defined, window)
        if not defined.any():
            return defined.copy(), defined
        return _window_any(inner_match, window) & defined, defined
    if kind in ("crossed_above", "crossed_below"):
        _, lhs_name, rhs = clause
        lhs = get_col(lhs_name)
        n = len(lhs)
        match = np.zeros(n, dtype=bool)
        defined = np.zeros(n, dtype=bool)
        if n <= 1:
            return match, defined
        if isinstance(rhs, str):
            other = get_col(rhs)
            known = np.isfinite(lhs) & np.isfinite(other)
            pair_known = known[:-1] & known[1:]
            l_clean = np.where(known, lhs, 0.0)
            r_clean = np.where(known, other, 0.0)
            if kind == "crossed_above":
                hit = (l_clean[:-1] <= r_clean[:-1]) & (l_clean[1:] > r_clean[1:])
            else:
                hit = (l_clean[:-1] >= r_clean[:-1]) & (l_clean[1:] < r_clean[1:])
        else:
            known = np.isfinite(lhs)
            pair_known = known[:-1] & known[1:]
            l_clean = np.where(known, lhs, 0.0)
            if kind == "crossed_above":
                hit = (l_clean[:-1] <= rhs) & (l_clean[1:] > rhs)
            else:
                hit = (l_clean[:-1] >= rhs) & (l_clean[1:] < rhs)
        defined[1:] = pair_known
        match[1:] = pair_known & hit
        return match, defined
    if kind == "flipped":
        _, lhs_name, target, window = clause
        lhs = get_col(lhs_name)
        n = len(lhs)
        if n == 0:
            return np.zeros(0, dtype=bool), np.zeros(0, dtype=bool)
        known = np.isfinite(lhs)
        pair_known = np.zeros(n, dtype=bool)
        transition = np.zeros(n, dtype=bool)
        if n > 1:
            l_clean = np.where(known, lhs, 0.0)
            pk = known[:-1] & known[1:]
            pair_known[1:] = pk
            transition[1:] = pk & (l_clean[:-1] != target) & (l_clean[1:] == target)
        defined = _window_all(pair_known, window)
        if not defined.any():
            return defined.copy(), defined
        return _window_any(transition, window) & defined, defined
    raise ValueError(f"Unknown clause: {clause!r}")


def evaluate(clauses, column, rows=None, *, eligible=None):
    """Where the condition holds and where it is defined, as two boolean arrays.

    `column(name)` returns an input's values; `rows` selects rows of it (all by default).
    When `eligible` is supplied (boolean mask matching the series length), ineligible rows
    are masked to NaN before evaluation so temporal clauses never read degraded seconds.
    Temporal clauses are evaluated causally over the full series before applying `rows`.
    """
    cache = {}
    elig_mask = None if eligible is None else np.asarray(eligible, dtype=bool)

    def get_col(name):
        if name not in cache:
            arr = np.asarray(column(name), np.float64)
            if elig_mask is not None:
                if len(elig_mask) != len(arr):
                    raise ValueError("eligible mask length must match input series length")
                arr = np.where(elig_mask, arr, np.nan)
            cache[name] = arr
        return cache[name]

    match = defined = None
    for clause in clauses:
        true, known = _eval_clause(clause, get_col)
        if rows is not None:
            true = true[rows]
            known = known[rows]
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
