"""The reference calendar: local-time rules, dated sessions and event distances."""

from datetime import UTC, date, datetime
from itertools import pairwise

import numpy as np
import pytest
from strategy_core import reference_calendar as rc


def spans(product, start, end):
    return [
        (s.trade_date.isoformat(), f"{s.open_local:%m-%d %H:%M}", f"{s.close_local:%m-%d %H:%M}")
        for s in rc.segments(product, start, end)
    ]


def ns(*parts):
    return int(datetime(*parts, tzinfo=UTC).timestamp()) * rc.NS


def test_local_times_resolve_with_the_pinned_zone_rules_and_refuse_clock_change_gaps():
    assert rc.to_utc(datetime(2019, 1, 15, 16), "America/Sao_Paulo").hour == 18  # summer time
    assert rc.to_utc(datetime(2020, 1, 15, 16), "America/Sao_Paulo").hour == 19  # abolished
    with pytest.raises(ValueError, match="nonexistent"):
        rc.to_utc(datetime(2021, 3, 14, 2, 30), "America/Chicago")
    with pytest.raises(ValueError, match="Ambiguous"):
        rc.to_utc(datetime(2021, 11, 7, 1, 30), "America/Chicago")


def test_regular_hours_change_on_the_documented_trade_dates():
    # Treasuries opened at 17:30 Chicago until trade date 2011-10-03.
    assert spans("ZN", date(2011, 9, 30), date(2011, 10, 3)) == [
        ("2011-09-30", "09-29 17:30", "09-30 16:00"),
        ("2011-10-03", "10-02 17:00", "10-03 16:00"),
    ]
    # Metals and energy closed at 16:15 until trade date 2015-09-21; FX never did.
    assert spans("GC", date(2015, 9, 18), date(2015, 9, 21)) == [
        ("2015-09-18", "09-17 17:00", "09-18 16:15"),
        ("2015-09-21", "09-20 17:00", "09-21 16:00"),
    ]
    assert spans("6E", date(2015, 9, 18), date(2015, 9, 18)) == [
        ("2015-09-18", "09-17 17:00", "09-18 16:00")
    ]
    # Equity index: the 15:30-16:30 session opened the next trade date until 2012-11-16,
    # the day then ended at 16:15, and the 15:15-15:30 halt ended with 2021-06-25.
    assert spans("ES", date(2012, 11, 16), date(2012, 11, 19)) == [
        ("2012-11-16", "11-15 15:30", "11-15 16:30"),
        ("2012-11-16", "11-15 17:00", "11-16 15:15"),
        ("2012-11-19", "11-18 17:00", "11-19 15:15"),
        ("2012-11-19", "11-19 15:30", "11-19 16:15"),
    ]
    assert spans("ES", date(2021, 6, 25), date(2021, 6, 28)) == [
        ("2021-06-25", "06-24 17:00", "06-25 15:15"),
        ("2021-06-25", "06-25 15:30", "06-25 16:00"),
        ("2021-06-28", "06-27 17:00", "06-28 16:00"),
    ]


def test_holiday_segments_take_the_next_clearing_trade_date():
    # Thanksgiving 2021: both segments around Thursday's halt belong to Friday.
    assert spans("GC", date(2021, 11, 24), date(2021, 11, 29)) == [
        ("2021-11-24", "11-23 17:00", "11-24 16:00"),
        ("2021-11-26", "11-24 17:00", "11-25 12:00"),
        ("2021-11-26", "11-25 17:00", "11-26 12:45"),
        ("2021-11-29", "11-28 17:00", "11-29 16:00"),
    ]
    # Independence Day 2010, observed Monday July 5: the COMEX halt and the 16:15 close.
    assert spans("GC", date(2010, 7, 2), date(2010, 7, 6)) == [
        ("2010-07-02", "07-01 17:00", "07-02 15:15"),
        ("2010-07-06", "07-04 17:00", "07-05 12:15"),
        ("2010-07-06", "07-05 17:00", "07-06 16:15"),
    ]
    # Good Friday is closed, except when the jobs report falls on it: then a short session
    # keeps Friday's trade date.
    assert rc.segments("ES", date(2019, 4, 19), date(2019, 4, 19)) == ()
    assert spans("ES", date(2021, 4, 2), date(2021, 4, 2)) == [
        ("2021-04-02", "04-01 17:00", "04-02 08:15")
    ]
    assert rc.segments("GC", date(2021, 4, 2), date(2021, 4, 2)) == ()


def test_products_start_with_their_first_session_and_never_overlap():
    assert rc.segments("RTY", date(2017, 7, 3), date(2017, 7, 7)) == ()
    assert spans("RTY", date(2017, 7, 10), date(2017, 7, 10))[0] == (
        "2017-07-10",
        "07-09 17:00",
        "07-10 15:15",
    )
    found = rc.segments("CL", date(2019, 12, 20), date(2020, 1, 6))
    assert all(a.close <= b.open for a, b in pairwise(found))


