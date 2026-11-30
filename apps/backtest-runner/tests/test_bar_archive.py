import hashlib
import json
from datetime import date
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from backtest_runner import bar_archive
from backtest_runner.catalog import to_ns


def test_unsplit_job_inventory_and_digest(tmp_path):
    query = dict(
        dataset="GLBX.MDP3",
        schema="ohlcv-1s",
        stype_in="parent",
        symbols=["GC.FUT"],
        start=to_ns("2010-06-06"),
        end=to_ns("2026-11-30"),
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
    (tmp_path / "payload.ohlcv-1s.dbn.zst").write_bytes(b"oops")
    with pytest.raises(ValueError, match="Checksum mismatch"):
        bar_archive.jobs(tmp_path, verify=True)


def test_contract_reader_date_mapping_and_chunk_boundary(monkeypatch):
    day = date(2010, 6, 7)
    t = to_ns(str(day))
    dtype = [
        (key, "i8")
        for key in ("ts_event", "instrument_id", "open", "high", "low", "close", "volume")
    ]
    batch = np.array([(t, 2, 4, 5, 3, 4, 10), (t, 1, -4, -3, -5, -4, 300)], dtype=dtype)
    batches = [batch]
    store = SimpleNamespace(
        schema="ohlcv-1s",
        dataset="GLBX.MDP3",
        symbols=["GC.FUT"],
        start=pd.Timestamp("2010-06-06", tz="UTC"),
        end=pd.Timestamp("2010-06-09", tz="UTC"),
        mappings={"GCQ0": [dict(start_date=day, end_date=date(2010, 6, 8), symbol="1")]},
        to_ndarray=lambda count: iter(batches),
    )
    monkeypatch.setattr(bar_archive.db.DBNStore, "from_file", lambda path: store)
    job = dict(
        product="GC", file="test", job_id="test", start="2010-06-06", end_exclusive="2010-06-09"
    )
    [selected] = bar_archive.contract_day(job, "GCQ0", day)
    assert selected["volume"].tolist() == [300]
    batches.append(batch)
    with pytest.raises(ValueError, match="Invalid OHLCV"):
        list(bar_archive.contract_day(job, "GCQ0", day))
    with pytest.raises(ValueError, match="outright"):
        list(bar_archive.contract_day(job, "GCQ0-GCZ0", day))
