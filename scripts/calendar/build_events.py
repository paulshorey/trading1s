"""Write event_types.csv and event_rules.csv (hand-curated) into the reference folder."""

import csv
import sys
from pathlib import Path

REF = Path(sys.argv[1])
S0, S1 = "2010-06-07", "2027-12-31"
NY, CH, LN, BE, TK, SH, SP = (
    "America/New_York",
    "America/Chicago",
    "Europe/London",
    "Europe/Berlin",
    "Asia/Tokyo",
    "Asia/Shanghai",
    "America/Sao_Paulo",
)
SETTLE = "https://cmegroupclientsite.atlassian.net/wiki/spaces/EPICSANDBOX/pages/457085528/Daily+Settlement+Time+Details"
types, rules = [], []


def kind(event, category, venue, zone, scope, description, scheduled=1, covered=("", "")):
    types.append(
        [event, category, venue, zone, scope, scheduled, covered[0], covered[1], description]
    )


def rule(
    event, start, end, local_time, zone, calendar, evidence, source, note="", weekdays="12345"
):
    rules.append([event, start, end, weekdays, local_time, zone, calendar, evidence, source, note])


# --- Daily settlement on the product's own venue (the instant is the end of the window).
kind(
    "settle_equity",
    "settlement",
    "CME",
    CH,
    "equity",
    "Equity index futures daily settlement (end of the 30-second window)",
)
rule(
    "settle_equity",
    S0,
    "2020-10-23",
    "15:15",
    CH,
    "clearing:equity",
    "document",
    "cme-ser-8591",
    "Window 15:14:30-15:15:00",
)
rule(
    "settle_equity",
    "2020-10-26",
    S1,
    "15:00",
    CH,
    "clearing:equity",
    "document",
    "cme-ser-8591",
    "Window 14:59:30-15:00:00",
)
kind(
    "settle_energy",
    "settlement",
    "NYMEX",
    NY,
    "energy",
    "Crude oil and natural gas daily settlement (window 14:28-14:30)",
)
rule(
    "settle_energy",
    S0,
    "2015-07-05",
    "14:30",
    NY,
    "clearing:energy",
    "partial",
    "nymex-settle-2015",
    "Time before the 2015 filing is the long-standing convention",
)
rule(
    "settle_energy",
    "2015-07-06",
    S1,
    "14:30",
    NY,
    "clearing:energy",
    "document",
    "nymex-settle-2015",
    "",
)
for event, scope, clock, window in (
    ("settle_gold", "GC", "13:30", "13:29-13:30"),
    ("settle_silver", "SI", "13:25", "13:24-13:25"),
    ("settle_platinum", "PL", "13:05", "13:03-13:05"),
):
    kind(
        event,
        "settlement",
        "COMEX" if scope != "PL" else "NYMEX",
        NY,
        scope,
        f"Daily settlement (window {window})",
    )
    rule(
        event,
        S0,
        "2017-10-22",
        clock,
        NY,
        "clearing:metals",
        "partial",
        "comex-settle-2017",
        "Window as filed in 2015 and 2017; earlier years unverified",
    )
    rule(event, "2017-10-23", S1, clock, NY, "clearing:metals", "document", "comex-settle-2017", "")
