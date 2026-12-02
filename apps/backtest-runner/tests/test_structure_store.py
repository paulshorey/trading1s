import json

import numpy as np
import pytest
from backtest_runner import db, structure_store
from backtest_runner.feature_archive import fingerprint
from backtest_runner.session_pilot import digest
from strategy_core.decision_structure import COLUMNS


def test_incompatible_manifest_is_rejected_before_opening_database(tmp_path, monkeypatch):
    bundle = {"contract": {"format": "unsupported"}}
    path = tmp_path / (fingerprint(bundle) + ".json")
    path.write_text(json.dumps(bundle))

    def unexpected_connection():
        pytest.fail("Incompatible manifest reached the database")

    monkeypatch.setattr(db, "connect", unexpected_connection)
    with pytest.raises(ValueError, match="Unsupported or modified structure dataset"):
        structure_store.load(path)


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


def test_mid_load_readback_failure_rolls_back_only_the_failed_day(database, tmp_path, monkeypatch):
    days = {}
    for day in ("2021-01-04", "2021-01-05"):
        path = tmp_path / f"{day}.npz"
        np.savez(path, **sample_day())
        days[day] = dict(file=path.name, sha256=digest(path), rows=2, selected=None, reason="test")
    bundle = dict(contract={"product": "GC"}, days=days)
    monkeypatch.setattr(structure_store, "open_dataset", lambda _: bundle)
    manifest = tmp_path / "sample.json"
    database_digest = structure_store.database_digest

    def fail_second_day(conn, day_id):
        day = conn.execute(
            "SELECT trade_date FROM research.structure_day WHERE id=%s", (day_id,)
        ).fetchone()[0]
        if day.isoformat() == "2021-01-05":
            return "mismatched read-back"
        return database_digest(conn, day_id)

    with db.connect(database) as conn:
        conn.autocommit = True
        db.migrate(conn)
        with monkeypatch.context() as patch:
            patch.setattr(structure_store, "database_digest", fail_second_day)
            with pytest.raises(ValueError, match="read-back differs on 2021-01-05"):
                structure_store.store(conn, manifest)

        registered = conn.execute(
            "SELECT id,trade_date FROM research.structure_day ORDER BY trade_date"
        ).fetchall()
        assert [day.isoformat() for _, day in registered] == ["2021-01-04"]
        first_id = registered[0][0]
        assert conn.execute("SELECT day_id FROM research.structure_second").fetchall() == [
            (first_id,),
            (first_id,),
        ]
        assert conn.execute("SELECT count(*) FROM research.structure_training").fetchone() == (0,)

        assert structure_store.store(conn, manifest) == dict(dataset="sample", days=2, rows=4)
        published = conn.execute(
            "SELECT day_id,count(*) FROM research.structure_training "
            "GROUP BY day_id ORDER BY day_id"
        ).fetchall()
        assert published[0][0] == first_id
        assert [rows for _, rows in published] == [2, 2]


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
