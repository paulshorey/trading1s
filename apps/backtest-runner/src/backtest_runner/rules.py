"""The rule registry: every rule tried, with its switch and its research state.

A rule is one entry here. Its `switch` says whether the `combine` study may use it: `on`
rules enter the search, `off` rules are listed and never run. Its `state` records what
the research found and is never changed by a run:

- `candidate` has no result yet: a side rule waiting for the `combine` study.
- `base` feeds another rule. `passed` met its declared screen on development data.
- `unconfirmed` passed a screen and then failed the check that would have made it a
  candidate for certification. `lost` and `failed` are closed.

A closed rule (`lost`, `failed` or `unconfirmed`) stays `off`: retrying one needs a new
declared subject, which is a new entry. An engine rule runs on the per-second engine,
not on the panel, so the panel's `combine` study cannot switch it on.

A panel side rule declares its inputs and how they give a side at a decision: +1 long,
-1 short, 0 none, and missing when an input is unknown. `sign` takes the sign of one
input less its centre. `agree` is +1 when every input is above its centre, -1 when every
input is below, and 0 otherwise. `mean` takes the sign of the mean of the inputs the
panel holds, so a product with fewer peers still has a side. How to add or change a rule
and how to run comparisons is in docs/project/rules.md.
"""

import numpy as np

ENGINE_NOTE = "One GC contract, ten-tick stop, twenty-tick target, five-minute exit, assumed fills"
PANEL_NOTE = (
    "Six products, decisions every 15 minutes entered at the next open, test years 2015 to "
    "2022, no fills. A mean is over the decisions taken, which overlap"
)
CLOSED = ("lost", "failed", "unconfirmed")
STATES = ("candidate", "base", "passed", *CLOSED)


def side(
    id,
    name,
    family,
    inputs,
    form="sign",
    centre=0.0,
    switch="on",
    definition="",
    state="candidate",
    results=(),
):
    """A panel side rule. A new one is a `candidate` with no results; record a run's
    outcome by giving its `state` and `results`, and a closed rule `switch="off"`."""
    return dict(
        id=id,
        name=name,
        layer="panel",
        kind="side",
        family=family,
        inputs=list(inputs),
        form=form,
        centre=centre,
        switch=switch,
        state=state,
        sample="Six products",
        note=PANEL_NOTE,
        definition=definition,
        guide="docs/project/rules.md",
        results=[list(r) for r in results],
    )


# The side rules of the `combine` study's declared search. Each is exited by the bracket
# of the `bracket` study (stop 1, target 2 in volatility units, held up to the horizon).
SIDES = (
    side(
        "mom_15",
        "15-minute momentum",
        "momentum",
        ["mom_15"],
        definition="Side of the 15-minute close change.",
    ),
    side(
        "mom_60",
        "1-hour momentum",
        "momentum",
        ["mom_60"],
        definition="Side of the 60-minute close change.",
    ),
    side(
        "mom_240",
        "4-hour momentum",
        "momentum",
        ["mom_240"],
        definition="Side of the 240-minute close change.",
    ),
    side(
        "mom_1380",
        "23-hour momentum",
        "momentum",
        ["mom_1380"],
        definition="Side of the 1,380-minute close change, about one session.",
    ),
    side(
        "rsi_15",
        "15-minute RSI against 50",
        "rsi",
        ["rsi_15"],
        centre=50.0,
        definition="Long when the 15-minute RSI is above 50, short below.",
    ),
    side(
        "rsi_60",
        "1-hour RSI against 50",
        "rsi",
        ["rsi_60"],
        centre=50.0,
        definition="Long when the 60-minute RSI is above 50, short below.",
    ),
    side(
        "pivot_15",
        "15-minute price pivot trend",
        "pivot",
        ["pivot_trend_15"],
        definition="Side of the 15-minute frame's confirmed price pivot trend.",
    ),
    side(
        "pivot_60",
        "1-hour price pivot trend",
        "pivot",
        ["pivot_trend_60"],
        definition="Side of the one-hour frame's confirmed price pivot trend.",
    ),
    side(
        "pivot_240",
        "4-hour price pivot trend",
        "pivot",
        ["pivot_trend_240"],
        definition="Side of the four-hour frame's confirmed price pivot trend.",
    ),
    side(
        "rsi_pivot_15",
        "15-minute RSI pivot trend",
        "rsi_pivot",
        ["rsi_pivot_trend_15"],
        definition="Side of the 15-minute frame's confirmed RSI pivot trend.",
    ),
    side(
        "rsi_pivot_60",
        "1-hour RSI pivot trend",
        "rsi_pivot",
        ["rsi_pivot_trend_60"],
        definition="Side of the one-hour frame's confirmed RSI pivot trend.",
    ),
    side(
        "rsi_pivot_240",
        "4-hour RSI pivot trend",
        "rsi_pivot",
        ["rsi_pivot_trend_240"],
        definition="Side of the four-hour frame's confirmed RSI pivot trend.",
    ),
    side(
        "range_240",
        "4-hour range half",
        "range",
        ["range_pos_240"],
        centre=0.5,
        definition="Long when the close is in the upper half of the 240-minute range, "
        "short in the lower half.",
    ),
    side(
        "steps_60",
        "1-hour structure steps",
        "structure",
        ["high_step_60", "low_step_60"],
        form="agree",
        definition="Long when the 60-minute window's high and low both stepped up, short "
        "when both stepped down, none otherwise.",
    ),
    side(
        "steps_240",
        "4-hour structure steps",
        "structure",
        ["high_step_240", "low_step_240"],
        form="agree",
        definition="The same for the 240-minute window.",
    ),
    side(
        "peer_mom_60",
        "Peers' 1-hour momentum",
        "peer",
        ["peer_*_mom_60"],
        form="mean",
        definition="Side of the mean 60-minute close change of the product's peers, as "
        "its panel lists them. A product without peers has no side.",
    ),
)

