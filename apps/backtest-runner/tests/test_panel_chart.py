"""Chart viewports of the research panel and the inventory built from it."""

import json
import os

import numpy as np
import pytest
from backtest_runner import api_server, bar_cli, inventory, panel_chart, studies
from backtest_runner import panel as research
from backtest_runner.panel_chart import PanelCharts
from strategy_core.market import SECOND

OPEN = 1_578_265_200  # 2020-01-05 23:00 UTC, on every bucket grid up to an hour
PAIR = ("ES", "NQ")  # the research set of the inventory tests
INPUTS = dict(
    mom_5="atr",
    mom_60="atr",
    rsi_15="index_0_100",
    high_step_60="atr",
    low_step_60="atr",
    pivot_trend_60="ratio",
    pivot_breach_60="flag",
)


def fake_panel(root, product="NQ", extra=(), period="development", end="2022-12-31"):
    """Two clearing dates of minute rows. The first has one 120-minute segment. The second
    has two of 60 minutes, fifteen minutes apart."""
    segments = [(20200106, OPEN, 120), (20200107, OPEN + 86400, 60), (20200107, OPEN + 90900, 60)]
    ends, dates, ids = [], [], []
    for i, (day, start, minutes) in enumerate(segments):
        ends += [start + 60 * (k + 1) for k in range(minutes)]
        dates += [day] * minutes
        ids += [i] * minutes
    n = len(ends)
    close = 100.0 + np.arange(n) * 0.25
    state = np.ones(n, dtype=np.int8)
    state[5:10] = 0  # one whole five-minute bucket without a print
    state[12] = -1  # one unknown minute
    printed = state == 1
    base = dict(
        end_ns=np.array(ends, dtype=np.int64) * SECOND,
        date=np.array(dates, dtype=np.int32),
        segment=np.array(ids, dtype=np.int32),
        state=state,
        open=np.where(state < 0, np.nan, close - 0.25),
        high=np.where(state < 0, np.nan, close + 1.0),
        low=np.where(state < 0, np.nan, close - 1.0),
        close=np.where(state < 0, np.nan, close),
        volume=np.where(printed, 10.0, np.where(state < 0, np.nan, 0.0)),
        tick=np.full(n, 0.25),
    )
    wave = np.sin(np.arange(n) / 7.0)
    features = dict(
        mom_5=wave,
        mom_60=-wave,
        rsi_15=50 + 30 * wave,
        high_step_60=wave,
        low_step_60=np.where(np.arange(n) % 2 == 0, wave, -wave),
        pivot_trend_60=np.sign(wave),
        pivot_breach_60=(wave > 0.9).astype(float),
        **{name: np.arange(n, dtype=float) for name in extra},
    )
    features = {k: np.where(state < 0, np.nan, v).astype(np.float32) for k, v in features.items()}
    labels = dict(fwd_60=(wave * 2).astype(np.float32), long_hit_60=np.sign(wave))
    folder = root / f"{product}-{period}-test{product}"
    for part, columns in (("base", base), ("features", features), ("labels", labels)):
        (folder / part).mkdir(parents=True)
        for name, values in columns.items():
            np.save(folder / part / f"{name}.npy", values)
    manifest = dict(
        panel_id=f"test{product}",
        product=product,
        period=period,
        start="2010-06-07",
        end=end,
        calendar_edition="test",
        rows=n,
        features=[
            dict(name=k, unit=INPUTS.get(k, "seconds"), description=f"About {k}") for k in features
        ],
        labels=[dict(name=name, description=f"About {name}") for name in labels],
        rolls=[dict(date="2020-01-07", front="2020-03", gap=1.5)],
        pivots=[dict(name="price_60", frame_minutes=60, description="Pivots")],
    )
    # A high at the 10th minute confirmed at the 20th, and a low at the 30th confirmed at
    # the 40th, then the same on the second date.
    pivots = np.zeros(4, research.PIVOT)
    for k, (side, made, confirmed) in enumerate(
        ((1, 9, 19), (-1, 29, 39), (1, 129, 139), (-1, 149, 159))
    ):
        pivots[k] = (
            side,
            ends[made] * SECOND,
            ends[confirmed] * SECOND,
            close[made],
            2 if k < 2 else -1,
        )
    (folder / "pivots").mkdir()
    np.save(folder / "pivots" / "price_60.npy", pivots)
    (folder / "manifest.json").write_text(json.dumps(manifest))
    return base, features, labels


