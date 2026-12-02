"""Read a parent DBN forward once, keeping an independent native slice for reconciliation."""

from pathlib import Path

import numpy as np

from .bar_archive import jobs, open_job, read_job
from .databento_common import to_ns
from .session_pilot import day_batches


class NativeShards:
    def __init__(self, product, lo, hi):
        matches = [
            j
            for j in jobs()
            if j["product"] == product and to_ns(j["start"]) < hi and to_ns(j["end_exclusive"]) > lo
        ]
        if len(matches) != 1:
            raise ValueError(
                f"Expected one native parent archive for {product} over the requested dates"
            )
        self.job = matches[0]
        read_job(Path(self.job["file"]).parent, verify=True)
        self.lo = to_ns(self.job["start"])
        self.hi = to_ns(self.job["end_exclusive"])
        store = open_job(self.job)
        self.mappings = store.mappings
        self.days = iter(day_batches(store, self.job, max(lo, self.lo), min(hi, self.hi)))
        self.pending = next(self.days, None)
        self.through = lo

    def stage(self, directory, lo, hi):
        """Consume the same [lo,hi) range exactly once, preserving a split UTC day."""
        if lo != self.through or hi <= lo:
            raise ValueError("Nonconsecutive native shard request")
        files = []
        while self.pending is not None:
            day, rows = self.pending
            stamps = rows["ts_event"]
            if stamps[0] < lo:
                raise ValueError("Unexpected native records before shard")
            count = int(stamps.searchsorted(hi))
            if count:
                path = directory / f"{day}.npy"
                np.save(path, rows[:count])
                files.append((day, path))
            if count < len(rows):
                self.pending = day, rows[count:]
                break
            self.pending = next(self.days, None)
        self.through = hi
        return files


def staged_days(files, start):
    for day, path in files:
        rows = np.load(path, mmap_mode="r", allow_pickle=False)
        selected = rows[rows["ts_event"].searchsorted(start) :]
        if len(selected):
            yield day, selected