def test_an_event_follows_the_zone_it_is_tied_to():
    def utc_hours(event, *days):
        return [rc.occurrences(event, d, d)[0].at.hour for d in days]

    # The real settles at 16:00 Sao Paulo: three Chicago hours while Brazil kept summer time.
    days = (date(2012, 1, 17), date(2012, 3, 12), date(2012, 7, 16))
    assert utc_hours("settle_6l", *days) == [18, 19, 19]
    chicago = [
        rc.occurrences("settle_6l", d, d)[0].at.astimezone(rc.zone("America/Chicago")).hour
        for d in days
    ]
    assert chicago == [12, 14, 14]
    assert utc_hours("settle_6l", date(2011, 6, 17)) == [19]  # 14:00 Chicago before the change
    # London and New York change clocks on different Sundays.
    assert utc_hours("london_open", date(2015, 3, 18)) == [8]
    assert utc_hours("nyse_open", date(2015, 3, 18)) == [13]
    assert utc_hours("nyse_open", date(2015, 3, 4)) == [14]


def test_venue_calendars_gate_recurring_events_and_early_closes():
    close = rc.occurrences("nyse_close", date(2021, 11, 26), date(2021, 11, 26))[0]
    assert close.local.hour == 13  # the day after Thanksgiving
    assert rc.occurrences("nyse_open", date(2021, 11, 25), date(2021, 11, 25)) == ()
    # No daily settlement instant falls outside the product group's scheduled session.
    assert rc.occurrences("settle_gold", date(2021, 11, 25), date(2021, 11, 25)) == ()
    assert len(rc.occurrences("ptax_window", date(2015, 6, 15), date(2015, 6, 15))) == 4
    # A dated row replaces the rule that day: no reference rate on a TARGET closing day.
    assert rc.occurrences("ecb_reference_rate", date(2021, 4, 2), date(2021, 4, 5)) == ()
    assert len(rc.occurrences("ecb_reference_rate", date(2021, 4, 6), date(2021, 4, 6))) == 1


def test_a_documented_friday_closure_has_no_session_and_no_settlement_without_clearing():
    # New Year's Day 2027 is a Friday: closed, and the next session opens Sunday evening.
    assert spans("ES", date(2026, 12, 31), date(2027, 1, 4)) == [
        ("2026-12-31", "12-30 17:00", "12-31 16:00"),
        ("2027-01-04", "01-03 17:00", "01-04 16:00"),
    ]
    assert rc.segments("GC", date(2027, 3, 26), date(2027, 3, 26)) == ()
    # Thanksgiving 2026: metals trade until 13:30 Chicago but nothing settles that Thursday.
    # Friday follows the normal metals schedule.
    gold = rc.occurrences("settle_gold", date(2026, 11, 25), date(2026, 11, 27))
    assert [f"{o.local:%m-%d %H:%M}" for o in gold] == ["11-25 13:30", "11-27 13:30"]
    # Independence Day observed Friday July 3, 2020: Globex FX traded for Monday's date.
    fx = rc.occurrences("settle_fx", date(2020, 7, 2), date(2020, 7, 6))
    assert [o.local.date() for o in fx] == [date(2020, 7, 2), date(2020, 7, 6)]


def test_the_shanghai_night_open_follows_the_futures_calendar():
    def evenings(start, end):
        return [o.local for o in rc.occurrences("shfe_night_open", start, end)]

    # An ordinary week, Friday included: 21:00 every evening.
    assert evenings(date(2025, 1, 6), date(2025, 1, 10)) == [
        datetime(2025, 1, day, 21) for day in range(6, 11)
    ]
    # No night session during the 2020 suspension or on the evening before a holiday.
    assert evenings(date(2020, 3, 9), date(2020, 3, 13)) == []
    assert evenings(date(2026, 9, 30), date(2026, 9, 30)) == []
    assert evenings(date(2026, 9, 29), date(2026, 9, 29)) == [datetime(2026, 9, 29, 21)]
    # A fixed time after a venue's early close disappears.
    assert rc.occurrences("cot_report", date(2025, 11, 28), date(2025, 11, 28)) == ()


def test_an_unknown_gate_or_a_reversed_range_is_refused():
    rule = {"calendar": "glboex:metals", "local_time": "13:30", "zone": "America/New_York"}
    with pytest.raises(ValueError, match="unknown gate"):
        rc._rule_occurrence("settle_gold", rule, date(2021, 11, 24))
    with pytest.raises(ValueError, match="reversed"):
        rc.problems(date(2027, 12, 31), date(2010, 6, 7))


