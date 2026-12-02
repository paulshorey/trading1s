import json
from datetime import date, timedelta

import numpy as np
import pytest
from backtest_runner import db, structure_archive, structure_store
from backtest_runner.feature_archive import fingerprint
from backtest_runner.gc_benchmark import GC_2021_SOURCE
from backtest_runner.session_pilot import digest
from strategy_core.decision_structure import COLUMNS


def test_sealed_manifest_read_is_compatible_with_earlier_builder(tmp_path, monkeypatch):
    contract = structure_archive.contract() | {"core": "1" * 64, "builder": "2" * 64}
    days = {}
    for offset in range(252):
        day = date(2021, 1, 1) + timedelta(days=offset)
        days[day.isoformat()] = dict(
            file=f"{day}.npz", rows=1, sha256="3" * 64, selected=None, reason="fixture"
        )
    days["2021-01-19"]["rows"] = 151_200  # The holiday trade date spans two sessions.
    bundle = {"contract": contract, "source": GC_2021_SOURCE, "days": days}

    def write():
        path = tmp_path / (fingerprint(bundle) + ".json")
        path.write_text(json.dumps(bundle))
        return path

    assert structure_archive.open_dataset(write()) == bundle

    def unexpected_connection():
        pytest.fail("Incompatible manifest reached the database")

    monkeypatch.setattr(db, "connect", unexpected_connection)
    original = contract["format"]
    contract["format"] = "unsupported"
    with pytest.raises(ValueError, match="Unsupported or modified structure dataset"):
        structure_store.load(write())
    contract["format"] = original
    days["2021-01-01"]["file"] = "../wrong.npz"
    with pytest.raises(ValueError, match="Unsupported or modified structure dataset"):
        structure_store.load(write())
    days["2021-01-01"]["file"] = "2021-01-01.npz"
    contract["columns"].reverse()
    with pytest.raises(ValueError, match="Unsupported or modified structure dataset"):
        structure_store.load(write())


def sample_day():
    data = dict(
        end_ns=np.array([100, 200]),
        slot_ordinal=np.array([1, 2]),
        instrument_id=np.array([12, -1]),
        observed=np.array([1, 0], bool),
        coverage_known=np.array([1, 0], bool),
        eligible=np.array([1, 0], bool),
    )
    data.update({k: np.array([1.0, np.nan]) for k in COLUMNS})
    data["middle_rsi_change_points"][0] = -6.75
    return data


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("fast_price_trend", 1.5),
        ("fast_price_trend", 40_000),
        ("fast_close_above_high", -1),
        ("middle_support_distance_atr", np.inf),
        ("instrument_id", -7),
        ("end_ns", 100),
    ],
)
def test_lossy_sql_encodings_are_rejected(column, value):
    data = sample_day()
    data[column][1] = value
    with pytest.raises(ValueError, match=column):
        structure_store.validate_values(data)


def test_nullable_features_registration_retry_and_corruption(database, tmp_path, monkeypatch):
    data = sample_day()
    path = tmp_path / "day.npz"
    np.savez(path, **data)
    entry = dict(
        file=path.name,
        sha256=digest(path),
        rows=2,
        selected={"symbol": "GCG1", "delivery": "2021-02-01", "instrument_id": 12},
        reason="fixture",
    )
    bundle = dict(contract={"product": "GC"}, days={"2021-01-04": entry})
    monkeypatch.setattr(structure_store, "open_dataset", lambda _: bundle)
    with db.connect(database) as conn:
        conn.autocommit = True
        db.migrate(conn)
        expected = dict(rows=2, days=1, dataset="sample")
        manifest = tmp_path / "sample.json"
        assert structure_store.store(conn, manifest) == expected
        assert structure_store.store(conn, manifest) == expected
        assert conn.execute(
            "select instrument_id,fast_price_trend,middle_rsi_change_points "
            "from research.structure_training order by end_ns"
        ).fetchall() == [(12, 1, -6.75), (None, None, None)]
        day_id, original_sha = conn.execute(
            "select id,copy_sha256 from research.structure_day"
        ).fetchone()
        original = path.read_bytes()
        path.write_bytes(b"bad local file")
        with pytest.raises(ValueError, match="day checksum mismatch"):
            structure_store.store(conn, manifest)
        assert conn.execute("select count(*) from research.structure_training").fetchone() == (2,)
        path.write_bytes(original)

        conn.execute("update research.structure_day set symbol='wrong'")
        with pytest.raises(ValueError, match="day metadata differs"):
            structure_store.store(conn, manifest)
        assert conn.execute("select count(*) from research.structure_training").fetchone() == (0,)
        conn.execute("update research.structure_day set symbol='GCG1'")
        assert structure_store.store(conn, manifest) == expected

        conn.execute("update research.structure_second set fast_price_trend=0 where end_ns=100")
        with pytest.raises(ValueError, match="read-back differs"):
            structure_store.store(conn, manifest)
        assert conn.execute("select count(*) from research.structure_training").fetchone() == (0,)
        changed_sha = structure_store.database_digest(conn, day_id)
        conn.execute("update research.structure_day set copy_sha256=%s", (changed_sha,))
        conn.execute("update research.structure_dataset set complete=true")
        with pytest.raises(ValueError, match="read-back differs"):
            structure_store.store(conn, manifest)
        assert conn.execute("select count(*) from research.structure_training").fetchone() == (0,)
        conn.execute("update research.structure_second set fast_price_trend=1 where end_ns=100")
        conn.execute("update research.structure_day set copy_sha256=%s", (original_sha,))
        assert structure_store.store(conn, manifest) == expected

        conn.execute("delete from research.structure_second")
        conn.execute("delete from research.structure_day")
        path.write_bytes(b"bad local file blocks repair")
        with pytest.raises(ValueError, match="day checksum mismatch"):
            structure_store.store(conn, manifest)
        complete = conn.execute("select complete from research.structure_dataset").fetchone()[0]
        assert complete is False
        path.write_bytes(original)
        assert structure_store.store(conn, manifest) == expected