def test_the_timeline_lays_out_segments_and_what_can_be_drawn(tmp_path):
    fake_panel(tmp_path)
    charts = PanelCharts(tmp_path)
    assert charts.catalog()["NQ"]["panel"] == "testNQ"
    found = charts.timeline("NQ")
    assert found["sessions"] == [
        dict(day="2020-01-06", segments=[[OPEN, OPEN + 7200]]),
        dict(
            day="2020-01-07",
            segments=[[OPEN + 86400, OPEN + 90000], [OPEN + 90900, OPEN + 94500]],
        ),
    ]
    assert found["features"][0] == ["mom_5", "atr", "About mom_5", "Momentum", "line"]
    forms = {f[0]: (f[3], f[4]) for f in found["features"]}
    assert forms["pivot_trend_60"] == ("Pivot structure", "sign")
    assert forms["pivot_breach_60"] == ("Pivot structure", "flag")
    assert forms["rsi_15"] == ("Oscillator", "index") and found["pivot_frames"] == [60]
    assert [
        panel_chart.display(n, u) for n, u in (("range_pos_60", "ratio"), ("x", "seconds"))
    ] == [
        "share",
        "clock",
    ]
    assert found["rolls"] == [["2020-01-07", "2020-03"]] and found["tick"] == 0.25
    # An outcome carries its own unit: a bracket result is a code, not a size.
    assert found["labels"] == [
        ["fwd_60", "About fwd_60", "atr"],
        ["long_hit_60", "About long_hit_60", "bracket_result"],
    ]
    assert [panel_chart.label_unit(n) for n in ("same_date_60", "lvol_60", "next_open")] == [
        "flag",
        "log_ratio",
        "atr",
    ]
    # Only rungs whose inputs this panel holds are offered.
    ladders = {ladder["id"]: ladder["rungs"] for ladder in found["ladders"]}
    assert ladders == dict(
        momentum=["5m", "1h"], rsi=["15m"], range=[], pivot=["1h"], rsi_pivot=[], structure=["1h"]
    )
    with pytest.raises(ValueError, match="No development panel"):
        charts.timeline("ES")
    with pytest.raises(ValueError, match="Choose a product"):
        charts.timeline("../NQ")


def test_a_window_buckets_printed_minutes_and_samples_inputs_at_the_last_one(tmp_path):
    _, features, labels = fake_panel(tmp_path)
    charts = PanelCharts(tmp_path)
    minute = charts.window("NQ", OPEN, OPEN + 1200, 60, ["mom_5"])
    assert minute["t"] == [OPEN + 60 * (k + 1) for k in range(20)]
    assert minute["c"][:5] == [100.0, 100.25, 100.5, 100.75, 101.0]
    # A quiet minute has no candle and an unknown minute is marked.
    assert minute["c"][5] is None and minute["quality"][5] == 1
    assert minute["c"][12] is None and minute["quality"][12] == 2
    # Quiet is a measured zero. Unknown is not a measurement.
    assert minute["v"][5] == 0.0 and minute["v"][12] is None
    assert minute["columns"]["mom_5"][12] is None and minute["labels"] == {}

    five = charts.window("NQ", OPEN + 30, OPEN + 1170, 300, ["mom_5", "rsi_15"], ["fwd_60"])
    assert (five["start"], five["end"]) == (OPEN, OPEN + 1200)  # widened to the grid
    assert five["t"] == [OPEN + 300, OPEN + 600, OPEN + 900, OPEN + 1200]
    assert five["o"][0] == 99.75 and five["c"][0] == 101.0
    assert five["h"][0] == 102.0 and five["l"][0] == 99.0 and five["v"][0] == 50.0
    # No print in the second bucket. The third holds the unknown minute and still has a candle.
    assert five["quality"] == [0, 1, 2, 0]
    assert five["c"][1] is None and five["v"][1] == 0.0
    assert five["o"][2] == 102.25 and five["c"][2] == 103.5 and five["v"][2] == 40.0
    for name in ("mom_5", "rsi_15"):
        wanted = [round(float(features[name][k]), 5) for k in (4, 9, 14, 19)]
        assert five["columns"][name] == pytest.approx(wanted, abs=1e-5)
    assert five["labels"]["fwd_60"] == pytest.approx(
        [float(labels["fwd_60"][k]) for k in (4, 9, 14, 19)], abs=1e-5
    )
    signs = five["ladders"]
    assert signs["momentum"]["5m"] == np.sign(features["mom_5"][[4, 9, 14, 19]]).tolist()
    assert signs["rsi"]["15m"] == signs["momentum"]["5m"]
    # Both steps rose at an even row and split at an odd one.
    assert signs["structure"]["1h"] == [1.0, 0.0, 1.0, 0.0] and signs["range"] == {}