# Rules already tried, kept with their results. None of them enters the search.
TRIED = (
    dict(
        id="simulator",
        name="Price, RSI and volume",
        layer="engine",
        kind="side",
        sample="GC 2021",
        note=ENGINE_NOTE,
        definition="1h and 1m close changes share a sign and the 10m price pivots show a "
        "higher high and low (or lower for a short). Switches add the 10m RSI pivots and "
        "1m relative volume above one.",
        guide="docs/project/archive/gc-bar-simulator.md",
        switch="off",
        state="lost",
        results=[
            ["price", 22603, "−$27.72 a trade"],
            ["price_rsi", 10892, "−$27.69 a trade"],
            ["price_volume", 15707, "−$27.51 a trade"],
            ["price_rsi_volume", 7593, "−$27.48 a trade"],
        ],
    ),
    dict(
        id="calendar_veto",
        name="Calendar veto",
        layer="engine",
        kind="filter",
        sample="GC 2021",
        note=ENGINE_NOTE,
        definition="price_rsi_volume with no entry in the last 300 seconds of a segment or "
        "within 300 seconds of an FOMC statement, CPI or employment report.",
        guide="docs/project/archive/calendar-engine.md",
        switch="off",
        state="lost",
        results=[["price_rsi_volume_calendar", 7555, "−$27.43 a trade"]],
    ),
    dict(
        id="structure",
        name="Structure vetoes and RSI agreement",
        layer="engine",
        kind="filter",
        sample="GC 2021",
        note=ENGINE_NOTE,
        definition="The 10m price trend with 1m and 1h close changes of its sign. Switches "
        "veto a breached or invalidated trend, or ask one or all RSI trends, or all price "
        "trends, to agree.",
        guide="docs/project/archive/structure-training.md",
        switch="off",
        state="lost",
        results=[
            ["price", 13168, "−$26.83 a trade"],
            ["no_breach", 12962, "−$26.97 a trade"],
            ["valid_structure", 12409, "−$27.31 a trade"],
            ["rsi_fast", 4363, "−$25.65 a trade"],
            ["rsi_middle", 6217, "−$26.77 a trade"],
            ["rsi_slow", 3913, "−$27.35 a trade"],
            ["rsi_all", 578, "−$27.25 a trade"],
            ["rsi_all_no_breach", 572, "−$27.03 a trade"],
            ["rsi_all_valid", 560, "−$27.21 a trade"],
            ["price_all", 1976, "−$25.48 a trade"],
            ["price_rsi_all", 231, "−$31.58 a trade"],
        ],
    ),
    dict(
        id="continuous",
        name="Pivot distance and RSI change",
        layer="engine",
        kind="filter",
        sample="GC 2020 and 2022",
        note=ENGINE_NOTE,
        definition="The structure control's signal. Switches ask for at least one ATR from "
        "the supporting level, and for an RSI change in the trade's direction.",
        guide="docs/project/archive/continuous-comparison.md",
        switch="off",
        state="lost",
        results=[
            ["control", 32544, "−$26.60 a trade in 2020, −$27.05 in 2022"],
            ["distance", 27412, "−$26.97 a trade in 2020, −$27.84 in 2022"],
            ["rsi_change", 23908, "−$26.77 a trade in 2020, −$27.98 in 2022"],
            ["both", 21655, "−$27.10 a trade in 2020, −$28.77 in 2022"],
        ],
    ),
    dict(
        id="strong_direction",
        name="Strong direction forecast",
        layer="panel",
        kind="side",
        sample="Six products",
        note=PANEL_NOTE,
        definition="Take the sign of a model's forecast of the forward move when its size "
        "is at least the 90th percentile of the training forecasts' sizes.",
        guide="docs/project/research-loop.md",
        switch="off",
        state="failed",
        results=[
            ["60 minutes", None, "−0.040 (0.008) per decision"],
            ["240 minutes", None, "+0.002 (0.016) per decision"],
        ],
    ),
    dict(
        id="trend",
        name="Trend rule",
        layer="panel",
        kind="side",
        sample="Six products",
        note=PANEL_NOTE,
        definition="Side of the 60-minute change when the 240-minute change agrees. Stop "
        "1 and target 2 in volatility units, held up to 60 or 240 minutes. In the search "
        "it is the combination all:mom_60+mom_240.",
        guide="docs/project/research-loop.md",
        switch="off",
        state="base",
        results=[
            ["60 minutes", None, "−0.149 per decision"],
            ["240 minutes", None, "−0.075 per decision"],
        ],
    ),
    dict(
        id="trend_filtered",
        name="Model-filtered trend rule",
        layer="panel",
        kind="policy",
        sample="Six products",
        note=PANEL_NOTE,
        definition="The trend rule, taken only when a model's forecast of that trade "
        "exceeds its cost. NQ supplies nearly all of the result.",
        guide="docs/project/research-loop.md",
        switch="off",
        state="passed",
        results=[
            ["60 minutes", 31926, "+0.022 (0.009) per decision"],
            ["240 minutes", 81521, "+0.030 (0.009) per decision"],
        ],
    ),
    dict(
        id="trend_filtered_nq",
        name="Model-filtered trend rule, NQ",
        layer="panel",
        kind="policy",
        sample="NQ, fifteen decision offsets",
        note=PANEL_NOTE,
        definition="The same rule read for NQ at 60 minutes with stops filled at the gap. "
        "It failed its declared robustness check: it holds when the model is trained on "
        "six products and not on NQ alone. Retrying it needs a new declared subject.",
        guide="docs/project/research-loop.md",
        switch="off",
        state="unconfirmed",
        results=[
            ["trained on six products", 280785, "+0.034 (0.008) per decision"],
            ["trained on NQ alone", 461534, "+0.009 (0.006) per decision"],
        ],
    ),
)

