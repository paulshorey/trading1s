"""Find where a condition held on the research panel, and what followed."""

import json

import numpy as np
import pytest
from backtest_runner import api_server, bar_cli, panel_find
from backtest_runner import panel as research
from backtest_runner.panel_chart import PanelCharts
from strategy_core.market import SECOND

DATES = (20181227, 20181228, 20181231, 20190102, 20190103)
MINUTES = 300  # one segment a date, from 23:00 UTC the evening before
FIRST = 1_545_865_200  # 2018-12-26 23:00 UTC


def outcome_panel(root, product="ES", extra=()):
    """Five clearing dates around the split. `mom_60` alternates sign every ten minutes,
    and each forward move is +1 after a positive `mom_60` and -1 after a negative one."""
    ends, dates, ids = [], [], []
    for k, day in enumerate(DATES):
        start = FIRST + 86400 * (k + (k >= 3))  # no session on New Year's Day
        ends += [start + 60 * (m + 1) for m in range(MINUTES)]
        dates += [day] * MINUTES
        ids += [k] * MINUTES
    n = len(ends)
    state = np.ones(n, np.int8)
    state[5] = -1  # on the five-minute decision grid
    sign = np.where((np.arange(n) // 10) % 2 == 0, 1.0, -1.0)
    close = 2500 + np.cumsum(sign) * 0.25
    base = dict(
        end_ns=np.array(ends, np.int64) * SECOND,
        date=np.array(dates, np.int32),
        segment=np.array(ids, np.int32),
        state=state,
        open=close,
        high=close + 0.25,
        low=close - 0.25,
        close=close,
        volume=np.full(n, 10.0),
        tick=np.full(n, 0.25),
    )
    features = dict(vol_ticks=np.full(n, 4.0), mom_60=sign * 1.5, rsi_15=50 + 10 * sign)
    features |= {name: np.ones(n) for name in extra}
    features = {k: np.where(state < 0, np.nan, v).astype(np.float32) for k, v in features.items()}
    labels = {"next_open": np.zeros(n, np.float32)}
    for h in research.HORIZONS:
        labels[f"fwd_{h}"] = sign.astype(np.float32)
        labels[f"lvol_{h}"] = np.full(n, 0.1, np.float32)
    folder = root / f"{product}-development-test{product}"
    for part, columns in (("base", base), ("features", features), ("labels", labels)):
        (folder / part).mkdir(parents=True)
        for name, values in columns.items():
            np.save(folder / part / f"{name}.npy", values)
    manifest = dict(
        panel_id=f"test{product}",
        product=product,
        period="development",
        start="2010-06-07",
        end="2022-12-31",
        calendar_edition="test",
        rows=n,
        features=[dict(name=k, unit="atr", description=k) for k in features],
        labels=[dict(name=k, description=k) for k in labels],
        rolls=[],
    )
    (folder / "manifest.json").write_text(json.dumps(manifest))
    return base


def test_find_jumps_to_the_next_and_previous_run_of_a_condition(tmp_path):
    base = outcome_panel(tmp_path)
    ends = (base["end_ns"] // SECOND).tolist()
    charts = PanelCharts(tmp_path)
    found = charts.find("ES", "mom_60 < 0", after=ends[0])
    # The first negative stretch is minutes 10 to 19.
    assert (found["at"], found["until"]) == (ends[10], ends[19])
    assert found["condition"] == "mom_60 < 0" and found["runs"] == len(ends) // 20
    assert found["length"] == 10
    assert found["defined"] == len(ends) - 1  # the unknown minute is outside
    assert charts.find("ES", "mom_60 < 0", after=ends[10])["at"] == ends[30]
    assert charts.find("ES", "mom_60 < 0", before=ends[30])["at"] == ends[10]
    assert charts.find("ES", "mom_60 < 0", before=ends[10])["at"] is None
    assert charts.find("ES", "mom_60 < 0", after=ends[-1])["at"] is None
    assert charts.find("ES", "mom_60 < 0", after=ends[0], revision="old")["at"] is None
    with pytest.raises(ValueError, match="outcome"):
        charts.find("ES", "fwd_60 > 0", after=ends[0])
    with pytest.raises(ValueError, match="no input"):
        charts.find("ES", "peer_nq_mom_5 > 0", after=ends[0])
    with pytest.raises(ValueError, match="after or before"):
        charts.find("ES", "mom_60 < 0")


def test_a_window_reports_the_share_of_each_bucket_where_the_condition_held(tmp_path):
    base = outcome_panel(tmp_path)
    ends = (base["end_ns"] // SECOND).tolist()
    charts = PanelCharts(tmp_path)
    found = charts.window("ES", ends[0] - 60, ends[59], 900, where="mom_60 > 0")
    # Fifteen-minute buckets of alternating ten-minute stretches; the unknown minute in
    # the first bucket is left out of its share.
    assert found["match"] == [
        round(9 / 14, 6),
        round(10 / 15, 6),
        round(5 / 15, 6),
        round(5 / 15, 6),
    ]
    assert found["condition"] == "mom_60 > 0"
    assert "match" not in charts.window("ES", ends[0] - 60, ends[59], 900)
    # Outcomes beside a condition would be an unlogged look.
    with pytest.raises(ValueError, match="What followed"):
        charts.window("ES", ends[0] - 60, ends[59], 900, labels=["fwd_60"], where="mom_60 > 0")
    assert charts.window("ES", ends[0] - 60, ends[59], 900, labels=["fwd_60"])["labels"]


def test_outcomes_read_the_play_years_purged_at_the_split_and_are_logged(tmp_path):
    outcome_panel(tmp_path / "panel")
    charts = PanelCharts(tmp_path / "panel")
    looks = tmp_path / "looks.jsonl"
    card = panel_find.outcomes(charts, ["ES"], "mom_60 > 0", looks=looks)
    assert card["years"] == "2010 to 2018" and card["products"] == ["ES"]
    rows_2018 = 3 * MINUTES // 5
    assert card["decisions"] == rows_2018 - 1  # the unknown minute is not a decision
    for h in research.HORIZONS:
        match = card["horizons"][str(h)]["match"]
        assert match["mean"] == pytest.approx(1.0) and match["up"] == pytest.approx(1.0)
        # Rows whose horizon ends in 2019 are purged: the last h minutes of 2018.
        purged = -(-h // 5)
        both = card["horizons"][str(h)]["base"]
        assert both["rows"] == rows_2018 - 1 - purged
        assert match["cost"] == pytest.approx((2 + 5 / 12.5) / (4 * np.sqrt(h)))
        assert match["volatility"] == pytest.approx(0.1)
        # Every horizon is broken down by year and by product within the one look.
        (year,) = card["by_year"][str(h)]
        assert year["year"] == 2018 and year["base"]["rows"] == rows_2018 - 1 - purged
        assert [p["product"] for p in card["by_product"][str(h)]] == ["ES"]
    assert card["detail"] == 60
    assert card["look"] == dict(number=1, condition_looks=1, condition_checks=0)
    # The check years are a separate action, counted as a check of the condition.
    check = panel_find.outcomes(charts, ["ES"], "mom_60>0", span="check", looks=looks)
    assert check["years"] == "2019 to 2022" and [y["year"] for y in check["by_year"]["60"]] == [
        2019
    ]
    assert check["decisions"] == 2 * MINUTES // 5
    assert check["look"] == dict(number=2, condition_looks=2, condition_checks=1)
    logged = [json.loads(line) for line in looks.read_text().splitlines()]
    assert [r["span"] for r in logged] == ["play", "check"]
    assert logged[0]["condition"] == "mom_60 > 0" and logged[0]["panels"] == {"ES": "testES"}
    assert panel_find.outcomes(charts, ["ES"], "rsi_15 < 50", looks=looks)["look"]["number"] == 3


def test_clauses_in_another_order_count_as_the_same_condition(tmp_path):
    outcome_panel(tmp_path / "panel")
    charts = PanelCharts(tmp_path / "panel")
    looks = tmp_path / "looks.jsonl"
    first = panel_find.outcomes(charts, ["ES"], "mom_60 > 0; rsi_15 < 55", "check", looks=looks)
    again = panel_find.outcomes(charts, ["ES"], "rsi_15 < 55; mom_60 > 0", "check", looks=looks)
    assert first["look"] == dict(number=1, condition_looks=1, condition_checks=1)
    assert again["look"] == dict(number=2, condition_looks=2, condition_checks=2)
    # Each card keeps the order it was entered in.
    assert again["condition"] == "rsi_15 < 55; mom_60 > 0"
    assert len(looks.read_text().splitlines()) == 2
    other = panel_find.outcomes(charts, ["ES"], "rsi_15 < 55", "check", looks=looks)
    assert other["look"] == dict(number=3, condition_looks=1, condition_checks=1)


def test_outcomes_skip_a_product_without_an_input_and_refuse_bad_choices(tmp_path):
    outcome_panel(tmp_path / "panel", "ES", extra=("peer_nq_mom_5",))
    outcome_panel(tmp_path / "panel", "NQ")
    charts = PanelCharts(tmp_path / "panel")
    looks = tmp_path / "looks.jsonl"
    card = panel_find.outcomes(charts, ["ES", "NQ"], "peer_nq_mom_5 > 0", looks=looks)
    assert card["products"] == ["ES"] and card["skipped"] == {"NQ": ["peer_nq_mom_5"]}
    both = panel_find.outcomes(charts, ["ES", "NQ"], "mom_60 > 0", looks=looks)
    assert [p["product"] for p in both["by_product"]["15"]] == ["ES", "NQ"]
    assert both["horizons"]["60"]["match"]["dates"] == 3  # dates shared by products
    for kwargs, message in (
        (dict(span="holdout"), "play years or the check years"),
        (dict(entry="vwap"), "next_open or at the close"),
    ):
        with pytest.raises(ValueError, match=message):
            panel_find.outcomes(charts, ["ES"], "mom_60 > 0", looks=looks, **kwargs)
    with pytest.raises(ValueError, match="No chosen product"):
        panel_find.outcomes(charts, ["NQ"], "peer_nq_mom_5 > 0", looks=looks)
    assert len(looks.read_text().splitlines()) == 2  # a refused card is not a look


def test_the_routes_serve_find_on_get_and_outcomes_on_post_only(tmp_path, monkeypatch):
    base = outcome_panel(tmp_path / "panel")
    ends = (base["end_ns"] // SECOND).tolist()
    charts = PanelCharts(tmp_path / "panel")
    monkeypatch.setattr(api_server, "panel_charts", lambda: charts)
    found = bar_cli.panel_route(
        "find", dict(product=["ES"], where=["mom_60 < 0"], after=[str(ends[0])])
    )
    assert found["at"] == ends[10]
    revision = charts._load("ES").revision
    params = dict(products=["ES"], where=["mom_60 > 0"])
    with pytest.raises(FileNotFoundError):
        bar_cli.panel_route("outcomes", params)
    with pytest.raises(FileNotFoundError):
        bar_cli.panel_route("find", params, "POST")
    # Omitting revision or read at the HTTP boundary is refused and logs nothing.
    for incomplete in (
        params,
        params | dict(revision=[revision]),
        params | dict(read=["page-read-0"]),
    ):
        with pytest.raises(ValueError, match="revision and read"):
            bar_cli.panel_route("outcomes", incomplete, "POST")
    assert not (tmp_path / "looks.jsonl").exists()
    card = bar_cli.panel_route(
        "outcomes", params | dict(revision=[revision], read=["page-read-0"]), "POST"
    )
    assert card["look"]["number"] == 1 and (tmp_path / "looks.jsonl").exists()
    window = dict(
        product=["ES"],
        start=[str(ends[0] - 60)],
        end=[str(ends[59])],
        step=["900"],
        where=["mom_60 > 0"],
    )
    assert len(bar_cli.panel_route("window", window)["match"]) == 4


def test_a_retry_after_a_lost_answer_is_the_same_look(tmp_path, monkeypatch):
    outcome_panel(tmp_path / "panel")
    charts = PanelCharts(tmp_path / "panel")
    monkeypatch.setattr(api_server, "panel_charts", lambda: charts)
    looks = tmp_path / "looks.jsonl"
    revision = charts._load("ES").revision
    params = dict(
        products=["ES"],
        where=["mom_60 > 0"],
        span=["check"],
        revision=[revision],
        read=["page-read-1"],
    )
    # The look is logged, then the answer is lost; the page retries with the same read.
    lost = bar_cli.panel_route("outcomes", params, "POST")
    retry = bar_cli.panel_route("outcomes", params | dict(where=["mom_60>0"]), "POST")
    assert lost["look"] == retry["look"] == dict(number=1, condition_looks=1, condition_checks=1)
    assert len(looks.read_text().splitlines()) == 1
    assert json.loads(looks.read_text())["read"] == "page-read-1"
    # A new read is a new look, and a read ID cannot name another card.
    other = panel_find.outcomes(charts, ["ES"], "mom_60 > 0", "check", read="page-read-2")
    assert other["look"] == dict(number=2, condition_looks=2, condition_checks=2)
    with pytest.raises(ValueError, match="another card"):
        panel_find.outcomes(charts, ["ES"], "rsi_15 < 55", "check", read="page-read-1")
    with pytest.raises(ValueError, match="another card"):
        panel_find.outcomes(charts, ["ES"], "mom_60 > 0", "check", "close", read="page-read-1")
    with pytest.raises(ValueError, match="read ID"):
        panel_find.outcomes(charts, ["ES"], "mom_60 > 0", read="bad id")
    assert len(looks.read_text().splitlines()) == 2


def test_a_retry_after_a_secondary_panel_was_rebuilt_is_refused(tmp_path):
    import os

    outcome_panel(tmp_path / "panel", "ES")
    outcome_panel(tmp_path / "panel", "NQ")
    charts = PanelCharts(tmp_path / "panel")
    looks = tmp_path / "looks.jsonl"
    revision = charts._load("ES").revision
    args = (charts, ["ES", "NQ"], "mom_60 > 0", "check")
    panel_find.outcomes(*args, looks=looks, revision=revision, read="page-read-1")
    logged = looks.read_text()
    # NQ is rebuilt before the retry, while ES keeps the revision the page drew.
    manifest = tmp_path / "panel" / "NQ-development-testNQ" / "manifest.json"
    stamp = manifest.stat().st_mtime_ns + 10**9
    os.utime(manifest, ns=(stamp, stamp))
    with pytest.raises(ValueError, match="another card"):
        panel_find.outcomes(*args, looks=looks, revision=revision, read="page-read-1")
    assert looks.read_text() == logged  # the original look stands


def test_a_retry_repeats_the_requested_products_skipped_ones_too(tmp_path):
    import os

    outcome_panel(tmp_path / "panel", "ES", extra=("peer_nq_mom_5",))
    outcome_panel(tmp_path / "panel", "NQ")
    charts = PanelCharts(tmp_path / "panel")
    looks = tmp_path / "looks.jsonl"
    where = "peer_nq_mom_5 > 0"
    card = panel_find.outcomes(charts, ["ES", "NQ"], where, looks=looks, read="page-read-1")
    assert card["skipped"] == {"NQ": ["peer_nq_mom_5"]}
    logged = looks.read_text()
    assert json.loads(logged)["requested"] == ["ES", "NQ"]
    again = panel_find.outcomes(charts, ["ES", "NQ"], where, looks=looks, read="page-read-1")
    assert again["look"] == card["look"]
    # Another scope, or a rebuilt NQ that still lacks the input, is another card.
    from backtest_runner.json_server import Conflict

    with pytest.raises(Conflict, match="another card"):  # answered with 409
        panel_find.outcomes(charts, ["ES"], where, looks=looks, read="page-read-1")
    manifest = tmp_path / "panel" / "NQ-development-testNQ" / "manifest.json"
    stamp = manifest.stat().st_mtime_ns + 10**9
    os.utime(manifest, ns=(stamp, stamp))
    with pytest.raises(ValueError, match="another card"):
        panel_find.outcomes(charts, ["ES", "NQ"], where, looks=looks, read="page-read-1")
    assert looks.read_text() == logged


def test_the_server_records_a_look_only_from_the_page(tmp_path, monkeypatch):
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    outcome_panel(tmp_path / "panel")
    charts = PanelCharts(tmp_path / "panel")
    monkeypatch.setattr(api_server, "panel_charts", lambda: charts)
    server = ThreadingHTTPServer(("127.0.0.1", 0), bar_cli.BarHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    revision = charts._load("ES").revision
    base_url = (
        f"http://127.0.0.1:{server.server_port}/api/panel/outcomes?products=ES&where=mom_60%3E0"
    )
    url = f"{base_url}&revision={revision}"
    try:
        header = {bar_cli.WRITE_HEADER: "research-web"}
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(urllib.request.Request(url + "&read=page-read-0", method="POST"))
        assert refused.value.code == 400
        # Missing revision or read is rejected with 400 and logs nothing.
        for missing in (base_url, url, base_url + "&read=page-read-0"):
            with pytest.raises(urllib.error.HTTPError) as bad:
                urllib.request.urlopen(
                    urllib.request.Request(missing, method="POST", headers=header)
                )
            assert bad.value.code == 400
        assert not (tmp_path / "looks.jsonl").exists()
        sent = urllib.request.Request(url + "&read=page-read-1", method="POST", headers=header)
        with urllib.request.urlopen(sent) as answer:
            assert json.load(answer)["look"]["number"] == 1
        # A read ID reused for another card is a conflict, which the page answers with a
        # new read; other refusals keep the ID.
        first = urllib.request.Request(url + "&read=page-read-9", method="POST", headers=header)
        urllib.request.urlopen(first).close()
        clash = urllib.request.Request(
            url + "&read=page-read-9&span=check", method="POST", headers=header
        )
        with pytest.raises(urllib.error.HTTPError) as conflict:
            urllib.request.urlopen(clash)
        assert conflict.value.code == 409
        rebuilt = urllib.request.Request(
            base_url + "&revision=old-revision&read=page-read-9", method="POST", headers=header
        )
        with pytest.raises(urllib.error.HTTPError) as stale:
            urllib.request.urlopen(rebuilt)
        assert stale.value.code == 409
    finally:
        server.shutdown()
        server.server_close()


def test_a_threshold_is_kept_exactly_in_the_shade_the_card_and_the_log(tmp_path):
    outcome_panel(tmp_path / "panel")
    charts = PanelCharts(tmp_path / "panel")
    looks = tmp_path / "looks.jsonl"
    # mom_60 is exactly 1.5 or -1.5, so these two thresholds select different rows.
    held = charts._load("ES")
    for order in (("1.4999999", "1.5"), ("1.5", "1.4999999")):
        shares = {v: charts.condition(held, f"mom_60 > {v}")[0].sum() for v in order}
        assert shares["1.4999999"] > 0 and shares["1.5"] == 0
    card = panel_find.outcomes(charts, ["ES"], "mom_60 > 1.4999999", looks=looks)
    assert card["condition"] == "mom_60 > 1.4999999" and card["matches"] > 0
    assert panel_find.outcomes(charts, ["ES"], "mom_60 > 1.5", looks=looks)["matches"] == 0
    logged = [json.loads(line)["condition"] for line in looks.read_text().splitlines()]
    assert logged == ["mom_60 > 1.4999999", "mom_60 > 1.5"]


def test_flat_moves_from_the_next_open_count_as_flat_and_serve_as_json(tmp_path, monkeypatch):
    """The horizon closes exactly at the next open, one tick above the decision close.
    The two labels are rounded apart, so the move rebuilt from them is a residue."""
    outcome_panel(tmp_path / "panel")
    folder = tmp_path / "panel" / "ES-development-testES"
    n = len(np.load(folder / "base" / "state.npy"))
    np.save(folder / "features" / "vol_ticks.npy", np.full(n, 3.0, np.float32))
    np.save(folder / "labels" / "next_open.npy", np.full(n, 1 / 3, np.float32))
    for h in research.HORIZONS:
        np.save(folder / "labels" / f"fwd_{h}.npy", np.full(n, 1 / 3 / np.sqrt(h), np.float32))
    charts = PanelCharts(tmp_path / "panel")
    monkeypatch.setattr(api_server, "panel_charts", lambda: charts)
    params = dict(products=["ES"], where=["mom_60 > 0"], span=["check"], read=["flat-read-1"])
    with pytest.raises(ValueError, match="rebuilt"):
        bar_cli.panel_route("outcomes", params | dict(revision=["old"]), "POST")
    assert not (tmp_path / "looks.jsonl").exists()  # a refused card is not a look
    revision = charts._load("ES").revision
    card = bar_cli.panel_route("outcomes", params | dict(revision=[revision]), "POST")
    json.dumps(card, allow_nan=False)
    for h in research.HORIZONS:
        match = card["horizons"][str(h)]["match"]
        assert match["flat"] == 1.0 and match["up"] is None and match["up_se"] is None
        assert abs(match["mean"]) < 1e-6
    logged = (tmp_path / "looks.jsonl").read_text().splitlines()
    assert len(logged) == 1 and json.loads(logged[0])["span"] == "check"


def test_one_matching_minute_shades_its_whole_day_bucket_from_its_first_minute(tmp_path):
    base = outcome_panel(tmp_path)
    folder = tmp_path / "ES-development-testES"
    mom = np.load(folder / "features" / "mom_60.npy")
    mom[7] = 9.0
    np.save(folder / "features" / "mom_60.npy", mom)
    ends = (base["end_ns"] // SECOND).tolist()
    charts = PanelCharts(tmp_path)
    day = charts.window("ES", ends[0] - 60, ends[MINUTES - 1], 86400, where="mom_60 > 5")
    # One of the first date's 299 known minutes, kept above zero, and nothing elsewhere.
    assert day["match"][0] == round(1 / (MINUTES - 1), 6) and day["match"][0] > 0
    assert day["match_start"][0] == ends[0] - 60
    quarter = charts.window("ES", ends[0] - 60, ends[59], 900, where="mom_60 > 5")
    assert quarter["match_start"] == [ends[k] - 60 for k in (0, 15, 30, 45)]


def test_a_card_reads_each_panel_once_and_logs_the_revision_it_read(tmp_path, monkeypatch):
    outcome_panel(tmp_path / "panel", "ES")
    outcome_panel(tmp_path / "panel", "NQ")
    charts = PanelCharts(tmp_path / "panel")
    looks = tmp_path / "looks.jsonl"
    calls, load = [], charts._load

    def counted(product):
        calls.append(product)
        return load(product)

    monkeypatch.setattr(charts, "_load", counted)
    revision = load("ES").revision
    panel_find.outcomes(charts, ["ES", "NQ"], "mom_60 > 0", looks=looks, revision=revision)
    assert calls == ["ES", "NQ"]
    logged = json.loads(looks.read_text())
    assert logged["revisions"] == {"ES": revision, "NQ": load("NQ").revision}


def test_a_retry_refuses_changed_evidence_under_the_same_panel_revision(tmp_path, monkeypatch):
    from backtest_runner import studies
    from backtest_runner.json_server import Conflict

    outcome_panel(tmp_path / "panel", "ES")
    charts = PanelCharts(tmp_path / "panel")
    looks = tmp_path / "looks.jsonl"
    revision = charts._load("ES").revision
    first = panel_find.outcomes(
        charts,
        ["ES"],
        "mom_60 > 0",
        span="check",
        looks=looks,
        revision=revision,
        read="cost-check-1",
    )
    logged = looks.read_text()
    again = panel_find.outcomes(
        charts,
        ["ES"],
        "mom_60 > 0",
        span="check",
        looks=looks,
        revision=revision,
        read="cost-check-1",
    )
    assert again["look"] == first["look"]
    # With the panel revision held fixed, a changed fee assumption produces different
    # evidence and cannot inherit the original check's look number.
    monkeypatch.setattr(studies, "FEE_USD", studies.FEE_USD + 5.0)
    with pytest.raises(Conflict, match="another card"):
        panel_find.outcomes(
            charts,
            ["ES"],
            "mom_60 > 0",
            span="check",
            looks=looks,
            revision=revision,
            read="cost-check-1",
        )
    assert looks.read_text() == logged


def test_a_one_tick_move_across_a_tick_size_halving_is_not_counted_as_flat(tmp_path):
    """Across 6E's tick-size halving (0.0001 to 0.00005), a genuine rise of 0.00005 is
    half an old tick: rounding on the finer grid keeps it up rather than flat."""
    outcome_panel(tmp_path / "panel", "6E")
    folder = tmp_path / "panel" / "6E-development-test6E"
    n = len(np.load(folder / "base" / "state.npy"))
    # First half of rows at 0.0001, second half at 0.00005; horizons crossing the boundary
    # move by +0.00005 (half an old tick = one new tick).
    boundary = MINUTES
    tick = np.where(np.arange(n) < boundary, 0.0001, 0.00005)
    np.save(folder / "base" / "tick.npy", tick)
    np.save(folder / "features" / "vol_ticks.npy", np.full(n, 2.0, np.float32))
    np.save(folder / "labels" / "next_open.npy", np.zeros(n, np.float32))
    # Set mom_60 > 0 only on one decision row whose 60-minute horizon crosses the boundary.
    cross = boundary - 30
    mom = np.full(n, -1.0, np.float32)
    mom[cross] = 1.0
    np.save(folder / "features" / "mom_60.npy", mom)
    # Move = +0.00005 = 0.5 old ticks; vol_ticks = 2.0 -> sigma = 0.0002 ->
    # move / (sigma * sqrt(h)) = 0.25 / sqrt(h).
    for h in research.HORIZONS:
        np.save(
            folder / "labels" / f"fwd_{h}.npy",
            np.full(n, 0.25 / np.sqrt(h), np.float32),
        )
    charts = PanelCharts(tmp_path / "panel")
    card = panel_find.outcomes(
        charts, ["6E"], "mom_60 > 0", span="play", entry="close", looks=tmp_path / "looks.jsonl"
    )
    # At 60 and 240 minutes the horizon crosses into the 0.00005 regime, so +0.00005 is
    # one new tick (up, not flat).
    for h in ("60", "240"):
        match = card["horizons"][h]["match"]
        assert match["rows"] == 1
        assert match["flat"] == 0.0
        assert match["up"] == 1.0


def test_a_play_read_never_indexes_a_label_that_reaches_the_check_years(tmp_path):
    """A guarded label accessor proves play reads exclude crossing rows before touching
    any horizon label (fwd, lvol or next_open)."""
    outcome_panel(tmp_path / "panel", "ES")
    charts = PanelCharts(tmp_path / "panel")
    held = charts._load("ES")
    dates = np.asarray(held.panel.base("date"))
    last = len(dates) - 1
    real_label = held.panel.label

    class Guarded:
        def __init__(self, array, horizon):
            self.array = array
            self.horizon = horizon

        def __getitem__(self, idx):
            rows = np.asarray(idx, dtype=np.int64)
            end = dates[np.minimum(rows + self.horizon, last)]
            assert (end < panel_find.SPLIT).all(), (
                f"play read touched check-crossing label at horizon {self.horizon}"
            )
            return self.array[idx]

    def guarded_label(name):
        arr = real_label(name)
        if name == "next_open":
            return Guarded(arr, 1)
        return Guarded(arr, int(name.split("_")[-1]))

    held.panel.label = guarded_label
    card = panel_find.outcomes(
        charts, ["ES"], "mom_60 > 0", span="play", entry="next_open", looks=tmp_path / "looks.jsonl"
    )
    assert card["horizons"]["240"]["match"]["rows"] < card["horizons"]["5"]["match"]["rows"]


def test_a_retry_after_failure_before_logging_accepts_a_rebuilt_secondary_panel(
    tmp_path, monkeypatch
):
    """Before any look is logged, only the drawn primary panel's revision is pinned.
    If logging fails, rebuilding a secondary panel and retrying the same ID succeeds once
    and records the new secondary revision."""
    import os

    outcome_panel(tmp_path / "panel", "ES")
    outcome_panel(tmp_path / "panel", "NQ")
    charts = PanelCharts(tmp_path / "panel")
    looks = tmp_path / "looks.jsonl"
    es_rev = charts._load("ES").revision
    nq_rev_before = charts._load("NQ").revision

    def fail_log(*_args, **_kwargs):
        raise OSError("disk full")

    with monkeypatch.context() as broken:
        broken.setattr(panel_find, "log_look", fail_log)
        with pytest.raises(OSError, match="disk full"):
            panel_find.outcomes(
                charts,
                ["ES", "NQ"],
                "mom_60 > 0",
                span="check",
                looks=looks,
                revision=es_rev,
                read="prelog-retry-1",
            )
    assert not looks.exists()
    manifest = tmp_path / "panel" / "NQ-development-testNQ" / "manifest.json"
    stamp = manifest.stat().st_mtime_ns + 10**9
    os.utime(manifest, ns=(stamp, stamp))
    nq_rev_after = charts._load("NQ").revision
    assert nq_rev_after != nq_rev_before
    card = panel_find.outcomes(
        charts,
        ["ES", "NQ"],
        "mom_60 > 0",
        span="check",
        looks=looks,
        revision=es_rev,
        read="prelog-retry-1",
    )
    assert card["look"] == dict(number=1, condition_looks=1, condition_checks=1)
    logged = [json.loads(line) for line in looks.read_text().splitlines()]
    assert len(logged) == 1 and logged[0]["revisions"] == {"ES": es_rev, "NQ": nq_rev_after}


def test_a_truncated_append_does_not_block_later_looks_or_retries(tmp_path):
    """If an interrupted write leaves a partial JSON line at the end of looks.jsonl,
    the prior look stays intact and retrying appends the check on a fresh line once."""
    outcome_panel(tmp_path / "panel", "ES")
    charts = PanelCharts(tmp_path / "panel")
    looks = tmp_path / "looks.jsonl"
    rev = charts._load("ES").revision
    first = panel_find.outcomes(
        charts, ["ES"], "mom_60 > 0", span="play", looks=looks, revision=rev, read="prior-read-1"
    )
    assert first["look"]["number"] == 1
    # Simulate an interrupted append leaving a partial record with no trailing newline.
    with open(looks, "a") as handle:
        handle.write('{"at":"2026-12-07T00:00:00+00:00","read":"cut-short')
    recovered = panel_find.outcomes(
        charts, ["ES"], "mom_60 > 0", span="check", looks=looks, revision=rev, read="check-after-1"
    )
    # Truncated line could not have returned a card: complete records are Look 1 and Look 2.
    assert recovered["look"] == dict(number=2, condition_looks=2, condition_checks=1)
    # Retrying the same read ID returns the same counts without appending again.
    again = panel_find.outcomes(
        charts, ["ES"], "mom_60 > 0", span="check", looks=looks, revision=rev, read="check-after-1"
    )
    assert again["look"] == recovered["look"]
    lines = looks.read_text().splitlines()
    assert len(lines) == 3 and json.loads(lines[0])["read"] == "prior-read-1"
    assert json.loads(lines[2])["read"] == "check-after-1"


def test_minute_panel_rejects_temporal_condition_operators(tmp_path):
    base = outcome_panel(tmp_path / "panel", "ES")
    ends = (base["end_ns"] // SECOND).tolist()
    charts = PanelCharts(tmp_path / "panel")
    looks = tmp_path / "looks.jsonl"
    for expr in (
        "rsi_15 > mom_60",
        "mom_60 > 0; rsi_15 >= vol_ticks",
        "was_true(rsi_15 < 45, 60)",
        "crossed_above(mom_60, 0)",
        "crossed_below(mom_60, 0)",
        "flipped(mom_60, 1.5, 10)",
    ):
        with pytest.raises(ValueError, match="one-second decision data"):
            charts.find("ES", expr, after=ends[0])
        with pytest.raises(ValueError, match="one-second decision data"):
            charts.window("ES", ends[0] - 60, ends[59], 900, where=expr)
        with pytest.raises(ValueError, match="one-second decision data"):
            panel_find.outcomes(charts, ["ES"], expr, looks=looks)
    assert not looks.exists()