kind(
    "settle_rates",
    "settlement",
    "CBOT",
    CH,
    "rates",
    "Treasury futures daily settlement (window 13:59:30-14:00:00)",
)
rule(
    "settle_rates",
    S0,
    S1,
    "14:00",
    CH,
    "clearing:rates",
    "partial",
    SETTLE,
    "Verified in the current table only",
)
kind(
    "settle_fx",
    "settlement",
    "CME",
    CH,
    "6B 6E 6J 6S",
    "FX futures daily settlement (window 13:59:30-14:00:00)",
)
rule(
    "settle_fx",
    S0,
    S1,
    "14:00",
    CH,
    "clearing:fx",
    "partial",
    SETTLE,
    "Verified in the current table only",
)
kind(
    "settle_6l",
    "settlement",
    "CME",
    SP,
    "6L",
    "Brazilian real futures daily settlement, tied to Sao Paulo time from 2011-06-20",
)
rule(
    "settle_6l",
    S0,
    "2011-06-17",
    "14:00",
    CH,
    "clearing:fx",
    "document",
    "cme-rulebook-258",
    "Fixed Chicago time before the change",
)
rule(
    "settle_6l",
    "2011-06-20",
    S1,
    "16:00",
    SP,
    "clearing:fx",
    "document",
    "cme-rulebook-258",
    "Window 15:59:30-16:00:00 Sao Paulo",
)

# --- Former pit sessions, to the last pit day.
PIT_END = "2015-07-06"
for name, scope, zone, opened, closed in (
    ("energy", "energy", NY, "09:00", "14:30"),
    ("gold", "GC", NY, "08:20", "13:30"),
    ("silver", "SI", NY, "08:25", "13:25"),
    ("platinum", "PL", NY, "08:20", "13:05"),
    ("rates", "rates", CH, "07:20", "14:00"),
    ("fx", "fx", CH, "07:20", "14:00"),
):
    group = scope if scope in ("energy", "rates", "fx") else "metals"
    for side, clock in (("open", opened), ("close", closed)):
        kind(
            f"pit_{side}_{name}",
            "pit_session",
            "CME Group floor",
            zone,
            scope,
            f"Open-outcry {side} for {name}, until {PIT_END}",
        )
        rule(
            f"pit_{side}_{name}",
            S0,
            PIT_END,
            clock,
            zone,
            f"clearing:{group}",
            "partial",
            "cme-specs-201007",
            "Hours verified for July 2010; changes before the pits closed were not checked",
        )

