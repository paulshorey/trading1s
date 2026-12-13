"""Tests for Parquet float32/int64 storage, periodic checkpoints, O(1) warmup, and pruning."""

from __future__ import annotations

import json
import shutil
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from backtest_runner import (
    bar_cli,
    prune_data,
    second_archive,
    second_data,
    second_fit,
    second_inspect,
    second_study,
)
from strategy_core import second_features as core
from strategy_core.market import PX, SECOND


def _make_synthetic_multiday_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    days: tuple[str, ...] = ("2021-11-29", "2021-11-30", "2021-12-01", "2021-12-02"),
    n_seconds: int = 4200,
    symbol: str = "GCG2",
    delivery: str = "2022-02-01",
    instrument_id: int = 4201,
    tag: str = "src",
):
    """Install a synthetic multi-day GC source with realistic oscillating prices."""
    source_dir = tmp_path / tag
    source_dir.mkdir(parents=True, exist_ok=True)
    (source_dir / "manifest.json").write_text(json.dumps({"synthetic": tag, "days": list(days)}))

    raw_by_day: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    sessions = {}
    front_sessions = []
    parts = {}
    first_ordinal = 1
    rng = np.random.default_rng(20260412)

    for day_idx, day in enumerate(days):
        base_s = int(datetime.fromisoformat(f"{day}T14:00:00+00:00").timestamp())
        t = np.arange(n_seconds, dtype=np.float64) + day_idx * n_seconds
        noise = rng.integers(-3, 4, size=n_seconds) * (PX // 10)
        wave = np.rint(1800 * PX + (12 * PX) * np.sin(t / 47.0) + (4 * PX) * np.cos(t / 211.0))
        close = (wave + noise).astype(np.int64)
        open_px = np.r_[close[:1], close[:-1]]
        high = np.maximum(open_px, close) + 2 * (PX // 10)
        low = np.minimum(open_px, close) - 2 * (PX // 10)
        volume = rng.integers(1, 25, size=n_seconds, dtype=np.int64)
        flags = np.zeros(n_seconds, dtype=np.int64)
        raw = np.column_stack((open_px, high, low, close, volume, flags))
        ids = np.full(n_seconds, instrument_id, dtype=np.int64)
        raw_by_day[day] = (raw, ids)

        utc_day = datetime.fromtimestamp(base_s, tz=UTC).date().isoformat()
        sessions[day] = {
            "intervals": [[base_s * SECOND, (base_s + n_seconds) * SECOND]],
            "scheduled_seconds": n_seconds,
            "first_ordinal": first_ordinal,
            "utc_conditions": {utc_day: "available"},
        }
        first_ordinal += n_seconds

        part = {
            "trade_date": day,
            "symbol": symbol,
            "delivery_month": delivery,
            "volume": int(volume.sum()),
        }
        parts[(day, symbol)] = part
        candidate = {
            "symbol": symbol,
            "delivery": delivery,
            "reason": "eligible",
            "prior_volume": int(volume.sum()),
            "opening_instrument_id": instrument_id,
        }
        front_sessions.append(
            {
                "trade_date": day,
                "reason": "retain" if day_idx else "initialize",
                "candidates": [candidate],
                "selected": candidate,
            }
        )

    manifest = {"sessions": sessions}
    front = {
        "product": "GC",
        "delivery_evidence": {delivery: True},
        "sessions": front_sessions,
    }
    mappings = {
        symbol: [
            {
                "start_date": date(2020, 1, 1),
                "end_date": date(2024, 1, 1),
                "symbol": str(instrument_id),
            }
        ]
    }
    read_calls: list[str] = []

    def fake_verified_source(_src):
        return manifest, front, parts, mappings

    def fake_native_seconds(_src, part, _sym, _ends, _cond, _map):
        day = part["trade_date"]
        read_calls.append(day)
        raw, ids = raw_by_day[day]
        return raw.copy(), ids.copy()

    monkeypatch.setattr(second_archive, "verified_source", fake_verified_source)
    monkeypatch.setattr(second_archive, "checked_segments", lambda _p, _s: None)
    monkeypatch.setattr(second_archive, "native_seconds", fake_native_seconds)
    return source_dir, raw_by_day, read_calls


def test_parquet_vs_npz_equivalence_footprint_and_column_projection(tmp_path, monkeypatch):
    days = ("2021-11-29", "2021-11-30", "2021-12-01")
    source_dir, _, _ = _make_synthetic_multiday_source(
        tmp_path, monkeypatch, days=days, n_seconds=4600
    )
    dest = tmp_path / "seconds"

    npz_manifest_path = second_archive.build(
        [source_dir], destination=dest, storage="npz", checkpoint_mode="all"
    )
    pq_manifest_path = second_archive.build(
        [source_dir], destination=dest, storage="parquet", checkpoint_mode="all"
    )

    npz_manifest = json.loads(npz_manifest_path.read_text())
    pq_manifest = json.loads(pq_manifest_path.read_text())
    npz_pin = npz_manifest_path.stem
    pq_pin = pq_manifest_path.stem
    assert npz_pin != pq_pin

    npz_bytes = 0
    pq_bytes = 0
    feature_names = sorted(core.inventory())

    for day in days:
        npz_meta = npz_manifest["days"][day]
        pq_meta = pq_manifest["days"][day]
        # Partition keys never collide between NPZ and Parquet builds.
        assert npz_meta["id"] != pq_meta["id"]
        assert npz_meta["rows_format"] == "npz"
        assert pq_meta["rows_format"] == "parquet"
        assert npz_meta["warmup_counts"] == pq_meta["warmup_counts"]

        npz_path = dest / "GC" / npz_meta["id"] / "rows.npz"
        pq_path = dest / "GC" / pq_meta["id"] / "rows.parquet"
        assert npz_path.is_file()
        assert pq_path.is_file()
        npz_bytes += npz_path.stat().st_size
        pq_bytes += pq_path.stat().st_size

        # Verify Parquet schema types and Zstd compression.
        schema = pq.read_schema(pq_path)
        for mat_col in ("raw", "candle_1m", "candle_1h"):
            for j in range(6):
                assert schema.field(f"{mat_col}_{j}").type == pa.int64()
        assert schema.field("instrument_id").type == pa.int64()
        for feat in feature_names:
            assert schema.field(feat).type == pa.float32()
        pq_file = pq.ParquetFile(pq_path)
        assert pq_file.metadata.row_group(0).column(0).compression == "ZSTD"

        # Compare exact int64 arrays and float32-tolerant features via second_data.columns.
        all_names = ["raw", "instrument_id", "candle_1m", "candle_1h", *feature_names]
        npz_cols = second_data.columns(dest, "GC", npz_meta, all_names)
        pq_cols = second_data.columns(dest, "GC", pq_meta, all_names)

        for exact_key in ("raw", "instrument_id", "candle_1m", "candle_1h"):
            assert pq_cols[exact_key].dtype == np.int64
            assert pq_cols[exact_key].shape == npz_cols[exact_key].shape
            np.testing.assert_array_equal(pq_cols[exact_key], npz_cols[exact_key])

        for feat in feature_names:
            assert pq_cols[feat].dtype == np.float64
            assert npz_cols[feat].dtype == np.float64
            np.testing.assert_array_equal(np.isnan(pq_cols[feat]), np.isnan(npz_cols[feat]))
            np.testing.assert_allclose(
                pq_cols[feat],
                npz_cols[feat],
                rtol=1e-5,
                atol=1e-6,
                equal_nan=True,
                err_msg=f"{day}:{feat}",
            )

    # Parquet float32 + Zstd must be materially smaller than NPZ float64.
    assert pq_bytes < npz_bytes

    # Verify exact column projection on Parquet reads.
    real_read_table = pq.read_table
    projected_calls: list[list[str] | None] = []

    def spy_read_table(path, columns=None, **kwargs):
        projected_calls.append(list(columns) if columns is not None else None)
        return real_read_table(path, columns=columns, **kwargs)

    monkeypatch.setattr(pq, "read_table", spy_read_table)
    sub = second_data.columns(dest, "GC", pq_manifest["days"][days[-1]], ["raw", "rsi_15"])
    assert projected_calls == [["raw_0", "raw_1", "raw_2", "raw_3", "raw_4", "raw_5", "rsi_15"]]
    assert set(sub) == {"raw", "rsi_15"}
    assert sub["raw"].dtype == np.int64 and sub["raw"].shape == (4600, 6)
    assert sub["rsi_15"].dtype == np.float64 and sub["rsi_15"].shape == (4600,)
    monkeypatch.setattr(pq, "read_table", real_read_table)

    # Downstream consumers (Dataset.day, window, inspect, study, fit) read Parquet seamlessly.
    pq_ds = second_data.Dataset(dest, "GC", {"GC": pq_pin})
    rec = pq_ds.day(days[-1], ["rsi_15", "mom_60"])
    assert rec.raw.dtype == np.int64
    assert rec.values["rsi_15"].dtype == np.float64
    seg_lo, seg_hi = pq_manifest["days"][days[-1]]["segments"][0]
    for candle_mode in ("display", "1m", "1h"):
        win = pq_ds.window(seg_lo // SECOND, seg_hi // SECOND, 60, ["rsi_15"], candle=candle_mode)
        assert len(win["blocks"]) == 1
        assert len(win["blocks"][0]["ohlc"]) > 0

    inspected = second_inspect.inspect_window(
        dest, "GC", seg_lo // SECOND, (seg_lo // SECOND) + 600, ["rsi_15"], pins={"GC": pq_pin}
    )
    assert inspected["meta"]["product"] == "GC"

    spec_path = tmp_path / "study_spec.json"
    spec_path.write_text(
        json.dumps(
            dict(
                product="GC",
                pins={"GC": pq_pin},
                condition="rsi_1 > 0",
                inputs=["rsi_1", "mom_5"],
                start=days[0],
                end=days[-1],
                horizon_seconds=60,
                sample_seconds=60,
                round_trip_ticks=1,
            )
        )
    )
    study_summary = second_study.run(dest, spec_path, tmp_path / "runs", replay=False)
    assert json.loads(study_summary.read_text())["counts"]["examples"] > 0
    fit_summary = second_fit.run(
        dest, spec_path, tmp_path / "fits", test_start=date.fromisoformat(days[-1])
    )
    fit_data = json.loads(fit_summary.read_text())
    assert fit_data["algorithm"] == "standardized ridge"
    assert fit_data["train_examples"] > 0 and fit_data["test_examples"] > 0
    assert len(fit_data["model"]["coefficients"]) == 2

    # Tampering with rows.parquet fails checksum verification.
    pq_rows = dest / "GC" / pq_manifest["days"][days[0]]["id"] / "rows.parquet"
    valid_bytes = pq_rows.read_bytes()
    pq_rows.write_bytes(b"corrupt")
    second_data._verified.cache_clear()
    with pytest.raises(ValueError, match="Modified decision rows"):
        second_data.columns(dest, "GC", pq_manifest["days"][days[0]], ["raw"])
    pq_rows.write_bytes(valid_bytes)
    second_data._verified.cache_clear()


@pytest.mark.parametrize("storage", ("parquet", "npz"))
def test_periodic_checkpoints_month_end_resume_and_walkback_parity(tmp_path, monkeypatch, storage):
    # Spans November -> December month-end boundary (2021-11-30 -> 2021-12-01).
    days = ("2021-11-29", "2021-11-30", "2021-12-01", "2021-12-02")
    source_dir, _, read_calls = _make_synthetic_multiday_source(
        tmp_path, monkeypatch, days=days, n_seconds=900, tag=f"src_{storage}"
    )

    # 1. Uninterrupted build in periodic mode.
    dest_full = tmp_path / f"full_{storage}"
    full_path = second_archive.build(
        [source_dir], destination=dest_full, storage=storage, checkpoint_mode="periodic"
    )
    full = json.loads(full_path.read_text())

    # Intermediate days omit state.npz; month-end (11-30) and final day (12-02) write it.
    assert full["days"]["2021-11-29"]["state_sha"] is None
    assert not (dest_full / "GC" / full["days"]["2021-11-29"]["id"] / "state.npz").exists()
    assert isinstance(full["days"]["2021-11-30"]["state_sha"], str)
    assert (dest_full / "GC" / full["days"]["2021-11-30"]["id"] / "state.npz").is_file()
    assert full["days"]["2021-12-01"]["state_sha"] is None
    assert not (dest_full / "GC" / full["days"]["2021-12-01"]["id"] / "state.npz").exists()
    assert isinstance(full["days"]["2021-12-02"]["state_sha"], str)
    assert (dest_full / "GC" / full["days"]["2021-12-02"]["id"] / "state.npz").is_file()

    # Compact warmup_counts track completed daily bars and volumes per warmed delivery.
    for idx, day in enumerate(days, start=1):
        assert full["days"][day]["warmup_counts"] == {
            "2022-02-01": {"daily_bars": idx, "volumes": idx}
        }

    # 2. Resumed build: --through day 1, then resume through day 4.
    dest_resumed = tmp_path / f"resumed_{storage}"
    step1_path = second_archive.build(
        [source_dir],
        destination=dest_resumed,
        through="2021-11-29",
        storage=storage,
        checkpoint_mode="periodic",
    )
    step1 = json.loads(step1_path.read_text())
    # Day 1 was the final day of step 1, so it wrote state.npz for clean resume.
    assert isinstance(step1["days"]["2021-11-29"]["state_sha"], str)
    assert (dest_resumed / "GC" / step1["days"]["2021-11-29"]["id"] / "state.npz").is_file()

    read_calls.clear()
    step2_path = second_archive.build(
        [source_dir],
        destination=dest_resumed,
        through="2021-12-02",
        storage=storage,
        checkpoint_mode="periodic",
    )
    resumed = json.loads(step2_path.read_text())
    # Day 1 materialized its checkpoint-free partition and restored from its sibling checkpoint
    # with zero re-reads of day 1 bars.
    assert read_calls == ["2021-11-30", "2021-12-01", "2021-12-02"]
    # Clean and resumed publications match completely, including every state_sha and revision pin.
    assert step2_path.stem == full_path.stem
    assert resumed == full
    # Earlier step1 pin remains readable after extending.
    prior_rec = second_data.Dataset(dest_resumed, "GC", {"GC": step1_path.stem}).day(
        "2021-11-29", ["rsi_15"]
    )
    assert len(prior_rec.raw) == 900

    # 3. Repeated day-by-day incremental extensions converge to the identical manifest & pin.
    dest_inc = tmp_path / f"incremental_{storage}"
    inc_pins = []
    for day in days:
        read_calls.clear()
        inc_path = second_archive.build(
            [source_dir],
            destination=dest_inc,
            through=day,
            storage=storage,
            checkpoint_mode="periodic",
        )
        assert read_calls == [day]
        inc_manifest = json.loads(inc_path.read_text())
        assert isinstance(inc_manifest["days"][day]["state_sha"], str)
        assert (dest_inc / "GC" / inc_manifest["days"][day]["id"] / "state.npz").is_file()
        inc_pins.append((day, inc_path.stem))
    assert inc_pins[-1][1] == full_path.stem
    assert json.loads((dest_inc / "GC" / f"{inc_pins[-1][1]}.json").read_text()) == full
    for day, pin in inc_pins:
        assert len(second_data.Dataset(dest_inc, "GC", {"GC": pin}).day(day, ["rsi_15"]).raw) == 900

    # 4. Walk-back replay when latest cached day (2021-12-01) has state_sha=None:
    #    Delete day 4's partition so day 1..3 hit cache and day 4 must walk back to 2021-11-30.
    day4_dir = dest_full / "GC" / full["days"]["2021-12-02"]["id"]
    shutil.rmtree(day4_dir)
    read_calls.clear()
    rebuilt_path = second_archive.build(
        [source_dir], destination=dest_full, storage=storage, checkpoint_mode="periodic"
    )
    rebuilt = json.loads(rebuilt_path.read_text())
    # Restored from 2021-11-30 checkpoint, replayed ONLY 2021-12-01, then built 2021-12-02.
    assert read_calls == ["2021-12-01", "2021-12-02"]
    assert rebuilt_path.stem == full_path.stem
    assert rebuilt == full

    # 5. Walk-back to empty streams when no earlier cached day has state.npz:
    #    Remove days 2..4 (leaving only day 1 with state_sha=None) and rebuild.
    for day in days[1:]:
        shutil.rmtree(dest_full / "GC" / full["days"][day]["id"])
    read_calls.clear()
    rebuilt_from_zero = json.loads(
        second_archive.build(
            [source_dir], destination=dest_full, storage=storage, checkpoint_mode="periodic"
        ).read_text()
    )
    assert read_calls == list(days)
    assert rebuilt_from_zero == full

    # 6. Shortening an existing build to an intermediate date produces a verified final checkpoint,
    #    preserves the earlier full pin, and recovers cleanly if checkpoint publication fails once.
    clean_cutoff_path = second_archive.build(
        [source_dir],
        destination=tmp_path / f"clean_cutoff_{storage}",
        through="2021-12-01",
        storage=storage,
        checkpoint_mode="periodic",
    )
    clean_cutoff = json.loads(clean_cutoff_path.read_text())

    # Simulate a write failure while producing the newly required 2021-12-01 checkpoint.
    current_before = (dest_full / "GC" / "current").read_text()
    real_savez = second_archive.np.savez_compressed

    def fail_on_state(file, *args, **kwargs):
        if Path(file).name == "state.npz":
            raise OSError("simulated checkpoint write failure")
        return real_savez(file, *args, **kwargs)

    monkeypatch.setattr(second_archive.np, "savez_compressed", fail_on_state)
    with pytest.raises(OSError, match="simulated checkpoint write failure"):
        second_archive.build(
            [source_dir],
            destination=dest_full,
            through="2021-12-01",
            storage=storage,
            checkpoint_mode="periodic",
        )
    assert (dest_full / "GC" / "current").read_text() == current_before
    monkeypatch.setattr(second_archive.np, "savez_compressed", real_savez)

    # Retry succeeds, writes verified state.npz for 2021-12-01, matches clean build bit-for-bit.
    read_calls.clear()
    cutoff_path = second_archive.build(
        [source_dir],
        destination=dest_full,
        through="2021-12-01",
        storage=storage,
        checkpoint_mode="periodic",
    )
    cutoff_manifest = json.loads(cutoff_path.read_text())
    assert read_calls == ["2021-12-01"]
    assert list(cutoff_manifest["days"]) == ["2021-11-29", "2021-11-30", "2021-12-01"]
    assert isinstance(cutoff_manifest["days"]["2021-12-01"]["state_sha"], str)
    cutoff_state = dest_full / "GC" / cutoff_manifest["days"]["2021-12-01"]["id"] / "state.npz"
    assert cutoff_state.is_file()
    assert second_archive.digest(cutoff_state) == cutoff_manifest["days"]["2021-12-01"]["state_sha"]
    assert cutoff_path.stem == clean_cutoff_path.stem
    assert cutoff_manifest == clean_cutoff
    # Previously published full pin remains readable after shortening.
    assert (
        len(
            second_data.Dataset(dest_full, "GC", {"GC": full_path.stem})
            .day("2021-12-02", ["rsi_15"])
            .raw
        )
        == 900
    )

    # 7. Stray state.npz on a state_sha=None cached day fails closed.
    stray = dest_full / "GC" / full["days"]["2021-12-01"]["id"] / "state.npz"
    stray.write_bytes(b"stray")
    with pytest.raises(ValueError, match="Corrupt decision partition"):
        second_archive.build(
            [source_dir], destination=dest_full, storage=storage, checkpoint_mode="periodic"
        )
    stray.unlink()

    # 8. Malformed cached warmup_counts fails closed instead of being republished.
    day1_json = dest_full / "GC" / full["days"]["2021-11-29"]["id"] / "day.json"
    orig_day1_text = day1_json.read_text()
    corrupt_meta = json.loads(orig_day1_text)
    corrupt_meta["warmup_counts"] = {}
    day1_json.write_text(json.dumps(corrupt_meta))
    with pytest.raises(ValueError, match="Corrupt decision partition"):
        second_archive.build(
            [source_dir], destination=dest_full, storage=storage, checkpoint_mode="periodic"
        )
    day1_json.write_text(orig_day1_text)

    # 9. Retrying a failed extension after sibling materialization rediscovers the sibling
    #    checkpoint in O(1) without replaying prior sessions.
    dest_retry = tmp_path / f"retry_ext_{storage}"
    prefix_path = second_archive.build(
        [source_dir],
        destination=dest_retry,
        through="2021-12-01",
        storage=storage,
        checkpoint_mode="periodic",
    )
    prefix_manifest = json.loads(prefix_path.read_text())
    prefix_day3_state_id = prefix_manifest["days"]["2021-12-01"]["id"]
    full_day3_nostate_id = full["days"]["2021-12-01"]["id"]
    assert prefix_day3_state_id != full_day3_nostate_id
    current_before_ext = (dest_retry / "GC" / "current").read_text()

    monkeypatch.setattr(second_archive.np, "savez_compressed", fail_on_state)
    with pytest.raises(OSError, match="simulated checkpoint write failure"):
        second_archive.build(
            [source_dir],
            destination=dest_retry,
            through="2021-12-02",
            storage=storage,
            checkpoint_mode="periodic",
        )
    monkeypatch.setattr(second_archive.np, "savez_compressed", real_savez)

    # Prior publication stays current and readable; both physical variants of 2021-12-01 exist.
    assert (dest_retry / "GC" / "current").read_text() == current_before_ext
    assert (dest_retry / "GC" / prefix_day3_state_id / "state.npz").is_file()
    assert (dest_retry / "GC" / full_day3_nostate_id / "day.json").is_file()
    assert not (dest_retry / "GC" / full_day3_nostate_id / "state.npz").exists()
    assert (
        len(
            second_data.Dataset(dest_retry, "GC", {"GC": prefix_path.stem})
            .day("2021-12-01", ["rsi_15"])
            .raw
        )
        == 900
    )

    # Retry reads ONLY the newly appended 2021-12-02 session and converges to full bit-for-bit.
    read_calls.clear()
    retried_path = second_archive.build(
        [source_dir],
        destination=dest_retry,
        through="2021-12-02",
        storage=storage,
        checkpoint_mode="periodic",
    )
    assert read_calls == ["2021-12-02"]
    assert retried_path.stem == full_path.stem
    assert json.loads(retried_path.read_text()) == full


def test_periodic_checkpoints_year_end_transition(tmp_path, monkeypatch):
    days = ("2021-12-30", "2021-12-31", "2022-01-03")
    source_dir, _, _ = _make_synthetic_multiday_source(
        tmp_path, monkeypatch, days=days, n_seconds=300
    )
    dest = tmp_path / "year_end"
    built = json.loads(
        second_archive.build(
            [source_dir], destination=dest, storage="parquet", checkpoint_mode="periodic"
        ).read_text()
    )
    assert built["days"]["2021-12-30"]["state_sha"] is None
    assert isinstance(built["days"]["2021-12-31"]["state_sha"], str)
    assert (dest / "GC" / built["days"]["2021-12-31"]["id"] / "state.npz").is_file()
    assert isinstance(built["days"]["2022-01-03"]["state_sha"], str)
    assert (dest / "GC" / built["days"]["2022-01-03"]["id"] / "state.npz").is_file()


def test_session_warmup_o1_without_state_npz_and_legacy_fallback(tmp_path, monkeypatch):
    days = ("2021-11-29", "2021-11-30", "2021-12-01", "2021-12-02")
    source_dir, _, _ = _make_synthetic_multiday_source(
        tmp_path, monkeypatch, days=days, n_seconds=300
    )
    dest = tmp_path / "seconds"
    manifest_path = second_archive.build(
        [source_dir], destination=dest, storage="parquet", checkpoint_mode="periodic"
    )
    pin = manifest_path.stem
    ds = second_data.Dataset(dest, "GC", {"GC": pin})

    # Verify day 1 and day 3 truly have NO state.npz on disk.
    assert not (dest / "GC" / ds.spec["days"]["2021-11-29"]["id"] / "state.npz").exists()
    assert not (dest / "GC" / ds.spec["days"]["2021-12-01"]["id"] / "state.npz").exists()

    # Fail if np.load is ever called during O(1) session_warmup!
    def forbid_np_load(*_args, **_kwargs):
        raise AssertionError("session_warmup must not load state.npz when warmup_counts exists")

    monkeypatch.setattr(np, "load", forbid_np_load)
    assert (
        ds.session_warmup("2021-11-29", ["mom_d5", "volume_prior_20"])["mom_d5"]["available"] == 0
    )
    w2 = ds.session_warmup("2021-11-30", ["mom_d5", "volume_prior_20"])
    assert w2["mom_d5"]["available"] == 1 and w2["volume_prior_20"]["available"] == 1
    w3 = ds.session_warmup("2021-12-01", ["mom_d5", "volume_prior_20"])
    assert w3["mom_d5"]["available"] == 2 and w3["volume_prior_20"]["available"] == 2
    w4 = ds.session_warmup("2021-12-02", ["mom_d5", "volume_prior_20"])
    assert w4["mom_d5"]["available"] == 3 and w4["volume_prior_20"]["available"] == 3

    # Missing both warmup_counts and state_sha fails closed.
    broken = second_data.Dataset.__new__(second_data.Dataset)
    broken.root, broken.product = dest, "GC"
    broken.spec = dict(
        edition=second_data.calendar_edition(),
        days={
            "2021-11-29": dict(
                id="d1", tick=1, delivery="2022-02-01", warmed=["2022-02-01"], state_sha=None
            ),
            "2021-11-30": dict(id="d2", tick=1, delivery="2022-02-01"),
        },
    )
    with pytest.raises(ValueError, match="Missing warmup counts and state checkpoint"):
        broken.session_warmup("2021-11-30", ["mom_d5"])


def test_prune_data_verifies_parquet_and_periodic_checkpoint_duplicates(tmp_path, monkeypatch):
    days = ("2021-11-29", "2021-11-30", "2021-12-01", "2021-12-02")
    source_dir, _, _ = _make_synthetic_multiday_source(
        tmp_path, monkeypatch, days=days, n_seconds=300
    )
    root = tmp_path / "research"
    active_seconds = root / "seconds"
    manifest_path = second_archive.build(
        [source_dir], destination=active_seconds, storage="parquet", checkpoint_mode="periodic"
    )
    built = json.loads(manifest_path.read_text())

    dup = root / "seconds-951a835"
    shutil.copytree(active_seconds, dup)

    # Dry-run discovers the verified Parquet + periodic-checkpoint duplicate.
    dry = prune_data.prune_research_data(root)
    assert dry["candidate_count"] == 1
    assert dry["candidates"][0]["relative_path"] == "seconds-951a835"

    # Corrupting rows.parquet in active preserves the duplicate.
    day1_id = built["days"]["2021-11-29"]["id"]
    active_rows = active_seconds / "GC" / day1_id / "rows.parquet"
    valid_rows = active_rows.read_bytes()
    active_rows.write_bytes(b"corrupt")
    assert prune_data.prune_research_data(root, apply=True)["deleted_count"] == 0
    assert dup.exists()
    active_rows.write_bytes(valid_rows)

    # Corrupting rows.parquet in duplicate preserves the duplicate.
    dup_rows = dup / "GC" / day1_id / "rows.parquet"
    dup_rows.write_bytes(b"corrupt")
    assert prune_data.prune_research_data(root, apply=True)["deleted_count"] == 0
    assert dup.exists()
    dup_rows.write_bytes(valid_rows)

    # Stray state.npz inside an intermediate state_sha=None duplicate partition preserves it.
    stray_state = dup / "GC" / day1_id / "state.npz"
    stray_state.write_bytes(b"stray")
    assert prune_data.prune_research_data(root)["candidate_count"] == 0
    assert prune_data.prune_research_data(root, apply=True)["deleted_count"] == 0
    assert dup.exists()
    stray_state.unlink()

    # Stray state.npz inside an intermediate state_sha=None active partition also fails closed.
    active_stray = active_seconds / "GC" / day1_id / "state.npz"
    active_stray.write_bytes(b"stray")
    assert prune_data.prune_research_data(root)["candidate_count"] == 0
    assert prune_data.prune_research_data(root, apply=True)["deleted_count"] == 0
    assert dup.exists()
    active_stray.unlink()

    # Restored verified Parquet + periodic-checkpoint duplicate is pruned cleanly.
    applied = prune_data.prune_research_data(root, apply=True)
    assert applied["deleted_count"] == 1
    assert applied["deleted"] == ["seconds-951a835"]
    assert not dup.exists()
    assert active_seconds.exists()


def test_cli_seconds_storage_and_checkpoint_mode_flags(tmp_path, monkeypatch, capsys):
    src = tmp_path / "src"
    src.mkdir()
    out = tmp_path / "out"
    seen = []

    def fake_build(sources, destination, through, *, storage="npz", checkpoint_mode="all"):
        seen.append((sources, destination, through, storage, checkpoint_mode))
        return out / "GC" / "rev.json"

    monkeypatch.setattr(second_archive, "build", fake_build)

    # Defaults remain npz + all.
    monkeypatch.setattr(sys, "argv", ["research", "seconds", str(src), "--output", str(out)])
    bar_cli.main()
    assert capsys.readouterr().out.strip() == str(out / "GC" / "rev.json")
    assert seen[-1] == ([src], out, None, "npz", "all")

    # Explicit parquet + periodic flags are passed through.
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "research",
            "seconds",
            str(src),
            "--output",
            str(out),
            "--through",
            "2021-11-30",
            "--storage",
            "parquet",
            "--checkpoint-mode",
            "periodic",
        ],
    )
    bar_cli.main()
    assert capsys.readouterr().out.strip() == str(out / "GC" / "rev.json")
    assert seen[-1] == ([src], out, "2021-11-30", "parquet", "periodic")


def test_parquet_abstain_day_and_invalid_options(tmp_path, monkeypatch):
    src = tmp_path / "abstain_src"
    src.mkdir()
    (src / "manifest.json").write_text('{"synthetic": "abstain"}\n')
    day = "2021-11-29"
    base_s = int(datetime.fromisoformat(f"{day}T14:00:00+00:00").timestamp())
    n = 120
    manifest = {
        "sessions": {
            day: {
                "intervals": [[base_s * SECOND, (base_s + n) * SECOND]],
                "scheduled_seconds": n,
                "first_ordinal": 1,
                "utc_conditions": {day: "available"},
            }
        }
    }
    front = {
        "product": "GC",
        "delivery_evidence": {},
        "sessions": [
            {
                "trade_date": day,
                "reason": "no_prior_session",
                "candidates": [],
                "selected": None,
            }
        ],
    }
    monkeypatch.setattr(second_archive, "verified_source", lambda _: (manifest, front, {}, {}))
    monkeypatch.setattr(second_archive, "checked_segments", lambda _p, _s: None)

    dest = tmp_path / "research" / "seconds"
    with pytest.raises(ValueError, match="Unknown storage format"):
        second_archive.build([src], destination=dest, storage="csv")
    with pytest.raises(ValueError, match="Unknown checkpoint mode"):
        second_archive.build([src], destination=dest, checkpoint_mode="monthly")

    built_path = second_archive.build(
        [src], destination=dest, storage="parquet", checkpoint_mode="periodic"
    )
    built = json.loads(built_path.read_text())
    meta = built["days"][day]
    assert meta["symbol"] is None
    assert meta["rows_format"] == "parquet"
    assert meta["warmup_counts"] == {}
    assert (dest / "GC" / meta["id"] / "rows.parquet").is_file()

    # Cache hit and Dataset.day both succeed cleanly on an abstain Parquet partition.
    assert (
        second_archive.build([src], destination=dest, storage="parquet", checkpoint_mode="periodic")
        == built_path
    )
    rec = second_data.Dataset(dest, "GC", {"GC": built_path.stem}).day(day, ["rsi_15"])
    assert not rec.eligible.any()
    assert np.isnan(rec.values["rsi_15"]).all()

    # Pruner verifies abstain Parquet partition duplicates cleanly.
    dup = tmp_path / "research" / "seconds-abc1234"
    shutil.copytree(dest, dup)
    res = prune_data.prune_research_data(tmp_path / "research", apply=True)
    assert res["deleted_count"] == 1
    assert not dup.exists()


def test_periodic_walkback_multi_delivery_roll_and_degraded_session(tmp_path, monkeypatch):
    """Walk-back replays multiple deliveries across a degraded session and a scheduled roll."""
    days = ("2021-11-29", "2021-11-30", "2021-12-01", "2021-12-02")
    n_seconds = 600
    src = tmp_path / "roll_src"
    src.mkdir()
    (src / "manifest.json").write_text(json.dumps({"synthetic": "roll", "days": list(days)}))

    deliveries = (("GCG2", "2022-02-01", 4201, 1800), ("GCJ2", "2022-04-01", 4202, 1805))
    raw_by_key: dict[tuple[str, str], tuple[np.ndarray, np.ndarray]] = {}
    sessions = {}
    front_sessions = []
    parts = {}
    first_ordinal = 1
    rng = np.random.default_rng(20260413)

    for day_idx, day in enumerate(days):
        base_s = int(datetime.fromisoformat(f"{day}T14:00:00+00:00").timestamp())
        utc_day = datetime.fromtimestamp(base_s, tz=UTC).date().isoformat()
        sessions[day] = {
            "intervals": [[base_s * SECOND, (base_s + n_seconds) * SECOND]],
            "scheduled_seconds": n_seconds,
            "first_ordinal": first_ordinal,
            "utc_conditions": {utc_day: "available"},
        }
        first_ordinal += n_seconds

        candidates = []
        for sym, delivery, inst_id, base_px in deliveries:
            t = np.arange(n_seconds, dtype=np.float64) + day_idx * n_seconds
            wave = np.rint(base_px * PX + (5 * PX) * np.sin(t / 31.0))
            close = (wave + rng.integers(-2, 3, size=n_seconds) * (PX // 10)).astype(np.int64)
            open_px = np.r_[close[:1], close[:-1]]
            high = np.maximum(open_px, close) + (PX // 10)
            low = np.minimum(open_px, close) - (PX // 10)
            # Let GCJ2 overtake GCG2 in volume from 2021-11-30 so a roll occurs on 12-01/12-02.
            vol_scale = (
                40 if (sym == "GCJ2" and day >= "2021-11-30") else (25 if sym == "GCG2" else 10)
            )
            volume = rng.integers(1, vol_scale, size=n_seconds, dtype=np.int64)
            flags = np.zeros(n_seconds, dtype=np.int64)
            # Introduce a degraded second on 2021-12-01 for GCG2 to verify daily history reset.
            if day == "2021-12-01" and sym == "GCG2":
                flags[100] = 1
            raw = np.column_stack((open_px, high, low, close, volume, flags))
            ids = np.full(n_seconds, inst_id, dtype=np.int64)
            raw_by_key[(day, sym)] = (raw, ids)
            part = {
                "trade_date": day,
                "symbol": sym,
                "delivery_month": delivery,
                "volume": int(volume.sum()),
            }
            parts[(day, sym)] = part
            candidates.append(
                {
                    "symbol": sym,
                    "delivery": delivery,
                    "reason": "eligible",
                    "prior_volume": int(volume.sum()),
                    "opening_instrument_id": inst_id,
                }
            )
        selected = max(candidates, key=lambda c: c["prior_volume"])
        front_sessions.append(
            {
                "trade_date": day,
                "reason": "retain" if day_idx else "initialize",
                "candidates": candidates,
                "selected": selected,
            }
        )

    manifest = {
        "sessions": sessions,
        "reference": {
            "product": "GC",
            "reference_edition": second_archive.rc.edition(),
            "deliveries": {
                "GCG2": {
                    "delivery_month": "2022-02-01",
                    "listed": "2020-01-01",
                    "exclude_from": "2022-01-24",
                },
                "GCJ2": {
                    "delivery_month": "2022-04-01",
                    "listed": "2020-01-01",
                    "exclude_from": "2022-03-24",
                },
            },
        },
    }
    front = {
        "product": "GC",
        "delivery_evidence": {d: True for _, d, _, _ in deliveries},
        "sessions": front_sessions,
    }
    mappings = {
        sym: [
            {
                "start_date": date(2020, 1, 1),
                "end_date": date(2024, 1, 1),
                "symbol": str(inst_id),
            }
        ]
        for sym, _, inst_id, _ in deliveries
    }
    read_calls: list[tuple[str, str]] = []

    monkeypatch.setattr(
        second_archive, "verified_source", lambda _: (manifest, front, parts, mappings)
    )
    monkeypatch.setattr(second_archive, "checked_segments", lambda _p, _s: None)

    def fake_native_seconds(_src, part, sym, _ends, _cond, _map):
        day = part["trade_date"]
        read_calls.append((day, sym))
        raw, ids = raw_by_key[(day, sym)]
        return raw.copy(), ids.copy()

    monkeypatch.setattr(second_archive, "native_seconds", fake_native_seconds)

    dest = tmp_path / "seconds_roll"
    full_path = second_archive.build(
        [src], destination=dest, storage="parquet", checkpoint_mode="periodic"
    )
    full = json.loads(full_path.read_text())

    # Confirm pre_roll on 12-01, post_roll on 12-02, and both deliveries warmed.
    assert full["days"]["2021-12-01"]["status"] == "pre_roll"
    assert full["days"]["2021-12-02"]["status"] == "post_roll"
    assert full["days"]["2021-12-01"]["symbol"] == "GCG2"
    assert full["days"]["2021-12-02"]["symbol"] == "GCJ2"
    # Degraded 2021-12-01 on GCG2 resets its daily_bars/volumes to 0 while GCJ2 reaches 3.
    assert full["days"]["2021-12-01"]["warmup_counts"]["2022-02-01"] == {
        "daily_bars": 0,
        "volumes": 0,
    }
    assert full["days"]["2021-12-01"]["warmup_counts"]["2022-04-01"] == {
        "daily_bars": 3,
        "volumes": 3,
    }
    assert full["days"]["2021-12-01"]["state_sha"] is None
    assert isinstance(full["days"]["2021-11-30"]["state_sha"], str)

    # Delete post-roll final day so rebuild walks back to 11-30 checkpoint, replays both deliveries
    # on degraded pre-roll day 12-01, and builds 12-02 identically.
    shutil.rmtree(dest / "GC" / full["days"]["2021-12-02"]["id"])
    read_calls.clear()
    rebuilt_path = second_archive.build(
        [src], destination=dest, storage="parquet", checkpoint_mode="periodic"
    )
    rebuilt = json.loads(rebuilt_path.read_text())
    assert [d for d, _ in read_calls] == ["2021-12-01", "2021-12-01", "2021-12-02", "2021-12-02"]
    assert rebuilt_path.stem == full_path.stem
    assert rebuilt == full
