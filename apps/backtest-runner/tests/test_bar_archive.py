import hashlib
import json
import sys
from datetime import date
from http.server import ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import numpy as np
import pandas as pd
import pytest
from backtest_runner import api_server, bar_archive, bar_cli
from backtest_runner.databento_common import DAY_NS, to_ns


def test_unsplit_job_inventory_and_digest(tmp_path):
    query = dict(
        dataset="GLBX.MDP3",
        schema="ohlcv-1s",
        stype_in="parent",
        symbols=["GC.FUT"],
        start=to_ns("2010-06-06") + 123,
        end=to_ns("2026-11-30") + 999,
    )
    files = {
        "payload.ohlcv-1s.dbn.zst": b"test",
        "condition.json": b'[{"date":"2010-06-07","condition":"degraded"}]',
        "metadata.json": json.dumps(dict(job_id="test", query=query)).encode(),
    }
    entries = []
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
        entries.append(
            dict(filename=name, size=len(data), hash="sha256:" + hashlib.sha256(data).hexdigest())
        )
    (tmp_path / "manifest.json").write_text(json.dumps(dict(job_id="test", files=entries)))
    [job] = bar_archive.jobs(tmp_path, verify=True)
    assert job["product"] == "GC" and job["condition_days"] == {"degraded": 1}
    assert to_ns(job["start"]) == query["start"]
    assert to_ns(job["end_exclusive"]) == query["end"]
    (tmp_path / "payload.ohlcv-1s.dbn.zst").write_bytes(b"oops")
    with pytest.raises(ValueError, match="Checksum mismatch"):
        bar_archive.jobs(tmp_path, verify=True)


@pytest.fixture
def contract_reader(monkeypatch):
    day = date(2010, 6, 7)
    t = to_ns(str(day))
    dtype = [
        (key, "i8")
        for key in ("ts_event", "instrument_id", "open", "high", "low", "close", "volume")
    ]
    store = SimpleNamespace(
        schema="ohlcv-1s",
        dataset="GLBX.MDP3",
        stype_in=bar_archive.db.SType.PARENT,
        stype_out=bar_archive.db.SType.INSTRUMENT_ID,
        symbols=["GC.FUT"],
        start=pd.Timestamp("2010-06-06T00:00:00.000000123Z"),
        end=pd.Timestamp("2010-06-09", tz="UTC"),
        mappings={"GCQ0": [dict(start_date=day, end_date=date(2010, 6, 8), symbol="1")]},
    )
    monkeypatch.setattr(bar_archive.db.DBNStore, "from_file", lambda path: store)
    job = dict(
        product="GC",
        file="test",
        job_id="test",
        start="2010-06-06 00:00:00.000000123+00:00",
        end_exclusive="2010-06-09",
    )
    return day, t, dtype, store, job


def test_contract_reader_dates_instrument_and_cutoff(contract_reader):
    day, t, dtype, store, job = contract_reader

    def batches(count):
        yield np.array(
            [(t - 10**9, 1, 4, 5, 3, 4, 10), (t, 2, 4, 5, 3, 4, 20), (t, 1, -4, -3, -5, -4, 300)],
            dtype=dtype,
        )
        yield np.array([(t + DAY_NS, 1, 4, 5, 3, 4, 40)], dtype=dtype)
        pytest.fail("Audit should stop after scanning through the next UTC boundary")

    store.to_ndarray = batches
    [selected] = bar_archive.contract_day(job, "GCQ0", day)
    assert selected["volume"].tolist() == [300]
    assert selected["close"].tolist() == [-4]
    with pytest.raises(ValueError, match="Invalid OHLCV"):
        batch = np.array([(t, 1, 4, 5, 3, 4, 10)], dtype=dtype)
        store.to_ndarray = lambda count: iter((batch, batch))
        list(bar_archive.contract_day(job, "GCQ0", day))