def test_a_group_holiday_settlement_covers_the_brazilian_real():
    # The day after Thanksgiving 2026, "FX Products" settle at noon Chicago, 6L included.
    real = rc.occurrences("settle_6l", date(2026, 11, 27), date(2026, 11, 27))
    assert [(o.local.hour, o.zone) for o in real] == [(12, "America/Chicago")]


def test_dated_series_keep_their_published_local_times():
    def times(event, year):
        return [
            f"{o.local:%m-%d %H:%M}"
            for o in rc.occurrences(event, date(year, 1, 1), date(year, 12, 31))
        ]

    assert times("fomc_statement", 2011)[:4] == [
        "01-26 14:15",
        "03-15 14:15",
        "04-27 12:30",
        "06-22 12:30",
    ]
    assert len(times("fomc_statement", 2016)) == 8
    assert set(t[-5:] for t in times("fomc_statement", 2016)) == {"14:00"}
    # The October 2013 jobs report came out late, after the government shutdown.
    assert "10-22 08:30" in times("us_employment", 2013)
    # The March 2013 minutes went out at 09:00 after an early distribution.
    assert "04-10 09:00" in times("fomc_minutes", 2013)
    assert len(times("us_employment", 2019)) == 12


def test_distances_count_from_any_occurrence_but_only_to_a_scheduled_one():
    # The FOMC acted on Sunday March 15, 2020 at 17:00 New York, outside its schedule.
    before, after = ns(2020, 3, 15, 20), ns(2020, 3, 15, 22)
    since, until = rc.distances(np.array([before, after]), "fomc_statement")
    assert since[1] == 3600  # one hour after the surprise
    assert since[0] > 86400  # it gave no warning: the previous one was the March 3 action
    next_scheduled = ns(2020, 4, 29, 18)
    assert until.tolist() == [(next_scheduled - before) / rc.NS, (next_scheduled - after) / rc.NS]
    # Outside the covered range both distances are missing rather than carried.
    since, until = rc.distances(np.array([ns(2009, 1, 5, 15)]), "fomc_statement")
    assert np.isnan(since[0]) and np.isnan(until[0])
    # The range is in local dates: the evening of the last covered New York day is inside.
    last = rc.coverage("fomc_minutes")[1]
    evening = (
        int(
            rc.to_utc(datetime(last.year, last.month, last.day, 20), "America/New_York").timestamp()
        )
        * rc.NS
    )
    assert not np.isnan(rc.distances(np.array([evening]), "fomc_minutes")[0][0])


def test_a_sparse_event_gives_the_same_distance_alone_or_in_a_long_batch():
    june_2022 = ns(2022, 6, 15, 12)
    alone = rc.distances(np.array([june_2022]), "globex_halt")[0][0]
    batch = rc.distances(np.array([ns(2019, 1, 1), june_2022]), "globex_halt")[0][1]
    assert alone == batch == (june_2022 - ns(2019, 2, 27, 0, 40)) / rc.NS


def test_an_unscheduled_halt_counts_only_from_its_recorded_second():
    # The March 12, 2020 circuit breaker tripped at 09:35:44 New York (13:35:44 UTC).
    since, _ = rc.distances(
        np.array([ns(2020, 3, 12, 13, 35, 43), ns(2020, 3, 12, 13, 35, 44)]),
        "us_circuit_breaker",
    )
    assert since[0] > 86400 and since[1] == 0


def test_a_category_gives_the_nearest_event_and_a_session_gives_its_open_and_close():
    # Wednesday November 3, 2021, 13:00 UTC: the FOMC statement is at 18:00 UTC that day.
    at = np.array([ns(2021, 11, 3, 13)])
    since, until = rc.category_distances(at, "central_bank", "ES")
    assert until[0] == 5 * 3600
    # The latest one before it was the ECB press conference on October 28, 12:30 UTC.
    assert since[0] == rc.distances(at, "ecb_press")[0][0] == (6 * 24 + 0.5) * 3600
    assert until[0] < rc.distances(at, "ecb_decision")[1][0]
    # ES that day: opened 17:00 Chicago the evening before, closes 16:00 (21:00 UTC).
    got = rc.session_distances("ES", np.array([ns(2021, 11, 3, 13), ns(2021, 11, 3, 21, 30)]))
    assert got["open_since"].tolist() == [15 * 3600, 23.5 * 3600]
    assert got["close_until"].tolist() == [8 * 3600, 23.5 * 3600]  # then Thursday's close
    assert got["close_since"][1] == 1800 and got["open_until"][1] == 1800
    # Before the product has sessions every value is missing.
    early = rc.session_distances("RTY", np.array([ns(2015, 3, 2, 15)]))
    assert all(np.isnan(v[0]) for v in early.values())