def test_buckets_stop_at_segments_and_a_day_bucket_is_a_whole_date(tmp_path):
    fake_panel(tmp_path)
    charts = PanelCharts(tmp_path)
    # An hour bucket would span the fifteen-minute closure on the second date.
    hours = charts.window("NQ", OPEN + 86400, OPEN + 94500, 3600)
    assert hours["t"] == [OPEN + 90000, OPEN + 93600, OPEN + 94500]
    # A day bucket is deliberately one whole clearing date: it joins the date's segments.
    # A range that touches two dates returns both, and the bounds say what came back.
    days = charts.window("NQ", OPEN + 3600, OPEN + 86400 + 600, 86400)
    assert days["t"] == [OPEN + 7200, OPEN + 94500]
    assert (days["start"], days["end"]) == (OPEN, OPEN + 94500)
    assert days["o"] == [99.75, 129.75] and days["c"] == [129.75, 159.75]
    assert days["v"] == [1140.0, 1200.0] and days["quality"] == [2, 0]
    # A range inside one date returns that date alone, whatever UTC day it falls in.
    # Part of one scheduled minute is enough to touch its date.
    for start, end in ((OPEN + 60, OPEN + 120), (OPEN + 3600, OPEN + 7200), (OPEN, OPEN + 30)):
        one = charts.window("NQ", start, end, 86400)
        assert one["t"] == [OPEN + 7200] and (one["start"], one["end"]) == (OPEN, OPEN + 7200)
    both = charts.window("NQ", OPEN + 7170, OPEN + 86400 + 30, 86400)
    assert both["t"] == [OPEN + 7200, OPEN + 94500]
    later = charts.window("NQ", OPEN + 90000, OPEN + 90900, 86400)  # only the closure
    assert later["t"] == []
    later = charts.window("NQ", OPEN + 90000, OPEN + 90960, 86400)
    assert later["t"] == [OPEN + 94500] and later["start"] == OPEN + 86400
    assert charts.window("NQ", OPEN - 7200, OPEN - 3600, 60)["t"] == []


def test_a_window_refuses_what_it_cannot_draw(tmp_path, monkeypatch):
    fake_panel(tmp_path)
    charts = PanelCharts(tmp_path)
    with pytest.raises(ValueError, match="Choose a resolution"):
        charts.window("NQ", OPEN, OPEN + 600, 120)
    for start, end in ((OPEN, OPEN), (OPEN + 600, OPEN), (-(10**30), OPEN), (OPEN, 10**30)):
        with pytest.raises(ValueError, match="Range end must follow"):
            charts.window("NQ", start, end, 60)
        with pytest.raises(ValueError, match="Range end must follow"):
            charts.events("NQ", start, end, 10)
    with pytest.raises(ValueError, match="at least one event"):
        charts.events("NQ", OPEN, OPEN + 600, -5)
    with pytest.raises(ValueError, match="no column fwd_60"):
        charts.window("NQ", OPEN, OPEN + 600, 60, ["fwd_60"])  # a label is not an input
    with pytest.raises(ValueError, match="no column mom_5"):
        charts.window("NQ", OPEN, OPEN + 600, 60, [], ["mom_5"])
    monkeypatch.setattr(panel_chart, "COLUMN_LIMIT", 1)
    with pytest.raises(ValueError, match="at most 1 columns"):
        charts.window("NQ", OPEN, OPEN + 600, 60, ["mom_5"], ["fwd_60"])
    monkeypatch.setattr(panel_chart, "BUCKET_LIMIT", 10)
    with pytest.raises(ValueError, match="Zoom in"):
        charts.window("NQ", OPEN, OPEN + 7200, 60)
    assert len(charts.window("NQ", OPEN, OPEN + 7200, 900)["t"]) == 8


