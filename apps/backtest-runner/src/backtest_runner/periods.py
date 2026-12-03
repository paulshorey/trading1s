"""The periods every experiment keeps to (docs/project/roadmap.md, how results are judged).

Policy: research datasets, where inputs are screened and models are chosen, are built for the
development period; the confirmation period is read once per frozen candidate, with a stated
purpose; trade dates from `HOLDOUT` on are reserved for one final evaluation.

Guards in use: `check_period` (inherited MBP-1 experiments) and `check_bar_dates` (certified
native builders) refuse holdout dates. `research_dates` and `record_confirmation_read` are
the helpers the planned research panel and certification workflow will call; nothing calls
them yet, and neither enforces once-per-candidate on its own.
"""

import json
from datetime import UTC, date, datetime
from pathlib import Path

from .catalog import ROOT

DEVELOPMENT = date(2010, 6, 7), date(2022, 12, 31)
CONFIRMATION = date(2023, 1, 1), date(2026, 8, 31)
HOLDOUT = date(2026, 9, 1)  # from here on: not read
PERIODS = {"development": DEVELOPMENT, "confirmation": CONFIRMATION}
CONFIRMATION_LOG = ROOT / "data/research/confirmation-reads.jsonl"

# The 2026 periods of the inherited MBP-1 experiments, read only by the tick-era modules
# (`dataset`, `yardstick`, `policy`, `cli`).
DEV_START, DEV_END = date(2026, 1, 2), date(2026, 8, 31)
TEST_MONTHS = (5, 6, 7, 8)  # of 2026: one walk-forward test block each


def research_dates(period: str, start: date | None = None, end: date | None = None):
    """The trade dates a research dataset may cover: all of one named period, or a range
    inside it. A range may not straddle two periods or touch the holdout."""
    if period not in PERIODS:
        raise ValueError(f"Choose a research period from {sorted(PERIODS)}")
    first, last = PERIODS[period]
    start, end = start or first, end or last
    if start > end:
        raise ValueError("end is before start")
    if end >= HOLDOUT:
        raise ValueError(f"Trade dates from {HOLDOUT} on are the holdout and are not read")
    if not first <= start <= end <= last:
        raise ValueError(f"The {period} period is {first} to {last}; {start} to {end} leaves it")
    return start, end


def record_confirmation_read(purpose: str, detail: dict, log: Path = CONFIRMATION_LOG) -> dict:
    """Append one line for a confirmation-period read. The purpose names the frozen
    candidate, so repeated reads of the period stay visible."""
    if not purpose.strip():
        raise ValueError("A confirmation-period read needs a stated purpose")
    if reserved := {"at", "purpose"} & detail.keys():
        raise ValueError(f"detail may not set {sorted(reserved)}")
    entry = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "purpose": purpose, **detail}
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a") as stream:
        stream.write(json.dumps(entry, sort_keys=True) + "\n")
    return entry


def check_period(start: date, end: date) -> None:
    if end >= HOLDOUT:
        raise ValueError(f"Trade dates from {HOLDOUT} on are the holdout; experiments stop before")
    if start < DEV_START:
        raise ValueError(f"The development period starts {DEV_START}; start is before it")
    if start > end:
        raise ValueError("end is before start")


def check_bar_dates(days, through=None):
    """Reserve the holdout in the certified native feature and label builders. Those build
    verified inputs for any earlier date; choosing among models happens on research
    datasets, which `research_dates` confines to one period. Raw audit remains available."""
    if any(day >= HOLDOUT.isoformat() and (through is None or day <= through) for day in days):
        raise ValueError(f"Native research dates from {HOLDOUT} are reserved")
