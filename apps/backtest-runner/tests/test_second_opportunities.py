import csv
import json
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
import pytest
from backtest_runner import bar_cli, second_opportunities, second_urls
from backtest_runner.feature_archive import fingerprint
from backtest_runner.second_archive import FORMAT
from backtest_runner.session_pilot import digest
from strategy_core.market import SECOND
from strategy_core.opportunities import MoveSpec


def store(root, closes=None):
    days = {}
    for i, status in enumerate(["active", "pre_roll", "post_roll", "abstain", "active"]):
        day = f"2021-11-0{i + 1}" if i < 4 else "2023-01-03"
        start = second_urls.parse_utc(day)
        path = root / "GC" / day / "rows.npz"
        # Only the active development partition is readable.
        if not i:
            path.parent.mkdir(parents=True)
            raw = np.zeros((9, 6), np.int64)
            raw[:, :4] = np.asarray(closes if closes is not None else np.arange(9) * 4)[:, None]
            raw[:, 4] = 1
            np.savez(
                path,
                raw=raw,
                vol_ticks=np.ones(9),
                instrument_id=np.full(9, 37),
                rsi_15=np.array([np.nan, 10, 40, 70, 70, 70, 70, 70, 70]),
            )
        days[day] = dict(
            id=day,
            segments=[[start * SECOND, (start + 9) * SECOND]],
            tick=1,
            status=status,
            symbol="GCZ1",
            delivery="2021-12",
            rows_sha=digest(path) if not i else "",
        )
    seal = dict(
        format=FORMAT,
        product="GC",
        edition="test",
        days=days,
        features={"rsi_15": {}, "vol_ticks": {}},
    )
    pin = fingerprint(seal)
    (root / "GC" / (pin + ".json")).write_text(json.dumps(seal))
    (root / "GC" / "current").write_text(pin)
    return pin


def test_cli_independent_inputs_condition_and_review(tmp_path, monkeypatch, capsys):
    root = tmp_path / "seconds"
    pin = store(root)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "research",
            "second-opportunities",
            "--store",
            str(root),
            "--end",
            "2021-11-04",
            "--reach",
            "1",
            "--horizon",
            "4",
            "--features",
            "rsi_15",
            "--where",
            "rsi_15 < 50",
        ],
    )
    bar_cli.main()
    result = json.loads(capsys.readouterr().out)
    folder = Path(result["path"])
    report = json.loads((folder / "run.json").read_text())
    assert fingerprint(report["request"]) == folder.name
    assert report["request"]["pins"] == {"GC": pin}
    assert report["summary"]["GC"] == dict(
        first="2021-11-01",
        last="2021-11-04",
        days=4,
        rows=5,
        up=5,
        down=0,
        decisions=9,
        censored=4,
        review=2,
        match_rows=2,
        match_up=2,
        match_down=0,
        other_rows=2,
        other_up=2,
        other_down=0,
        undefined=1,
    )
    assert json.loads((tmp_path / "looks.jsonl").read_text())["run"] == folder.name
    inputs = pq.read_table(folder / "GC/2021-11-01.inputs.parquet")
    labels = pq.read_table(folder / "GC/2021-11-01.labels.parquet")
    assert inputs.column_names == ["end_ns", "instrument_id", "vol_ticks", "rsi_15"]
    assert inputs["rsi_15"].null_count == 1
    assert inputs["instrument_id"][0].as_py() == 37
    assert inputs["end_ns"][:5].equals(labels["end_ns"])
    with (folder / "review.csv").open() as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 2
    url = second_urls.parse_explorer_url(rows[0]["chart"])
    assert url["at"] * SECOND == inputs["end_ns"][0].as_py()
    assert url["pins"] == {"GC": pin}
    assert url["end"] == url["at"] + 4
    with pytest.raises(SystemExit):
        bar_cli.main()
    assert "already exists" in capsys.readouterr().err