def test_only_a_development_panel_is_served(tmp_path):
    fake_panel(tmp_path, period="confirmation")
    charts = PanelCharts(tmp_path)
    assert charts.catalog() == {}
    with pytest.raises(ValueError, match="No development panel"):
        charts.timeline("NQ")
    # A panel loaded directly is refused as well.
    with pytest.raises(ValueError, match="Only a development panel"):
        panel_chart.Loaded(research.latest("NQ", "confirmation", tmp_path), "r")
    # So is one whose folder says development and whose dates run past it.
    fake_panel(tmp_path / "named", end="2023-01-03")
    with pytest.raises(ValueError, match="Only a development panel"):
        PanelCharts(tmp_path / "named").timeline("NQ")
    with pytest.raises(ValueError, match="Only a development panel"):
        inventory.inventory(tmp_path / "named", tmp_path / "studies")
    # And one with any stored row outside it: the last, the first, or one out of order.
    base, _, _ = fake_panel(tmp_path / "rows")
    folder = tmp_path / "rows" / "NQ-development-testNQ"
    dates = base["date"]
    middle = np.arange(len(dates)) == 100
    for stored in (
        np.where(dates > 20200106, 20230103, dates),
        np.where(dates == 20200106, 20100604, dates),
        np.where(middle, 20230103, dates),
    ):
        np.save(folder / "base" / "date.npy", stored)
        with pytest.raises(ValueError, match="Only a development panel"):
            PanelCharts(tmp_path / "rows").timeline("NQ")
        with pytest.raises(ValueError, match="Only a development panel"):
            PanelCharts(tmp_path / "rows").catalog()
    np.save(folder / "base" / "date.npy", dates)
    assert PanelCharts(tmp_path / "rows").timeline("NQ")["panel"] == "testNQ"
    # A minute that ends after the period, under a clearing date inside it, is refused too.
    ends = base["end_ns"]
    # Midnight is already the next period's first decision time.
    for last in (panel_chart.CUTOFF_NS, panel_chart.CUTOFF_NS + SECOND):
        np.save(folder / "base" / "end_ns.npy", np.where(middle, last, ends))
        for read in (lambda c: c.timeline("NQ"), lambda c: c.window("NQ", OPEN, OPEN + 600, 60)):
            with pytest.raises(ValueError, match="Only a development panel"):
                read(PanelCharts(tmp_path / "rows"))
    np.save(folder / "base" / "end_ns.npy", np.where(middle, panel_chart.CUTOFF_NS - SECOND, ends))
    assert PanelCharts(tmp_path / "rows").timeline("NQ")["panel"] == "testNQ"
    np.save(folder / "base" / "end_ns.npy", ends)
    # So is a roll dated after it.
    path = folder / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["rolls"].append(dict(date="2023-01-03", front="2023-03", gap=1.0))
    path.write_text(json.dumps(manifest))
    for read in (lambda c: c.timeline("NQ"), lambda c: c.window("NQ", OPEN, OPEN + 600, 60)):
        with pytest.raises(ValueError, match="Only a development panel"):
            read(PanelCharts(tmp_path / "rows"))