def test_every_contract_stopped_trading_by_its_computed_last_trade():
    rows = rc.contracts()
    assert len(rows) > 2000
    assert {r["product"] for r in rows} == set(rc.products())
    assert all(not r["last_observed"] or r["last_observed"] <= r["last_trade"] for r in rows)
    es = {r["delivery_month"]: r for r in rows if r["product"] == "ES"}
    assert (es["2021-12"]["last_trade"], es["2021-12"]["last_trade_time"]) == (
        "2021-12-17",
        "08:30",
    )
    # Expiry rules use each product's own business days. The Friday after Thanksgiving was
    # not one for NYMEX energy through 2012 (CME Clearing Advisory 10-475 and the bars), and
    # the currency contracts skip Columbus Day.
    by = {(r["product"], r["delivery_month"]): r["last_trade"] for r in rows}
    assert by[("NG", "2010-12")] == "2010-11-24"
    assert by[("NG", "2011-01")] == "2010-12-28"
    assert by[("CL", "2011-12")] == "2011-11-18" and by[("CL", "2012-12")] == "2012-11-16"
    assert by[("CL", "2016-12")] == "2016-11-21"  # a business day again by then
    assert by[("6E", "2019-10")] == by[("6J", "2019-10")] == "2019-10-11"
    assert by[("GC", "2010-12")] == "2010-12-29"  # COMEX kept the plain calendar
    # Two Brazilian real months follow CME's contract calendar, not the month-end rule.
    assert by[("6L", "2027-06")] == "2027-05-28" and by[("6L", "2028-01")] == "2027-12-31"
    assert by[("6L", "2027-07")] == "2027-06-30"
    for product in ("CL", "NG"):  # every expired month ends on its last traded day
        expired = [r for r in rows if r["product"] == product and r["last_observed"]]
        assert len(expired) == 195
        assert all(r["last_observed"] == r["last_trade"] for r in expired)
    # Every listed month through 2027 is present, including serials not yet traded.
    assert by[("6E", "2027-01")] == by[("6J", "2027-01")] == "2027-01-15"
    for product, months in (("ES", 4), ("ZN", 4), ("6S", 4), ("CL", 12), ("GC", 12), ("6B", 12)):
        assert sum(k[0] == product and k[1].startswith("2027") for k in by) == months
    # From a product's first session the countdown points at its first expiry, while no
    # earlier expiry is known.
    opened = rc.segments("RTY", date(2017, 7, 10), date(2017, 7, 10))[0].open
    assert opened == datetime(2017, 7, 9, 22, tzinfo=UTC)  # Sunday 17:00 Chicago
    launch = np.array([ns(2017, 7, 9, 22, 0, 1), ns(2017, 7, 10, 15), ns(2017, 8, 15, 15)])
    since, until = rc.distances(launch, "last_trade_rty")
    assert np.isnan(since).all()
    assert until.tolist() == [(ns(2017, 9, 15, 13, 30) - t) / rc.NS for t in launch]
    # Before the product's first session day nothing is counted.
    assert np.isnan(rc.distances(np.array([ns(2017, 7, 9, 4)]), "last_trade_rty")[1][0])
    # A listed month with no bars still expires: July 2010 counts down to 6LQ0, not 6LU0.
    july = np.array([ns(2010, 7, 15, 15)])
    assert rc.distances(july, "last_trade_6l")[1][0] == (ns(2010, 7, 30, 19) - july[0]) / rc.NS
    # A quarter listed but not yet traded by the end of the scan is still in the series.
    july_2027 = np.array([ns(2027, 7, 15, 15)])
    assert (
        rc.distances(july_2027, "last_trade_nq")[1][0]
        == (ns(2027, 9, 17, 13, 30) - july_2027[0]) / rc.NS
    )
    # No last-trade instant falls after its session's close: NGZ1 ended at the 12:45 close.
    for r in rows:
        day = date.fromisoformat(r["last_trade"])
        if rc.FIRST <= day <= rc.LAST:
            at = rc.to_utc(datetime.fromisoformat(f"{day}T{r['last_trade_time']}"), r["zone"])
            near = rc.segments(r["product"], day, day + 5 * rc.DAY)
            assert any(s.open <= at <= s.close for s in near), r["symbol"]
    # Far deliveries use their own year's business days.
    cl = {r["symbol"]: r["last_trade"] for r in rows if r["product"] == "CL"}
    assert (cl["CLZ35"], cl["CLZ36"]) == ("2035-11-19", "2036-11-20")


def test_a_footnote_about_shorter_notes_keeps_the_ten_year_holiday_settlement():
    for day in (date(2011, 12, 30), date(2015, 12, 31), date(2027, 12, 31)):
        (only,) = rc.occurrences("settle_rates", day, day)
        assert (only.local.hour, only.local.minute, only.zone) == (12, 0, "America/Chicago")


@pytest.mark.slow
def test_the_whole_reference_calendar_resolves_without_problems():
    assert rc.problems() == []
    assert len(rc.edition()) == 64