def test_fails_closed_before_publish(tmp_path):
    root = tmp_path / "seconds"
    store(root)
    opts = dict(spec=MoveSpec(), features=[])
    for end in [None, date(2023, 1, 3), date(2026, 9, 1)]:
        with pytest.raises(ValueError, match=r"development|holdout"):
            second_opportunities.run(root, ["GC"], end=end, **opts)
    assert not (tmp_path / "looks.jsonl").exists()
    (root / "GC/2021-11-01/rows.npz").write_bytes(b"changed")
    with pytest.raises(ValueError, match="Modified decision rows"):
        second_opportunities.run(root, ["GC"], end=date(2021, 11, 4), **opts)
    assert not list((tmp_path / "second-opportunities").iterdir())


@pytest.mark.parametrize("where", [None, "rsi_15 < 50"])
def test_summary_counts_for_excluded_dates(tmp_path, where):
    root = tmp_path / "seconds"
    store(root)
    result = second_opportunities.run(
        root,
        ["GC"],
        start=date(2021, 11, 2),
        end=date(2021, 11, 3),
        features=[],
        where=where,
        spec=MoveSpec(),
    )
    counts = dict(rows=0, up=0, down=0, decisions=0, censored=0, review=0)
    if where:
        counts.update(
            match_rows=0,
            match_up=0,
            match_down=0,
            other_rows=0,
            other_up=0,
            other_down=0,
            undefined=0,
        )
    assert result["summary"]["GC"] == dict(first="2021-11-02", last="2021-11-03", days=2, **counts)


def test_chart_is_pin_bound_and_stable_across_zoom(tmp_path):
    from backtest_runner.second_data import route

    root = tmp_path / "seconds"
    pin = store(root)
    spec = MoveSpec(horizon=4, reach=1)
    result = second_opportunities.run(root, ["GC"], spec=spec, features=[], end=date(2021, 11, 4))
    folder = Path(result["path"])
    t = second_urls.parse_utc("2021-11-01")
    query = dict(product=["GC"], start=[t], end=[t + 9], pins=[json.dumps({"GC": pin})])
    response = route("opportunities", query, root)
    assert response["run"] == folder.name
    assert [v["t"] - t for v in response["markers"]] == [1, 5]
    assert all(v["held"] and v["side"] == 1 for v in response["markers"])
    query.update(start=[t + 1], end=[t + 5])
    assert route("opportunities", query, root)["markers"] == response["markers"][1:]
    assert len(route("opportunities", dict(query, every=["1"]), root)["markers"]) == 4
    with pytest.raises(ValueError, match="matches"):
        route("opportunities", dict(query, run=["../other"]), root)
    (folder / "GC" / "2021-11-01.labels.parquet").write_bytes(b"bad")
    with pytest.raises(ValueError, match="Modified opportunity"):
        route("opportunities", query, root)
    manifest = json.loads((root / "GC" / (pin + ".json")).read_text())
    manifest["edition"] = "other"
    new_pin = fingerprint(manifest)
    (root / "GC" / (new_pin + ".json")).write_text(json.dumps(manifest))
    query["pins"] = [json.dumps({"GC": new_pin})]
    assert route("opportunities", query, root) == dict(runs=[], markers=[])


def test_chart_reads_clean_crossings_in_both_directions(tmp_path):
    from backtest_runner.second_data import route

    root = tmp_path / "seconds"
    pin = store(root, closes=[0, 4, 5, -1, 5, 4, 6, 7, 8])
    spec = MoveSpec(horizon=4, reach=1)
    second_opportunities.run(root, ["GC"], spec=spec, features=[], end=date(2021, 11, 4))
    t = second_urls.parse_utc("2021-11-01")
    query = dict(
        product=["GC"], start=[t], end=[t + 9], pins=[json.dumps({"GC": pin})], every=["1"]
    )
    markers = route("opportunities", query, root)["markers"]
    assert [(m["t"] - t, m["side"], m["held"]) for m in markers] == [
        (1, 1, False),
        (3, -1, False),
        (4, 1, True),
    ]
    assert all(m["retained"] < 0 for m in markers if not m["held"])