def test_staged_and_empty_panels_are_not_offered(tmp_path):
    for product in ("ES", "NQ"):
        fake_panel(tmp_path, product)
    # A build that stopped before publishing leaves its staging folder with a manifest.
    staged = tmp_path / ".partial-ES-development-testES"
    (tmp_path / "ES-development-testES").rename(staged)
    fake_panel(tmp_path, "ES")
    assert panel_chart.products(tmp_path) == ["ES", "NQ"]
    assert list(PanelCharts(tmp_path).catalog()) == ["ES", "NQ"]
    assert inventory.inventory(tmp_path, tmp_path / "studies", PAIR)["products"] == ["ES", "NQ"]
    # A published panel with no rows is left out of the catalog and refused when opened.
    folder = tmp_path / "NQ-development-testNQ"
    for part in ("base", "features", "labels"):
        for column in (folder / part).glob("*.npy"):
            np.save(column, np.load(column)[:0])
    charts = PanelCharts(tmp_path)
    assert list(charts.catalog()) == ["ES"]
    with pytest.raises(ValueError, match="no rows to draw"):
        charts.timeline("NQ")
    # The inventory keeps its schema and offers no chart of it.
    found = inventory.inventory(tmp_path, tmp_path / "studies", PAIR)
    assert found["products"] == ["ES", "NQ"] and found["charted"] == ["ES"]
    # A republished NQ panel with rows is offered again.
    os.utime(folder / "manifest.json", ns=(1, 1))
    fake_panel(tmp_path / "next", "NQ")
    (tmp_path / "next" / "NQ-development-testNQ").rename(tmp_path / "NQ-development-newer")
    assert list(charts.catalog()) == ["ES", "NQ"]
    assert inventory.inventory(tmp_path, tmp_path / "studies", PAIR)["charted"] == ["ES", "NQ"]
    assert charts.timeline("NQ")["panel"] == "testNQ"


def test_a_window_names_the_panel_revision_it_was_read_from(tmp_path):
    fake_panel(tmp_path)
    charts = PanelCharts(tmp_path)
    first = charts.timeline("NQ")
    assert charts.window("NQ", OPEN, OPEN + 600, 60)["revision"] == first["revision"]
    # The builder adds related-product inputs by rewriting the manifest in place.
    path = tmp_path / "NQ-development-testNQ" / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["features"].append(dict(name="peer_es_mom_60", unit="atr", description="Peer"))
    np.save(path.parent / "features" / "peer_es_mom_60.npy", np.zeros(manifest["rows"]))
    path.write_text(json.dumps(manifest))
    stamp = path.stat().st_mtime_ns + 1_000_000
    os.utime(path, ns=(stamp, stamp))
    window = charts.window("NQ", OPEN, OPEN + 600, 60, ["peer_es_mom_60"])
    assert window["revision"] != first["revision"]
    second = charts.timeline("NQ")
    assert second["revision"] == window["revision"]
    assert second["features"][-1][0] == "peer_es_mom_60"
    # A newer build of the same product replaces it for every later request.
    (tmp_path / "NQ-development-testNQ").rename(tmp_path / "NQ-development-older")
    fake_panel(tmp_path)
    newest = tmp_path / "NQ-development-testNQ" / "manifest.json"
    os.utime(newest, ns=(stamp + 10**9, stamp + 10**9))
    third = charts.timeline("NQ")
    assert third["revision"] not in (first["revision"], second["revision"])
    assert third["features"][-1][0] != "peer_es_mom_60"
    assert charts.window("NQ", OPEN, OPEN + 600, 60)["revision"] == third["revision"]
    # A page still on the old revision asks for a column the new panel lacks. It is told
    # the new revision, with no buckets, where an unpinned request is refused.
    asked = (OPEN, OPEN + 600, 60, ["peer_es_mom_60"], [])
    stale = charts.window("NQ", *asked, second["revision"])
    assert stale["revision"] == third["revision"] and stale["t"] == []
    with pytest.raises(ValueError, match="no column peer_es_mom_60"):
        charts.window("NQ", *asked)
    with pytest.raises(ValueError, match="no column peer_es_mom_60"):
        charts.window("NQ", *asked, third["revision"])
    assert len(charts.window("NQ", OPEN, OPEN + 600, 60, ["mom_5"], [], third["revision"])["t"])


