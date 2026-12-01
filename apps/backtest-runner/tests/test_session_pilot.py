import hashlib
import json
import sys
from datetime import date
from types import SimpleNamespace

import numpy as np
import pytest
from backtest_runner import bar_archive, bar_cli, session_pilot
from backtest_runner.calendars import Session
from backtest_runner.databento_common import to_ns
from strategy_core.market import MINUTE, SECOND, SessionCalendar


@pytest.fixture
def pilot_store(tmp_path, monkeypatch):
    opens = np.array([to_ns(f"2021-11-{day}T23:59:00Z") for day in (24, 25, 28)], dtype=np.int64)
    cal = SessionCalendar("test GC calendar", opens, opens + 2 * MINUTE)
    sessions = [
        Session(date(2021, 11, 26), opens[0], cal.closes[1], opens[0], date(2021, 11, 25)),
        Session(date(2021, 11, 29), opens[2], cal.closes[2], cal.closes[1]),
    ]
    monkeypatch.setattr(session_pilot, "load_sessions", lambda *_, **__: (cal, [], sessions))

    start, end = "2021-11-24", "2021-11-30"
    job = dict(
        product="GC", file=str(tmp_path / "source"), job_id="pilot", start=start, end_exclusive=end
    )
    monkeypatch.setattr(session_pilot, "jobs", lambda: [job])
    monkeypatch.setattr(bar_archive, "read_job", lambda *args, **kwargs: job)
    (tmp_path / "manifest.json").write_text(json.dumps({"files": []}))
    (tmp_path / "condition.json").write_text(
        json.dumps([dict(date=f"2021-11-{day}", condition="available") for day in range(24, 30)])
    )
    mappings = {
        symbol: [dict(start_date=date(2021, 11, 24), end_date=date(2021, 11, 30), symbol=str(iid))]
        for iid, symbol in enumerate(("GCZ1", "GCZ1-GCG2"), 1)
    }
    dtype = [
        (name, "i8")
        for name in ("ts_event", "instrument_id", "open", "high", "low", "close", "volume")
    ]
    first, later, next_session = opens.tolist()
    records = np.array(
        [
            (first, 1, 100_000_000, 100_000_000, 100_000_000, 100_000_000, 7),
            (first + SECOND, 2, 100_000_000, 100_000_000, 100_000_000, 100_000_000, 13),
            (first + MINUTE, 1, 200_000_000, 200_000_000, 200_000_000, 200_000_000, 3),
            (later, 1, 300_000_000, 300_000_000, 300_000_000, 300_000_000, 5),
            (next_session, 1, 400_000_000, 400_000_000, 400_000_000, 400_000_000, 11),
        ],
        dtype=dtype,
    )
    store = SimpleNamespace(
        schema="ohlcv-1s",
        dataset="GLBX.MDP3",
        stype_in=bar_archive.db.SType.PARENT,
        stype_out=bar_archive.db.SType.INSTRUMENT_ID,
        symbols=["GC.FUT"],
        start=SimpleNamespace(value=to_ns(start)),
        end=SimpleNamespace(value=to_ns(end)),
        mappings=mappings,
        records=records,
    )
    store.to_ndarray = lambda count: iter(np.array_split(store.records, 3))
    monkeypatch.setattr(bar_archive.db.DBNStore, "from_file", lambda path: store)
    return store


def test_pilot_applies_thanksgiving_trade_date_and_verifies_retry(
    pilot_store, tmp_path, monkeypatch, capsys
):
    output = tmp_path / "output"
    monkeypatch.setattr(sys, "argv", ["research", "session-pilot", "2021-11", str(output)])
    bar_cli.main()
    result = json.loads(capsys.readouterr().out)
    assert result["sessions"] == 2
    assert result["partitions"] == 2 and result["reconciled"] == 4
    assert result["windows"] == {"1m@1s": 360, "10m@10s": 36, "1h@1m": 6}
    [published] = output.iterdir()
    manifest = json.loads((published / "manifest.json").read_bytes())
    assert manifest["version"] == 4
    assert manifest["trade_date_overrides"] == {"2021-11-25": "2021-11-26"}
    assert manifest["non_outright_rows"] == 1
    assert list(manifest["sessions"]) == ["2021-11-26", "2021-11-29"]
    first, _, _, later, _ = pilot_store.records["ts_event"].tolist()
    holiday = manifest["sessions"]["2021-11-26"]
    assert holiday["intervals"] == [[first, first + 2 * MINUTE], [later, later + 2 * MINUTE]]
    assert holiday["scheduled_seconds"] == 240
    assert manifest["sessions"]["2021-11-29"]["first_ordinal"] == 241
    partition = manifest["partitions"][0]
    assert partition["path"] == "2021-11-26/GCZ1.npy" and partition["volume"] == 15
    data = published / partition["path"]
    content = data.read_bytes()
    assert partition["sha256"] == hashlib.sha256(content).hexdigest()
    np.testing.assert_array_equal(np.load(data), pilot_store.records[[0, 2, 3]])

    bar_cli.main()
    assert json.loads(capsys.readouterr().out) == result
    assert data.read_bytes() == content
    damaged = content + b"unexpected"
    data.write_bytes(damaged)
    with pytest.raises(SystemExit) as error:
        bar_cli.main()
    assert error.value.code == 1
    assert "Existing partition set differs" in capsys.readouterr().err
    assert data.read_bytes() == damaged
    assert list(output.iterdir()) == [published]


