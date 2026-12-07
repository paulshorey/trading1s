"""One list of every input, signal, rule and model, for the inventory page.

Names, units and descriptions come from the stored panels and the engine's declarations.
Screen results come from stored `screen` summaries of the current panels and code. The
rules come from the registry in `rules.py`, with their switches and states.
"""

import math
from pathlib import Path

from strategy_core import decision_structure
from strategy_core.delivery_features import CLOCKS, FEATURES
from strategy_core.native_windows import FRAMES

from . import panel as research
from . import rules as registry
from .panel_chart import family, label_unit, reviewable
from .panel_chart import products as published

ENGINE = {
    "rsi": ("input", "Same-phase Wilder RSI"),
    "ret_atr": ("input", "Same-phase close change in ATR units"),
    "price_high_class": ("signal", "Last confirmed price high against the previous high"),
    "price_low_class": ("signal", "Last confirmed price low against the previous low"),
    "rsi_high_class": ("signal", "Last confirmed RSI high against the previous high"),
    "rsi_low_class": ("signal", "Last confirmed RSI low against the previous low"),
    "consolidating": ("signal", "Lower high and higher low"),
    "pivot_scale_ratio": ("input", "Reversal threshold at the newer confirmed side over the older"),
    "high_agreement": ("signal", "Price high class times RSI high class"),
    "low_agreement": ("signal", "Price low class times RSI low class"),
    "relative_volume": ("input", "Window volume over the previous session's at the same offset"),
    "volume_confirmed_direction": (
        "signal",
        "Higher highs and lows, or lower, with relative volume above one",
    ),
    "price_trend": ("signal", "Both confirmed price pivots higher (+1) or lower (-1)"),
    "rsi_trend": ("signal", "Both confirmed RSI pivots higher (+1) or lower (-1)"),
    "agree_rsi_fast": ("signal", "This frame's price trend against the fast RSI trend"),
    "agree_rsi_middle": ("signal", "This frame's price trend against the middle RSI trend"),
    "agree_rsi_slow": ("signal", "This frame's price trend against the slow RSI trend"),
    "close_above_high": ("signal", "Close above the last confirmed high"),
    "close_below_low": ("signal", "Close below the last confirmed low"),
    "opposing_breach": ("signal", "Close beyond the level that supports the trend"),
    "trend_invalidated": ("signal", "A breach happened and both sides have not confirmed again"),
    "support_distance_atr": ("input", "Distance from the close to the supporting level, in ATR"),
    "rsi_change_points": ("input", "RSI now less RSI 60 steps earlier"),
    "since_segment_open": ("input", "Seconds since the segment opened"),
    "until_segment_close": ("input", "Seconds until the segment closes"),
    "since_fomc": ("input", "Seconds since the previous FOMC statement"),
    "until_fomc": ("input", "Seconds until the next scheduled FOMC statement"),
}

MODELS = (
    dict(
        name="volatility",
        forecasts="Log of the next hour's volatility over the current scale",
        result="R² 0.70 out of sample, against 0.49 for the time of day",
        use="Not yet used to size a stop, a target or a position",
    ),
    dict(
        name="direction",
        forecasts="The forward move",
        result="Rank correlation 0.04 to 0.05, positive in every test year",
        use="Too small to cover cost",
    ),
    dict(
        name="bracket",
        forecasts="The trend rule's bracket result and its chance of reaching the target",
        result="Beats the prevalence baseline on the Brier score in every test year",
        use="Filters the trend rule",
    ),
)

ENTRIES = ("next_open", "close")


def _screens(panels, out):
    """Stored screens of exactly these panels with the current code, by entry price."""
    from . import studies

    found = {}
    for entry in ENTRIES:
        # A screen run without --entry prices at the close and stores no option.
        for options in (dict(entry=entry), {}) if entry == "close" else (dict(entry=entry),):
            try:
                summary = studies.stored("screen", panels, out or studies.STUDIES, **options)
            except ValueError:
                summary = None
            if summary:
                found[entry] = summary
                break
    return found


def _finite(value):
    """A stored statistic for JSON: an undefined one (too few observations) is None."""
    if isinstance(value, dict):
        return {k: _finite(v) for k, v in value.items()}
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def inventory(root=research.PANELS, out=None, order=("ES", "NQ", "CL", "GC", "ZN", "6E")):
    """Everything there is to show: panel inputs with their screen results, labels, the
    engine's inputs and signals, the rules tried and the models."""
    root = Path(root)
    built = set(published(root))
    products = [p for p in order if p in built] + sorted(built - set(order))
    panels = [research.latest(p, "development", root) for p in products]
    for panel in panels:
        reviewable(panel)
    inputs = {}
    for panel in panels:
        for f in panel.manifest["features"]:
            row = inputs.setdefault(
                f["name"],
                dict(
                    name=f["name"],
                    unit=f["unit"],
                    description=f["description"],
                    family=family(f["name"]),
                    products=[],
                    screen={},
                ),
            )
            row["products"].append(panel.product)
    # The screen was declared on the research products together, and its pass mark
    # depends on how many there are. So it is looked up only when every one has a panel.
    # A panel of any other product is listed and does not change the lookup.
    screened = [p for p in panels if p.product in order]
    screens = _screens(screened, out) if screened and len(screened) == len(order) else {}
    for entry, summary in screens.items():
        for r in summary["rows"]:
            cell = dict(ic=r["ic"], se=r["se"], passed=r["passed"], eras=r["eras"])
            cell["products"] = r["products"]
            inputs[r["feature"]]["screen"].setdefault(entry, {})[r["label"]] = _finite(cell)
    frames = [f.name for f in FRAMES]
    engine = [
        dict(name=name, unit=unit.value, kind=ENGINE[name][0], description=ENGINE[name][1], per=per)
        for per, declared in (
            ("timeframe", FEATURES),
            ("timeframe, GC 2021", decision_structure.FIELDS.items()),
            ("delivery", CLOCKS),
        )
        for name, unit in declared
    ]
    return dict(
        products=products,
        # The products the chart offers: a panel without rows has a schema and no chart.
        charted=[p.product for p in panels if len(p.base("end_ns"))],
        screened=list(order),
        panels={
            p.product: dict(
                panel=p.manifest["panel_id"],
                start=p.manifest["start"],
                end=p.manifest["end"],
                rows=p.manifest["rows"],
            )
            for p in panels
        },
        inputs=list(inputs.values()),
        labels=[f | dict(unit=label_unit(f["name"])) for f in panels[0].manifest["labels"]]
        if panels
        else [],
        screens={
            entry: dict(
                declared=s["declared"],
                sampling=s["sampling"],
                pairs_tested=s["pairs_tested"],
                passed=len(s["passed"]),
            )
            for entry, s in screens.items()
        },
        frames=frames,
        engine=engine,
        rules=list(registry.check(registry.RULES)),
        models=list(MODELS),
    )