def test_the_panel_route_reads_names_and_ranges(tmp_path, monkeypatch):
    fake_panel(tmp_path)
    monkeypatch.setattr(api_server, "panel_charts", lambda: PanelCharts(tmp_path))
    assert list(bar_cli.panel_route("catalog", {})) == ["NQ"]
    params = dict(product=["NQ"], start=[str(OPEN)], end=[str(OPEN + 600)], step=["300"])
    found = bar_cli.panel_route("window", params | dict(columns=["mom_5,rsi_15"], labels=[""]))
    assert list(found["columns"]) == ["mom_5", "rsi_15"] and found["labels"] == {}
    pinned = params | dict(columns=["mom_5"])
    assert bar_cli.panel_route("window", pinned | dict(revision=[found["revision"]]))["t"]
    assert bar_cli.panel_route("window", pinned | dict(revision=["other"]))["t"] == []
    assert bar_cli.panel_route("timeline", dict(product=["NQ"]))["panel"] == "testNQ"
    with pytest.raises(FileNotFoundError):
        bar_cli.panel_route("unknown", params)
    with pytest.raises(ValueError, match="at least one event"):
        bar_cli.panel_route("events", params | dict(limit=["0"]))


def test_the_inventory_joins_panels_with_their_stored_screen(tmp_path):
    panels, out = tmp_path / "panel", tmp_path / "studies"
    fake_panel(panels, "NQ", extra=("us_cpi_since_s",))
    fake_panel(panels, "ES")
    found = inventory.inventory(panels, out, PAIR)
    assert found["products"] == ["ES", "NQ"] and found["screens"] == {}
    rows = {row["name"]: row for row in found["inputs"]}
    assert rows["mom_5"]["products"] == ["ES", "NQ"] and rows["mom_5"]["family"] == "Momentum"
    assert rows["us_cpi_since_s"]["products"] == ["NQ"]
    assert rows["us_cpi_since_s"]["family"] == "Named events" and rows["mom_5"]["screen"] == {}
    assert found["labels"][0] == dict(name="fwd_60", description="About fwd_60", unit="atr")
    assert found["screened"] == ["ES", "NQ"]

    # A screen stored by the current code on exactly these panels is shown.
    loaded = [research.latest(p, "development", panels) for p in ("ES", "NQ")]
    row = dict(feature="mom_5", label="fwd_60", ic=-0.02, se=0.001, passed=True)
    summary = dict(
        declared="a declared screen",
        sampling="every 5 scheduled minutes",
        pairs_tested=1,
        passed=[row],
        rows=[row | dict(eras={"2010-2014": -0.02}, products=dict(ES=-0.01, NQ=-0.03))],
    )
    studies._keep(studies._identity("screen", loaded, dict(entry="next_open")), summary, out)
    found = inventory.inventory(panels, out, PAIR)
    assert found["screens"] == dict(
        next_open=dict(
            declared="a declared screen",
            sampling="every 5 scheduled minutes",
            pairs_tested=1,
            passed=1,
        )
    )
    cell = {row["name"]: row for row in found["inputs"]}["mom_5"]["screen"]["next_open"]["fwd_60"]
    assert cell == dict(
        ic=-0.02,
        se=0.001,
        passed=True,
        eras={"2010-2014": -0.02},
        products=dict(ES=-0.01, NQ=-0.03),
    )
    # A screen run without --entry priced at the close and stored no option. A statistic
    # that too few observations left undefined reaches the page as null.
    empty = dict(eras={"2010-2014": float("nan")}, products=dict(ES=0.01, NQ=float("nan")))
    row = dict(feature="rsi_15", label="fwd_60", ic=float("nan"), se=float("nan"), passed=False)
    studies._keep(
        studies._identity("screen", loaded, {}), summary | dict(passed=[], rows=[row | empty]), out
    )
    found = inventory.inventory(panels, out, PAIR)
    assert list(found["screens"]) == ["next_open", "close"]
    cell = {row["name"]: row for row in found["inputs"]}["rsi_15"]["screen"]["close"]["fwd_60"]
    assert cell == dict(
        ic=None, se=None, passed=False, eras={"2010-2014": None}, products=dict(ES=0.01, NQ=None)
    )
    json.dumps(found, allow_nan=False)
    # An explicit close entry is found first.
    studies._keep(
        studies._identity("screen", loaded, dict(entry="close")),
        summary | dict(pairs_tested=7),
        out,
    )
    assert inventory.inventory(panels, out, PAIR)["screens"]["close"]["pairs_tested"] == 7
    # A panel of a product outside the research set is listed and leaves the screen in place.
    fake_panel(panels, "YM")
    found = inventory.inventory(panels, out, PAIR)
    assert found["products"] == ["ES", "NQ", "YM"] and found["screened"] == ["ES", "NQ"]
    assert list(found["screens"]) == ["next_open", "close"]
    # A screen is not shown for fewer products than it was declared on: its pass mark
    # depends on how many there are.
    fake_panel(panels / "later", "NQ")
    assert inventory.inventory(panels / "later", out, PAIR)["screens"] == {}
    assert inventory.inventory(panels, out)["screens"] == {}
    assert inventory.inventory(panels, out)["screened"] == ["ES", "NQ", "CL", "GC", "ZN", "6E"]


