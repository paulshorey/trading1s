"""Read Databento parent-product bar jobs without expanding their multi-year payloads."""

import hashlib
import json
import re
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path

import databento as db
import numpy as np

from .databento_common import DAY_NS, ROOT, instrument_id, to_ns

ARCHIVE = ROOT / "data/databento/ohlcv-1s"


def _utc_text(ns: int) -> str:
    seconds, fraction = divmod(ns, 1_000_000_000)
    moment = datetime.fromtimestamp(seconds, UTC)
    suffix = f".{fraction:09d}" if fraction else ""
    return f"{moment:%Y-%m-%d %H:%M:%S}{suffix}+00:00"


def read_job(folder: Path, *, verify: bool = False) -> dict:
    manifest = json.loads((folder / "manifest.json").read_text())
    meta = json.loads((folder / "metadata.json").read_text())
    query = meta["query"]
    if (
        manifest["job_id"] != meta["job_id"]
        or query["dataset"] != "GLBX.MDP3"
        or query["schema"] != "ohlcv-1s"
        or query["stype_in"] != "parent"
        or len(query["symbols"]) != 1
        or not re.fullmatch(r"[A-Z0-9]+\.FUT", query["symbols"][0])
    ):
        raise ValueError(f"Unexpected OHLCV job metadata in {folder}")
    start = to_ns(query["start"])
    end = to_ns(query["end"])
    if end <= start:
        raise ValueError(f"Invalid OHLCV job range in {folder}")
    coverage = None
    files = []
    names = set()
    for entry in manifest["files"]:
        name = entry["filename"]
        if Path(name).name != name or name in names:
            raise ValueError(f"Invalid manifest entry {name!r} in {folder}")
        names.add(name)
        path = folder / name
        if path.stat().st_size != entry["size"]:
            raise ValueError(f"Size mismatch for {path}")
        if verify:
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if f"sha256:{digest}" != entry["hash"]:
                raise ValueError(f"Checksum mismatch for {path}")
        if name.endswith(".ohlcv-1s.dbn.zst"):
            files.append(name)
            coverage = json.loads(
                Path(__file__).with_name("observed_coverage.json").read_text()
            ).get(entry["hash"])
    if not {"metadata.json", "condition.json"} <= names or len(files) != 1:
        raise ValueError(f"Expected one unsplit payload and both sidecars in {folder}")
    conditions = json.loads((folder / "condition.json").read_text())
    return {
        "product": query["symbols"][0].removesuffix(".FUT"),
        "job_id": meta["job_id"],
        "start": _utc_text(start),
        "end_exclusive": _utc_text(end),
        "observed_outrights": coverage,
        "condition_days": dict(Counter(row["condition"] for row in conditions)),
        "file": str(folder / files[0]),
        "bytes": (folder / files[0]).stat().st_size,
    }


def jobs(root: Path = ARCHIVE, *, verify: bool = False) -> list[dict]:
    return [read_job(p.parent, verify=verify) for p in sorted(root.rglob("manifest.json"))]


def contract_day(job: dict, symbol: str, day: date):
    """Yield ordered native records for one UTC day from a time-sorted parent job."""
    if not re.fullmatch(re.escape(job["product"]) + r"[FGHJKMNQUVXZ][0-9]{1,2}", symbol):
        raise ValueError(f"Expected an outright of {job['product']}, got {symbol}")
    start = to_ns(day.isoformat())
    end = start + DAY_NS
    job_start = to_ns(job["start"])
    job_end = to_ns(job["end_exclusive"])
    if not (job_start <= start and end <= job_end):
        raise ValueError(f"{day} outside the complete UTC days in {job['job_id']}")
    store = open_job(job)
    yield from select_contract(job, symbol, day, store.mappings, scan(store, job, start, end))


def open_job(job):
    job_start, job_end = to_ns(job["start"]), to_ns(job["end_exclusive"])
    store = db.DBNStore.from_file(job["file"])
    if (
        str(store.schema) != "ohlcv-1s"
        or store.dataset != "GLBX.MDP3"
        or store.stype_in != db.SType.PARENT
        or store.stype_out != db.SType.INSTRUMENT_ID
        or store.symbols != [job["product"] + ".FUT"]
        or store.start.value != job_start
        or store.end is None
        or store.end.value != job_end
    ):
        raise ValueError(f"DBN header disagrees with metadata for {job['file']}")
    return store


def scan(store, job, start, end):
    previous_scan = -1
    for batch in store.to_ndarray(count=100_000):
        times = batch["ts_event"]
        if not len(times):
            continue
        if int(times[0]) < previous_scan or np.any(times[1:] < times[:-1]):
            raise ValueError(f"Out-of-order OHLCV timestamps in {job['file']}")
        previous_scan = int(times[-1])
        if times[-1] >= start:
            selected = batch[(times >= start) & (times < end)]
            if len(selected):
                yield selected
        if previous_scan >= end:
            break


def select_contract(job, symbol, day, mappings, batches):
    """Native UTC-day selection, also used with bounded day batches during reconciliation."""
    start = to_ns(day.isoformat())
    end = start + DAY_NS
    iid = instrument_id(mappings, symbol, day)
    if iid is None:
        raise ValueError(f"No mapping for {symbol} on {day}")
    previous_bar = -1
    for batch in batches:
        times = batch["ts_event"]
        rows = batch[(times >= start) & (times < end) & (batch["instrument_id"] == iid)]
        if len(rows):
            t = rows["ts_event"]
            if (
                int(t[0]) <= previous_bar
                or np.any(t[1:] <= t[:-1])
                or np.any(t % 1_000_000_000)
                or any(
                    np.any(rows[k] == np.iinfo(np.int64).max)
                    for k in ("open", "high", "low", "close")
                )
                or np.any(rows["low"] > np.minimum(rows["open"], rows["close"]))
                or np.any(rows["high"] < np.maximum(rows["open"], rows["close"]))
            ):
                raise ValueError(f"Invalid OHLCV or timestamp for {symbol} on {day}")
            previous_bar = int(t[-1])
            yield rows