# --- Reference cash and futures markets.
LIB = "library"
kind("nyse_open", "venue_session", "NYSE", NY, "all", "US cash equity open")
rule(
    "nyse_open",
    S0,
    S1,
    "open",
    NY,
    "mcal:NYSE",
    "library",
    "https://www.nyse.com/markets/hours-calendars",
)
kind(
    "nyse_close",
    "venue_session",
    "NYSE",
    NY,
    "all",
    "US cash equity close, including 13:00 early closes",
)
rule(
    "nyse_close",
    S0,
    S1,
    "close",
    NY,
    "mcal:NYSE",
    "library",
    "https://www.nyse.com/markets/hours-calendars",
)
kind(
    "nyse_imbalance", "auction", "NYSE", NY, "equity", "NYSE closing-auction imbalance publication"
)
rule(
    "nyse_imbalance",
    S0,
    "2019-03-29",
    "close-15m",
    NY,
    "mcal:NYSE",
    "partial",
    "nyse-moc-2019",
    "15:45 on a regular day",
)
rule(
    "nyse_imbalance",
    "2019-04-01",
    S1,
    "close-10m",
    NY,
    "mcal:NYSE",
    "partial",
    "nyse-moc-2019",
    "15:50 on a regular day; go-live day was planned, not confirmed",
)
kind("london_open", "venue_session", "London Stock Exchange", LN, "all", "London cash equity open")
rule("london_open", S0, S1, "open", LN, "mcal:LSE", "library", LIB)
kind(
    "london_close",
    "venue_session",
    "London Stock Exchange",
    LN,
    "all",
    "London cash equity close, including half days",
)
rule("london_close", S0, S1, "close", LN, "mcal:LSE", "library", LIB)
kind("frankfurt_open", "venue_session", "Xetra", BE, "all", "Frankfurt cash equity open")
rule("frankfurt_open", S0, S1, "open", BE, "mcal:XETR", "library", LIB)
kind("frankfurt_close", "venue_session", "Xetra", BE, "all", "Frankfurt cash equity close")
rule("frankfurt_close", S0, S1, "close", BE, "mcal:XETR", "library", LIB)
JPX = "https://www.jpx.co.jp/english/equities/trading/domestic/01.html"
kind("tokyo_open", "venue_session", "Tokyo Stock Exchange", TK, "all", "Tokyo cash equity open")
rule("tokyo_open", S0, S1, "09:00", TK, "mcal:JPX", "document", JPX)
kind("tokyo_lunch", "venue_session", "Tokyo Stock Exchange", TK, "all", "Tokyo morning session end")
rule(
    "tokyo_lunch",
    S0,
    "2011-11-18",
    "11:00",
    TK,
    "mcal:JPX",
    "partial",
    JPX,
    "Morning session ended 11:00 before 2011-11-21 (secondary sources)",
)
rule("tokyo_lunch", "2011-11-21", S1, "11:30", TK, "mcal:JPX", "document", JPX)
kind(
    "tokyo_afternoon",
    "venue_session",
    "Tokyo Stock Exchange",
    TK,
    "all",
    "Tokyo afternoon session start",
)
rule("tokyo_afternoon", S0, S1, "12:30", TK, "mcal:JPX", "document", JPX)
kind("tokyo_close", "venue_session", "Tokyo Stock Exchange", TK, "all", "Tokyo cash equity close")
rule("tokyo_close", S0, "2024-11-04", "15:00", TK, "mcal:JPX", "document", JPX)
rule(
    "tokyo_close",
    "2024-11-05",
    S1,
    "15:30",
    TK,
    "mcal:JPX",
    "document",
    "https://www.jpx.co.jp/english/corporate/news/news-releases/1030/20241105-01.html",
)
kind(
    "shanghai_open",
    "venue_session",
    "Shanghai Stock Exchange",
    SH,
    "all",
    "Shanghai cash equity open",
)
rule("shanghai_open", S0, S1, "open", SH, "mcal:SSE", "library", LIB)
kind(
    "shanghai_close",
    "venue_session",
    "Shanghai Stock Exchange",
    SH,
    "all",
    "Shanghai cash equity close",
)
rule("shanghai_close", S0, S1, "close", SH, "mcal:SSE", "library", LIB)
kind(
    "hongkong_open",
    "venue_session",
    "Hong Kong Exchanges",
    "Asia/Hong_Kong",
    "all",
    "Hong Kong cash equity open",
)
rule("hongkong_open", S0, S1, "open", "Asia/Hong_Kong", "mcal:HKEX", "library", LIB)
kind(
    "hongkong_close",
    "venue_session",
    "Hong Kong Exchanges",
    "Asia/Hong_Kong",
    "all",
    "Hong Kong cash equity close",
)
rule("hongkong_close", S0, S1, "close", "Asia/Hong_Kong", "mcal:HKEX", "library", LIB)
kind(
    "bond_market_close",
    "venue_session",
    "SIFMA",
    NY,
    "rates",
    "US bond market recommended close, including early closes",
)
rule(
    "bond_market_close",
    S0,
    S1,
    "close",
    NY,
    "mcal:SIFMA_US",
    "library",
    "https://www.sifma.org/resources/general/us-holiday-archive/",
)
SHFE = "https://www.shfe.com.cn/eng/reports/CalendarHolidays/TradingHours/"
kind(
    "shfe_day_open",
    "venue_session",
    "Shanghai Futures Exchange",
    SH,
    "metals",
    "Shanghai futures day session open",
)
rule(
    "shfe_day_open",
    S0,
    S1,
    "09:00",
    SH,
    "mcal:SSE",
    "partial",
    SHFE,
    "Open days taken from the Shanghai equity calendar",
)
kind(
    "shfe_close",
    "venue_session",
    "Shanghai Futures Exchange",
    SH,
    "metals",
    "Shanghai futures day session close",
)
rule(
    "shfe_close",
    S0,
    S1,
    "15:00",
    SH,
    "mcal:SSE",
    "partial",
    SHFE,
    "Open days taken from the Shanghai equity calendar",
)
kind(
    "shfe_night_open",
    "venue_session",
    "Shanghai Futures Exchange",
    SH,
    "metals",
    "Shanghai gold and silver night session open, from 2013-07-05",
)
rule(
    "shfe_night_open",
    "2013-07-05",
    S1,
    "night",
    SH,
    "mcal:SHFE_AU",
    "partial",
    SHFE,
    "Evenings with a night session from the library's SHFE gold calendar "
    "(no session before a holiday or during the 2020 suspension)",
)