def test_the_inventory_names_every_engine_column_and_rule():
    found = inventory.inventory("/nonexistent")
    assert found["products"] == [] and found["inputs"] == []
    names = [item["name"] for item in found["engine"]]
    assert len(names) == len(set(names)) == 12 + 11 + 4
    assert {item["kind"] for item in found["engine"]} == {"input", "signal"}
    states = {rule["id"]: rule["state"] for rule in found["rules"]}
    assert states["trend_filtered_nq"] == "unconfirmed" and len(states) == len(found["rules"])
    for rule in found["rules"]:
        assert rule["layer"] in ("engine", "panel") and rule["switch"] in ("on", "off")
        # A rule waiting for the combine study has no result yet; every other has one.
        assert bool(rule["results"]) == (rule["state"] != "candidate")
        assert all(len(result) == 3 for result in rule["results"])
    json.dumps(found, allow_nan=False)


def test_pivots_are_served_as_known_at_the_range_end_and_counted_beyond_a_limit(
    tmp_path, monkeypatch
):
    base, _, _ = fake_panel(tmp_path)
    ends = (base["end_ns"] // SECOND).tolist()
    charts = PanelCharts(tmp_path)
    found = charts.pivots("NQ", OPEN, OPEN + 7200, 60, 100)
    assert found["count"] == 2 and found["revision"] == charts.timeline("NQ")["revision"]
    assert found["pivots"] == [
        [ends[19], ends[9], 1, 102.25, 2],
        [ends[39], ends[29], -1, 107.25, 2],
    ]
    # The extreme starts the range: the high made at the 10th minute is out.
    assert charts.pivots("NQ", ends[9], OPEN + 86400 * 2, 60, 100)["count"] == 3
    # The confirmation ends it: the low made at the 30th minute is not known at the 35th.
    assert charts.pivots("NQ", OPEN, ends[34], 60, 100)["pivots"] == [
        [ends[19], ends[9], 1, 102.25, 2]
    ]
    assert charts.pivots("NQ", OPEN, OPEN + 86400 * 2, 60, 3)["pivots"] is None
    assert charts.pivots("NQ", OPEN, OPEN + 86400 * 2, 60, 3)["count"] == 4
    assert charts.pivots("NQ", OPEN, OPEN + 7200, 60, 100, "other")["pivots"] == []
    with pytest.raises(ValueError, match="no 15-minute pivots"):
        charts.pivots("NQ", OPEN, OPEN + 7200, 15, 100)
    with pytest.raises(ValueError, match="at least one pivot"):
        charts.pivots("NQ", OPEN, OPEN + 7200, 60, 0)
    monkeypatch.setattr(api_server, "panel_charts", lambda: charts)
    params = dict(product=["NQ"], start=[str(OPEN)], end=[str(OPEN + 7200)], frame=["60"])
    assert bar_cli.panel_route("pivots", params)["count"] == 2
    # A panel built before pivots existed offers none.
    folder = tmp_path / "NQ-development-testNQ"
    manifest = json.loads((folder / "manifest.json").read_text())
    del manifest["pivots"]
    (folder / "manifest.json").write_text(json.dumps(manifest))
    stamp = (folder / "manifest.json").stat().st_mtime_ns + 10**9
    os.utime(folder / "manifest.json", ns=(stamp, stamp))
    assert charts.timeline("NQ")["pivot_frames"] == []
