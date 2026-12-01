"""As-of native windows and separate forward audit flags on scheduled-open seconds."""

from enum import IntFlag

import numpy as np

from .native_windows import FRAMES, WARMUP, LiveWindow, bulk


class HorizonFlag(IntFlag):
    END_OF_DATA = 1
    NO_SELECTION = 2
    ROLL = 4
    GAP = 8
    NO_ENDPOINT_PRINT = 16
    SESSION_CHANGE = 32


HORIZONS = (300, 900, 3600, 14400)


def joined_windows(dense, ends, first, history, *, verify=False):
    """Rows include the same delivery's contiguous prefix, ending on a minute boundary."""
    if len(ends) != len(dense) or history < 0 or history >= len(ends):
        raise ValueError("Invalid dense history or decision range")
    ordinals = np.arange(first, first + len(dense))
    out = {}
    for frame in FRAMES:
        step = frame.seconds
        emissions = bulk(dense, first, step)
        positions = np.flatnonzero(ordinals % step == 0)
        # Index zero is a missing predecessor; it has no timestamp.
        source = np.searchsorted(positions, np.arange(history, len(ends)), side="right")
        blank = np.array([[0, 0, 0, 0, 0, WARMUP]], dtype=np.int64)
        values = np.concatenate((blank, emissions))[source]
        source_ends = np.r_[np.int64(-1), ends[positions]][source]
        if verify:
            stream = LiveWindow(step)
            latest = blank[0]
            latest_end = -1
            actual = np.empty_like(values)
            actual_ends = np.empty_like(source_ends)
            for i, row in enumerate(dense):
                emitted = stream.update(first + i, row)
                if emitted is not None:
                    latest, latest_end = emitted, ends[i]
                if i >= history:
                    actual[i - history] = latest
                    actual_ends[i - history] = latest_end
            if not np.array_equal(actual, values) or not np.array_equal(actual_ends, source_ends):
                raise ValueError(f"As-of replay mismatch for {frame.name}")
        out[frame.name] = values
        out[frame.name + "_end_ns"] = source_ends
    return out


def horizon_flags(selected, roll, gap, observed, session_start, n, horizons=HORIZONS):
    """Flag each inclusive [decision, target] over n origins plus a bounded future tail.

    A roll/session boundary belongs to the interval only after its origin. Selection,
    coverage and actual prints are distinct from input-window readiness.
    """

    def prefix(values):
        return np.r_[0, np.cumsum(values, dtype=np.int64)]

    absent, rolls, gaps, changes = map(prefix, (~selected, roll, gap, session_start))
    origins = np.arange(n)
    flags = np.zeros((n, len(horizons)), dtype=np.uint8)
    for col, h in enumerate(horizons):
        targets = origins + h
        censored = targets >= len(selected)
        stop = np.minimum(targets, len(selected) - 1)
        for bit, mask in (
            (HorizonFlag.END_OF_DATA, censored),
            (HorizonFlag.NO_SELECTION, absent[stop + 1] != absent[origins]),
            (HorizonFlag.ROLL, rolls[stop + 1] != rolls[origins + 1]),
            (HorizonFlag.GAP, gaps[stop + 1] != gaps[origins]),
            (HorizonFlag.NO_ENDPOINT_PRINT, ~observed[origins] | (~censored & ~observed[stop])),
            (HorizonFlag.SESSION_CHANGE, changes[stop + 1] != changes[origins + 1]),
        ):
            flags[mask, col] |= int(bit)
    return flags
