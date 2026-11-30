"""Read Databento parent-product bar jobs without expanding their multi-year payloads."""

import hashlib
import json
import re
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path

import databento as db
import numpy as np

from .catalog import DAY_NS, ROOT, to_ns
from .source import instrument_id

ARCHIVE = ROOT / "data/databento/ohlcv-1s"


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
    if not {"metadata.json", "condition.json"} <= names or len(files) != 1:
        raise ValueError(f"Expected one unsplit payload and both sidecars in {folder}")
    conditions = json.loads((folder / "condition.json").read_text())
    return {
        "product": query["symbols"][0].removesuffix(".FUT"),
        "job_id": meta["job_id"],
        "start": str(datetime.fromtimestamp(to_ns(query["start"]) / 1e9, UTC)),
        "end_exclusive": str(datetime.fromtimestamp(to_ns(query["end"]) / 1e9, UTC)),
        "condition_days": dict(Counter(row["condition"] for row in conditions)),
        "file": str(folder / files[0]),
        "bytes": (folder / files[0]).stat().st_size,
    }


def jobs(root: Path = ARCHIVE, *, verify: bool = False) -> list[dict]:
    return [read_job(p.parent, verify=verify) for p in sorted(root.rglob("manifest.json"))]


def contract_day(job: dict, symbol: str, day: date):
    """Yield ordered native records for one outright on a UTC day, in bounded batches."""
    if not re.fullmatch(re.escape(job["product"]) + r"[FGHJKMNQUVXZ][0-9]{1,2}", symbol):
        raise ValueError(f"Expected an outright of {job['product']}, got {symbol}")
    start = to_ns(day.isoformat())
    end = start + DAY_NS
    if not (to_ns(job["start"]) <= start and end <= to_ns(job["end_exclusive"])):
        raise ValueError(f"{day} outside the complete UTC days in {job['job_id']}")
    store = db.DBNStore.from_file(job["file"])
    if (
        str(store.schema) != "ohlcv-1s"
        or store.dataset != "GLBX.MDP3"
        or store.symbols != [job["product"] + ".FUT"]
        or store.start.value != to_ns(job["start"])
        or store.end is None
        or store.end.value != to_ns(job["end_exclusive"])
    ):
        raise ValueError(f"DBN header disagrees with metadata for {job['file']}")
    iid = instrument_id(store.mappings, symbol, day)
    if iid is None:
        raise ValueError(f"No mapping for {symbol} on {day}")
    previous = -1
    for batch in store.to_ndarray(count=100_000):
        times = batch["ts_event"]
        rows = batch[(times >= start) & (times < end) & (batch["instrument_id"] == iid)]
        if len(rows):
            t = rows["ts_event"]
            if (
                int(t[0]) <= previous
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
            previous = int(t[-1])
            yield rows
        if len(times) and times[-1] >= end:
            break