# --- Benchmarks and fixes.
kind(
    "wmr_fix",
    "fix",
    "WM/Refinitiv",
    LN,
    "fx metals",
    "London 16:00 spot FX fix (window 15:57:30-16:02:30 from 2015-02-15)",
)
rule("wmr_fix", S0, S1, "16:00", LN, "globex:fx", "document", "wmr-2015")
kind(
    "ecb_reference_rate",
    "fix",
    "ECB",
    BE,
    "6E 6B 6S",
    "ECB euro reference rate fixing; TARGET closing days are removed by dated rows",
)
rule(
    "ecb_reference_rate",
    S0,
    S1,
    "14:15",
    BE,
    "weekdays",
    "document",
    "https://www.ecb.europa.eu/press/pr/date/2015/html/pr151207.ga.html",
)
LBMA = "https://www.lbma.org.uk/prices-and-data/lbma-gold-price/lbma-gold-price"
for event, clock, start, source, label in (
    ("lbma_gold_am", "10:30", "2015-03-20", LBMA, "gold morning"),
    ("lbma_gold_pm", "15:00", "2015-03-20", LBMA, "gold afternoon"),
    (
        "lbma_silver",
        "12:00",
        "2014-08-15",
        "https://www.cmegroup.com/media-room/press-releases/2014/8/15/lbma_silver_pricelaunchesnewerainpricingpreciousmetals.html",
        "silver",
    ),
    (
        "lbma_platinum_am",
        "09:45",
        "2014-12-01",
        "https://www.lbma.org.uk/articles/lbma-platinum-and-palladium-prices",
        "platinum morning",
    ),
    (
        "lbma_platinum_pm",
        "14:00",
        "2014-12-01",
        "https://www.lbma.org.uk/articles/lbma-platinum-and-palladium-prices",
        "platinum afternoon",
    ),
):
    kind(
        event,
        "fix",
        "LBMA",
        LN,
        "metals",
        f"London {label} price auction, and the fixing it replaced on {start}",
    )
    before = (
        __import__("datetime").date.fromisoformat(start) - __import__("datetime").timedelta(days=1)
    ).isoformat()
    rule(
        event,
        S0,
        before,
        clock,
        LN,
        "mcal:LSE",
        "partial",
        source,
        "Earlier London fixing at the same time; not separately verified",
    )
    rule(event, start, S1, clock, LN, "mcal:LSE", "document", source)
kind("tokyo_fix", "fix", "Tokyo banks", TK, "6J", "Tokyo 09:55 fixing (market convention)")
rule(
    "tokyo_fix",
    S0,
    S1,
    "09:55",
    TK,
    "mcal:JPX",
    "partial",
    "https://www.nber.org/papers/w22820",
    "Convention, no rulebook",
)
kind("ny_option_cut", "fix", "FX options", NY, "fx", "New York 10:00 FX option expiry cut")
rule(
    "ny_option_cut",
    S0,
    S1,
    "10:00",
    NY,
    "globex:fx",
    "document",
    "https://www.cmegroup.com/education/lessons/fx-options-expiration-time-change.html",
)
kind(
    "ptax_window",
    "fix",
    "Banco Central do Brasil",
    SP,
    "6L",
    "Start of each PTAX consultation window; the rate is published with the last",
)
for clock in ("10:00", "11:00", "12:00", "13:00"):
    rule(
        "ptax_window",
        "2011-07-01",
        S1,
        clock,
        SP,
        "mcal:BMF",
        "document",
        "https://www.bcb.gov.br/pre/normativos/circ/2010/pdf/circ_3506_v2_l.pdf",
        "Two-minute consultation starting at a random time within ten minutes",
    )
