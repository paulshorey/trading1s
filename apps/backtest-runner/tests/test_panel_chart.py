"""Chart viewports of the research panel and the inventory built from it."""

import json

import numpy as np
import pytest
from backtest_runner import bar_cli, inventory, panel_chart, studies
from backtest_runner import panel as research
from backtest_runner.panel_chart import PanelCharts
from strategy_core.market import SECOND

OPEN = 1_578_265_200  # 2020-01-05 23:00 UTC, on every bucket grid up to an hour
INPUTS = dict(
    mom_5="atr", mom_60="atr", rsi_15="index_0_100", high_step_60="atr", low_step_60="atr"
)


def fake_panel(root, product="NQ", extra=(), period="development"):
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
        **{name: np.arange(n, dtype=float) for name in extra},
    )
    features = {k: np.where(state < 0, np.nan, v).astype(np.float32) for k, v in features.items()}
    labels = dict(fwd_60=(wave * 2).astype(np.float32))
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
        end="2022-12-31",
        calendar_edition="test",
        rows=n,
        features=[
            dict(name=k, unit=INPUTS.get(k, "seconds"), description=f"About {k}") for k in features
        ],
        labels=[dict(name="fwd_60", description="Close change over the horizon")],
        rolls=[dict(date="2020-01-07", front="2020-03", gap=1.5)],
    )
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
    assert found["features"][0] == ["mom_5", "atr", "About mom_5", "Momentum"]
    assert found["rolls"] == [["2020-01-07", "2020-03"]] and found["tick"] == 0.25
    # Only rungs whose inputs this panel holds are offered.
    ladders = {ladder["id"]: ladder["rungs"] for ladder in found["ladders"]}
    assert ladders == dict(momentum=["5m", "1h"], rsi=["15m"], range=[], structure=["1h"])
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
    # A range inside each date still returns both whole dates.
    days = charts.window("NQ", OPEN + 3600, OPEN + 86400 + 600, 86400)
    assert days["t"] == [OPEN + 7200, OPEN + 94500]
    assert days["o"] == [99.75, 129.75] and days["c"] == [129.75, 159.75]
    assert days["v"] == [1140.0, 1200.0] and days["quality"] == [2, 0]
    assert charts.window("NQ", OPEN - 7200, OPEN - 3600, 60)["t"] == []


def test_a_window_refuses_what_it_cannot_draw(tmp_path, monkeypatch):
    fake_panel(tmp_path)
    charts = PanelCharts(tmp_path)
    with pytest.raises(ValueError, match="Choose a resolution"):
        charts.window("NQ", OPEN, OPEN + 600, 120)
    with pytest.raises(ValueError, match="Range end must follow"):
        charts.window("NQ", OPEN, OPEN, 60)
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
        panel_chart.Loaded(research.latest("NQ", "confirmation", tmp_path))


def test_the_panel_route_reads_names_and_ranges(tmp_path, monkeypatch):
    fake_panel(tmp_path)
    monkeypatch.setattr(bar_cli, "panel_charts", lambda: PanelCharts(tmp_path))
    assert list(bar_cli.panel_route("catalog", {})) == ["NQ"]
    params = dict(product=["NQ"], start=[str(OPEN)], end=[str(OPEN + 600)], step=["300"])
    found = bar_cli.panel_route("window", params | dict(columns=["mom_5,rsi_15"], labels=[""]))
    assert list(found["columns"]) == ["mom_5", "rsi_15"] and found["labels"] == {}
    assert bar_cli.panel_route("timeline", dict(product=["NQ"]))["panel"] == "testNQ"
    with pytest.raises(FileNotFoundError):
        bar_cli.panel_route("unknown", params)


def test_the_inventory_joins_panels_with_their_stored_screen(tmp_path):
    panels, out = tmp_path / "panel", tmp_path / "studies"
    fake_panel(panels, "NQ", extra=("us_cpi_since_s",))
    fake_panel(panels, "ES")
    found = inventory.inventory(panels, out)
    assert found["products"] == ["ES", "NQ"] and found["screens"] == {}
    rows = {row["name"]: row for row in found["inputs"]}
    assert rows["mom_5"]["products"] == ["ES", "NQ"] and rows["mom_5"]["family"] == "Momentum"
    assert rows["us_cpi_since_s"]["products"] == ["NQ"]
    assert rows["us_cpi_since_s"]["family"] == "Named events" and rows["mom_5"]["screen"] == {}
    assert [label["name"] for label in found["labels"]] == ["fwd_60"]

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
    found = inventory.inventory(panels, out)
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
    # A screen of other panels is not.
    fake_panel(panels / "later", "NQ")
    assert inventory.inventory(panels / "later", out)["screens"] == {}


def test_the_inventory_names_every_engine_column_and_rule():
    found = inventory.inventory("/nonexistent")
    assert found["products"] == [] and found["inputs"] == []
    names = [item["name"] for item in found["engine"]]
    assert len(names) == len(set(names)) == 12 + 11 + 4
    assert {item["kind"] for item in found["engine"]} == {"input", "signal"}
    states = {rule["id"]: rule["state"] for rule in found["rules"]}
    assert states["trend_filtered_nq"] == "off" and len(states) == len(found["rules"])
    for rule in found["rules"]:
        assert rule["layer"] in ("engine", "panel") and rule["results"]
        assert all(len(result) == 3 for result in rule["results"])
    json.dumps(found, allow_nan=False)