@pytest.mark.parametrize("off_calendar", [False, True])
def test_pilot_failure_leaves_no_output(pilot_store, tmp_path, off_calendar):
    if off_calendar:
        pilot_store.records[2]["ts_event"] += MINUTE
        message = "Off-calendar observations"
    else:
        pilot_store.records = pilot_store.records[:0]
        message = "Incomplete partition build"
    output = tmp_path / "output"
    with pytest.raises(ValueError, match=message):
        session_pilot.build("2021-11", output)
    assert not list(output.iterdir())


def test_annual_pilot_publishes_and_checks_front_selection(pilot_store, tmp_path):
    output = tmp_path / "annual"
    result = session_pilot.build("2021", output)
    [published] = output.iterdir()
    manifest = json.loads((published / "manifest.json").read_bytes())
    rolls = published / "front-selection.json"
    content = rolls.read_bytes()
    assert manifest["front_selection_sha256"] == hashlib.sha256(content).hexdigest()
    rows = json.loads(content)["sessions"]
    assert [r["trade_date"] for r in rows] == ["2021-11-26", "2021-11-29"]
    assert rows[0]["reason"] == "no_prior_session"
    assert rows[1]["candidates"][0]["reason"] == "delivery_buffer"
    assert session_pilot.build("2021", output) == result

    rolls.write_bytes(content + b"unexpected")
    with pytest.raises(ValueError, match="Existing partition set differs"):
        session_pilot.build("2021", output)
    assert rolls.read_bytes() == content + b"unexpected"

    rolls.unlink()
    with pytest.raises(ValueError, match="Existing partition set differs"):
        session_pilot.build("2021", output)
    assert not rolls.exists()
    assert list(output.iterdir()) == [published]


def test_dated_edition_validates_observations_and_declared_predecessor(tmp_path, pilot_store):
    from backtest_runner.source_edition import validate_edition

    start = int(pilot_store.records[-1]["ts_event"])
    edition = dict(
        product="GC",
        tick_size_fixed=100_000_000,
        multiplier=100,
        source="test reference",
        calendar_source="fixture",
        known_at="2020-01-01",
        first_ordinal=241,
        sessions={"2021-11-29": [[start, start + 2 * MINUTE]]},
        previous_trade_date="2021-11-25",
        previous_close="2021-11-25T01:00Z",
        deliveries={},
        observed_delivery_months={"GCZ1": "2021-12-01"},
    )
    edition_path = tmp_path / "edition.json"

    def build():
        edition_path.write_text(json.dumps(edition))
        return session_pilot.build_edition(edition_path, tmp_path / "bounded")

    with pytest.raises(ValueError, match="inter-shard closure"):
        build()
    edition.update(previous_trade_date="2021-11-26", previous_close="2021-11-26T00:01Z")
    edition["observed_delivery_months"] = {}
    with pytest.raises(ValueError, match="Missing dated delivery identity"):
        build()
    edition.update(
        settlement="physical",
        deliveries={
            "GCZ1": dict(
                source="fixture",
                listed="2021-11-29",
                exclude_from="2021-11-30",
                last_trade="2021-12-29",
                delivery_month="2021-12-01",
            )
        },
    )
    with pytest.raises(ValueError, match="delivery deadline"):
        validate_edition(edition)
    edition["deliveries"]["GCZ1"]["first_notice"] = "2021-11-30"
    built = build()
    assert built["reconciled"] == 1
    pilot_store.records = pilot_store.records[:0]
    empty_path = tmp_path / "empty"
    empty = session_pilot.build_edition(edition_path, empty_path)
    assert empty["partitions"] == 1 and empty["reconciled"] == 0