kind(
    "ice_brent_settle",
    "fix",
    "ICE Futures Europe",
    NY,
    "CL",
    "ICE Brent settlement (19:28-19:30 London, kept on New York time when clocks differ)",
)
rule(
    "ice_brent_settle",
    S0,
    "2020-12-31",
    "14:30",
    NY,
    "globex:energy",
    "partial",
    "https://www.ice.com/publicdocs/circulars/26022.pdf",
    "Handling of the clock-change weeks before 2021 was not checked",
)
rule(
    "ice_brent_settle",
    "2021-01-01",
    S1,
    "14:30",
    NY,
    "globex:energy",
    "document",
    "https://www.ice.com/publicdocs/circulars/26022.pdf",
)
kind(
    "cot_report",
    "positions_report",
    "CFTC",
    NY,
    "all",
    "Commitments of Traders report; holiday and shutdown delays are not modelled",
)
rule(
    "cot_report",
    S0,
    S1,
    "15:30",
    NY,
    "mcal:NYSE",
    "partial",
    "https://www.cftc.gov/MarketReports/CommitmentsofTraders/ReleaseSchedule/index.htm",
    weekdays="5",
)

# --- Dated series (no rule). Coverage is set by the assembler from the collected files.
DATED = [
    ("fomc_statement", "central_bank", "Federal Reserve", NY, "all", "FOMC statement"),
    ("fomc_press", "central_bank", "Federal Reserve", NY, "all", "FOMC press conference start"),
    ("fomc_minutes", "central_bank", "Federal Reserve", NY, "all", "FOMC minutes"),
    ("us_employment", "macro_release", "BLS", NY, "all", "Employment Situation"),
    ("us_cpi", "macro_release", "BLS", NY, "all", "Consumer Price Index"),
    ("us_ppi", "macro_release", "BLS", NY, "all", "Producer Price Index"),
    ("us_jolts", "macro_release", "BLS", NY, "all", "Job Openings and Labor Turnover"),
    ("us_eci", "macro_release", "BLS", NY, "all", "Employment Cost Index"),
    ("us_import_prices", "macro_release", "BLS", NY, "all", "Import and Export Price Indexes"),
    ("us_productivity", "macro_release", "BLS", NY, "all", "Productivity and Costs"),
    (
        "treasury_coupon_auction",
        "treasury_auction",
        "US Treasury",
        NY,
        "rates equity fx metals",
        "Close of competitive bidding for notes, bonds, TIPS and FRNs",
    ),
    (
        "treasury_bill_auction",
        "treasury_auction",
        "US Treasury",
        NY,
        "rates",
        "Close of competitive bidding for bills",
    ),
]
for event, category, venue, zone, scope, description in DATED:
    kind(event, category, venue, zone, scope, description)

with (REF / "event_types.csv").open("w", newline="") as f:
    w = csv.writer(f, lineterminator="\n")
    w.writerow(
        [
            "event",
            "category",
            "venue",
            "zone",
            "scope",
            "scheduled",
            "covered_from",
            "covered_through",
            "description",
        ]
    )
    w.writerows(types)
with (REF / "event_rules.csv").open("w", newline="") as f:
    w = csv.writer(f, lineterminator="\n")
    w.writerow(
        [
            "event",
            "valid_from",
            "valid_through",
            "weekdays",
            "local_time",
            "zone",
            "calendar",
            "evidence",
            "source",
            "note",
        ]
    )
    w.writerows(rules)
print(len(types), "event types", len(rules), "rules")
