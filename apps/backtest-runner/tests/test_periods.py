import json
from datetime import date, datetime

import pytest
from backtest_runner import periods


def test_the_holdout_and_dates_before_the_development_period_are_refused():
    periods.check_period(periods.DEV_START, periods.DEV_END)
    with pytest.raises(ValueError, match="holdout"):
        periods.check_period(date(2026, 8, 1), periods.HOLDOUT)
    with pytest.raises(ValueError, match="starts"):
        periods.check_period(date(2025, 12, 31), periods.DEV_END)
    with pytest.raises(ValueError, match="before start"):
        periods.check_period(date(2026, 3, 2), date(2026, 3, 1))
    assert periods.DEV_END < periods.HOLDOUT and set(periods.TEST_MONTHS) == {5, 6, 7, 8}


def test_a_research_dataset_stays_inside_one_named_period():
    assert periods.research_dates("development") == (date(2010, 6, 7), date(2022, 12, 31))
    assert periods.research_dates("confirmation", end=date(2024, 6, 28))[0] == date(2023, 1, 1)
    assert periods.research_dates("development", date(2015, 1, 2), date(2015, 12, 31))
    with pytest.raises(ValueError, match="leaves it"):  # straddles into confirmation
        periods.research_dates("development", date(2022, 6, 1), date(2023, 1, 3))
    with pytest.raises(ValueError, match="leaves it"):
        periods.research_dates("confirmation", date(2022, 12, 30), date(2023, 6, 30))
    with pytest.raises(ValueError, match="holdout"):
        periods.research_dates("confirmation", end=periods.HOLDOUT)
    with pytest.raises(ValueError, match="Choose a research period"):
        periods.research_dates("holdout")
    assert periods.CONFIRMATION[1] < periods.HOLDOUT
    assert periods.DEVELOPMENT[1] < periods.CONFIRMATION[0]


def test_a_confirmation_read_states_its_purpose_and_is_logged(tmp_path):
    log = tmp_path / "reads.jsonl"
    with pytest.raises(ValueError, match="purpose"):
        periods.record_confirmation_read(" ", {}, log)
    assert not log.exists()
    periods.record_confirmation_read("candidate A", {"products": ["ES"]}, log)
    periods.record_confirmation_read("candidate A", {"products": ["ES"]}, log)
    with pytest.raises(ValueError, match="may not set"):
        periods.record_confirmation_read("candidate A", {"purpose": "", "at": "x"}, log)
    entries = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(entries) == 2 and entries[0]["purpose"] == "candidate A"
    assert entries[0]["products"] == ["ES"] and datetime.fromisoformat(entries[0]["at"]).tzinfo
