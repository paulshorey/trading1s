import numpy as np
import pytest
from backtest_runner import db, structure_store
from backtest_runner.session_pilot import digest
from strategy_core.decision_structure import COLUMNS


def test_nullable_features_registration_retry_and_corruption(database, tmp_path, monkeypatch):
    data = {k: np.array([1.0, np.nan]) for k in COLUMNS}
    data.update(
        end_ns=np.array([100, 200]),
        slot_ordinal=np.array([1, 2]),
        instrument_id=np.array([12, -1]),
        observed=np.array([1, 0], bool),
        coverage_known=np.array([1, 0], bool),
        eligible=np.array([1, 0], bool),
    )
    data["middle_rsi_change_points"][0] = -6.75
    path = tmp_path / "day.npz"
    np.savez(path, **data)
    entry = dict(file=path.name, sha256=digest(path), rows=2, selected=None, reason="fixture")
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
        conn.execute("update research.structure_second set fast_price_trend=0 where end_ns=100")
        with pytest.raises(ValueError, match="read-back differs"):
            structure_store.store(conn, manifest)
