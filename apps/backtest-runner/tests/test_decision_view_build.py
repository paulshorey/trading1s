import json
from datetime import date
from types import SimpleNamespace

import numpy as np
import pytest
from backtest_runner import decision_view as view
from backtest_runner.databento_common import to_ns
from strategy_core.decision_view import HorizonFlag
from strategy_core.market import SECOND


def test_build_warms_incoming_delivery_and_separates_horizons(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    payload = source / "payload"
    payload.write_bytes(b"mapping fixture")
    dates = ["2021-01-04", "2021-01-05", "2021-01-06"]
    symbols = ["GCG1", "GCJ1"]
    deliveries = ["2021-02-01", "2021-04-01"]
    mapping = {
        s: [dict(start_date=date(2021, 1, 4), end_date=date(2021, 1, 7), symbol=str(i + 1))]
        for i, s in enumerate(symbols)
    }
    monkeypatch.setattr(view, "jobs", lambda: [dict(job_id="id", product="GC", file=str(payload))])
    monkeypatch.setattr(view, "open_job", lambda _: SimpleNamespace(mappings=mapping))
    sessions, parts, selections = {}, [], []
    dtype = [
        (k, "i8") for k in ("ts_event", "open", "high", "low", "close", "volume", "instrument_id")
    ]
    for i, day in enumerate(dates):
        start = to_ns(day)
        sessions[day] = dict(
            first_ordinal=1 + i * 3600,
            scheduled_seconds=3600,
            intervals=[[start, start + 3600 * SECOND]],
            utc_conditions={day: "available"},
        )
        choice = None
        if i:
            choice = dict(symbol=symbols[i - 1], delivery=deliveries[i - 1], instrument_id=i)
        selections.append(dict(trade_date=day, open_ns=start, selected=choice, reason="fixture"))
        for j, symbol in enumerate(symbols):
            price = 100 * (j + 1) + i
            records = np.array(
                [(start + k * SECOND, price, price, price, price, 1, j + 1) for k in (0, 3599)],
                dtype=dtype,
            )
            path = source / f"{day}-{symbol}.npy"
            np.save(path, records)
            parts.append(
                dict(
                    trade_date=day,
                    symbol=symbol,
                    delivery_month=deliveries[j],
                    path=path.name,
                    sha256=view.digest(path),
                )
            )
    front = source / "front-selection.json"
    front.write_text(json.dumps(dict(product="GC", sessions=selections)))
    manifest = dict(
        version=4,
        month="2021",
        front_selection_sha256=view.digest(front),
        sessions=sessions,
        partitions=parts,
        source_files={"payload": "sha256:" + view.digest(payload)},
        job_id="id",
    )
    (source / "manifest.json").write_text(json.dumps(manifest))
    output = tmp_path / "out"
    result = view.build_view(source, output)
    assert result["rows"] == 10800 and result["rolls"] == 1
    assert view.build_view(source, output) == result
    folder = output / "GC-2021-decisions"
    with np.load(folder / f"{dates[2]}.npz") as rolled:
        assert rolled["eligible"][0] and rolled["roll"][0]
        assert rolled["1h@1m"][0].tolist() == [201, 201, 201, 201, 2, 0]
        assert rolled["1h@1m_end_ns"][0] == to_ns(dates[1]) + 3600 * SECOND
        assert rolled["1m@1s"][0, 3] == 202
        assert not rolled["observed"][1] and rolled["coverage_known"][1]
    with np.load(folder / f"{dates[0]}.npz") as abstained:
        assert not abstained["eligible"].any() and (abstained["instrument_id"] == -1).all()
    masks = np.load(folder / f"{dates[1]}.horizons.npy")
    assert masks[-1, 0] & HorizonFlag.ROLL
    assert masks[-1, 0] & HorizonFlag.SESSION_CHANGE
    (folder / f"{dates[1]}.horizons.npy").write_bytes(b"damage")
    with pytest.raises(ValueError, match="Existing decision view differs"):
        view.build_view(source, output)