RULES = TRIED + SIDES


def check(rules=RULES):
    """Refuse a registry that breaks its own rules: unique ids, a known switch and state,
    closed rules off, engine rules off, and every switched-on rule a panel side rule
    with inputs."""
    seen = set()
    for rule in rules:
        if rule["id"] in seen:
            raise ValueError(f"Rule {rule['id']} is listed twice")
        seen.add(rule["id"])
        if rule["switch"] not in ("on", "off"):
            raise ValueError(f"Rule {rule['id']} has switch {rule['switch']!r}")
        if rule["state"] not in STATES:
            raise ValueError(f"Rule {rule['id']} has state {rule['state']!r}")
        if rule["switch"] == "on" and (
            rule["state"] in CLOSED
            or rule["layer"] != "panel"
            or rule["kind"] != "side"
            or not rule.get("inputs")
        ):
            raise ValueError(f"Rule {rule['id']} cannot be on: only open panel side rules run")
    return rules


def by_id(rules=RULES):
    return {rule["id"]: rule for rule in check(rules)}


def switched_on(rules=RULES):
    """The side rules the `combine` study searches, in registry order."""
    return [rule for rule in check(rules) if rule["switch"] == "on"]


def columns(rule, held):
    """The panel inputs a rule reads, from the names a panel holds. A pattern such as
    `peer_*_mom_60` names every input it matches."""
    names = []
    for name in rule["inputs"]:
        if "*" in name:
            head, tail = name.split("*")
            names += [n for n in held if n.startswith(head) and n.endswith(tail)]
        elif name in held:
            names.append(name)
    return names


def sides(rule, panel, rows):
    """A side rule's side at the given rows of a panel: +1, -1, 0 or NaN where an input
    is unknown. A panel lacking a named input, or every input of a pattern, gives NaN."""
    held = [f["name"] for f in panel.manifest["features"]]
    names = columns(rule, held)
    patterns = any("*" in n for n in rule["inputs"])
    if not names or (not patterns and len(names) < len(rule["inputs"])):
        return np.full(len(rows), np.nan)
    values = [np.asarray(panel.feature(name), np.float64)[rows] - rule["centre"] for name in names]
    if rule["form"] == "sign":
        return np.sign(values[0])
    if rule["form"] == "agree":
        stacked = np.vstack(values)
        known = ~np.isnan(stacked).any(axis=0)
        up, down = (stacked > 0).all(axis=0), (stacked < 0).all(axis=0)
        return np.where(known, np.where(up, 1.0, np.where(down, -1.0, 0.0)), np.nan)
    if rule["form"] == "mean":
        stacked = np.vstack(values)
        known = (~np.isnan(stacked)).sum(axis=0)
        total = np.nansum(stacked, axis=0)
        return np.where(known > 0, np.sign(total / np.maximum(known, 1)), np.nan)
    raise ValueError(f"Rule {rule['id']} has an unknown form {rule['form']!r}")