def test_contract_reader_rejects_mismatched_header_mapping_and_range(contract_reader):
    day, _, _, store, job = contract_reader
    with pytest.raises(ValueError, match="outright"):
        list(bar_archive.contract_day(job, "GCQ0-GCZ0", day))
    with pytest.raises(ValueError, match="outside the complete UTC days"):
        list(bar_archive.contract_day(job, "GCQ0", date(2010, 6, 6)))
    with pytest.raises(ValueError, match="No mapping"):
        list(bar_archive.contract_day(job, "GCQ0", date(2010, 6, 8)))
    store.start = pd.Timestamp("2010-06-06", tz="UTC")
    with pytest.raises(ValueError, match="DBN header disagrees"):
        list(bar_archive.contract_day(job, "GCQ0", day))


@pytest.mark.parametrize("split", [False, True])
def test_contract_reader_rejects_out_of_order_parent_records(contract_reader, split):
    day, t, dtype, store, job = contract_reader
    rows = np.array([(t + 10**9, 2, 4, 5, 3, 4, 10), (t, 1, 4, 5, 3, 4, 10)], dtype=dtype)
    store.to_ndarray = lambda count: iter((rows[:1], rows[1:]) if split else (rows,))
    with pytest.raises(ValueError, match="Out-of-order OHLCV timestamps"):
        list(bar_archive.contract_day(job, "GCQ0", day))


@pytest.mark.parametrize("condition", [None, "missing", "pending", "degraded"])
def test_audit_day_respects_dataset_condition(tmp_path, monkeypatch, capsys, condition):
    day = "2010-06-07"
    job = dict(
        product="GC",
        file=str(tmp_path / "file"),
        job_id="job",
        start=day,
        end_exclusive="2010-06-08",
    )
    (tmp_path / "condition.json").write_text(
        json.dumps([dict(date=day, condition=condition)] if condition else [])
    )
    monkeypatch.setattr(sys, "argv", ["research", "audit-day", "GC", "GCQ0", day])
    monkeypatch.setattr(bar_cli, "jobs", lambda: [job])
    if condition == "degraded":
        monkeypatch.setattr(bar_cli, "contract_day", lambda *args: iter(()))
        bar_cli.main()
        result = json.loads(capsys.readouterr().out)
        assert result["dataset_condition"] == condition and result["observed_seconds"] == 0
    else:
        with pytest.raises(SystemExit) as error:
            bar_cli.main()
        assert error.value.code == 1
        assert (
            f"Dataset condition for {day} in job: {condition or 'unknown'}"
            in capsys.readouterr().err
        )


@pytest.mark.parametrize("matches", [0, 2])
def test_audit_day_requires_exactly_one_full_day_job(monkeypatch, capsys, matches):
    day = "2010-06-07"
    job = dict(product="GC", start=day, end_exclusive="2010-06-08")
    partial = job | {"end_exclusive": "2010-06-07T12:00:00Z"}
    monkeypatch.setattr(sys, "argv", ["research", "audit-day", "GC", "GCQ0", day])
    monkeypatch.setattr(bar_cli, "jobs", lambda: [partial, *([job] * matches)])
    with pytest.raises(SystemExit) as error:
        bar_cli.main()
    assert error.value.code == 1
    assert f"Expected one job covering the full UTC day {day} for GC, found {matches}" in (
        capsys.readouterr().err
    )


def test_bar_api_closes_legacy_run_routes(monkeypatch):
    monkeypatch.setattr(api_server, "jobs", lambda: [{"product": "GC"}])
    with ThreadingHTTPServer(("127.0.0.1", 0), bar_cli.BarHandler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        api = f"http://127.0.0.1:{server.server_port}/api"
        try:
            with urlopen(f"{api}/health", timeout=5) as response:
                assert json.load(response) == {"status": "ok", "schema": "ohlcv-1s"}
            with urlopen(f"{api}/catalog", timeout=5) as response:
                assert json.load(response) == [{"product": "GC"}]
            for method in ("GET", "POST"):
                with pytest.raises(HTTPError) as error:
                    urlopen(Request(f"{api}/runs", method=method), timeout=5)
                assert error.value.code == 404
        finally:
            server.shutdown()
            thread.join()
