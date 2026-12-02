"""Assemble the reference calendar files from the intermediate build outputs.

Usage: assemble.py REFERENCE_DIR
"""

import collections
import csv
import hashlib
import importlib.util
import json
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

REF = Path(sys.argv[1])
BASE = Path.home() / "tmp_trading/calendar-build"
OUT = BASE / "out"
DL = Path.home() / "tmp_trading/cme-research/dl"
DAY = timedelta(days=1)
HEAD = ["event", "local_date", "local_time", "zone", "status", "precision", "source", "note"]
NY, CH = "America/New_York", "America/Chicago"


def write(path, header, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)


def read(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def sha(name):
    p = DL / name
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else ""


spec = importlib.util.spec_from_file_location(
    "contract_terms", Path(__file__).with_name("contract_terms.py")
)
terms = importlib.util.module_from_spec(spec)
spec.loader.exec_module(terms)

# ---------------------------------------------------------------- sources
sources = [
    [
        "cme-specs-201007",
        "https://www.cmegroup.com/trading/",
        "https://web.archive.org/web/20100715/http://www.cmegroup.com/trading/",
        "2026-12-01",
        sha("es2010.html"),
        "Contract specification pages as archived in July 2010 (hash of the E-mini S&P page): hours, pit sessions, contract size",
    ],
    [
        "cme-globex-20110919",
        "https://www.cmegroup.com/tools-information/lookups/advisories/electronic-trading/20110919.html",
        "",
        "2026-12-01",
        sha("gn20110919.html"),
        "CBOT Treasury Globex open moves from 17:30 to 17:00 Chicago for trade date 2011-10-03",
    ],
    [
        "cme-chadv12-423",
        "https://www.cmegroup.com/tools-information/lookups/advisories/clearing/Chadv12-423.html",
        "",
        "2026-12-01",
        sha("chadv12-423.html"),
        "Equity index trading day ends 16:15 Chicago from trade date 2012-11-19",
    ],
    [
        "cme-globex-20150914",
        "https://www.cmegroup.com/tools-information/lookups/advisories/electronic-trading/20150914.html",
        "",
        "2026-12-01",
        sha("n20150914.html"),
        "16:00 Chicago close for CME and CBOT equity, NYMEX and COMEX from trade date 2015-09-21",
    ],
    [
        "comex-15-387",
        "https://www.cmegroup.com/market-regulation/files/15-387.pdf",
        "",
        "2026-11-30",
        "",
        "COMEX regular close moves from 16:15 to 16:00 Chicago, trade date 2015-09-21",
    ],
    [
        "cftc-21-244",
        "https://www.cftc.gov/filings/orgrules/rule061421cmedcm002.pdf",
        "",
        "2026-12-01",
        "",
        "Equity index 15:15-15:30 Chicago halt removed from trade date 2021-06-28",
    ],
    [
        "cme-rty-launch",
        "https://www.cmegroup.com/notices/electronic-trading/2017/04/eminirussell2000-20170410.pdf",
        "",
        "2026-12-01",
        "",
        "E-mini Russell 2000 launch on CME, first trade date 2017-07-10",
    ],
    [
        "cme-rulebook-258",
        "https://www.cmegroup.com/rulebook/files/S_5801.pdf",
        "",
        "2026-12-01",
        sha("s5801.pdf"),
        "Brazilian real futures: settlement synchronized to 16:00 Sao Paulo from 2011-06-20",
    ],
    [
        "cme-ser-8591",
        "https://www.cmegroup.com/notices/ser/2020/09/SER-8591.pdf",
        "",
        "2026-12-01",
        sha("ser8591.pdf"),
        "Equity index daily settlement moves from 15:15 to 15:00 Chicago for trade date 2020-10-26",
    ],
    [
        "nymex-settle-2015",
        "https://www.cftc.gov/filings/orgrules/rule060815nymexdcm001.pdf",
        "",
        "2026-12-01",
        sha("rule060815nymexdcm001.pdf"),
        "NYMEX energy settlement 14:28-14:30 New York, Globex-only from 2015-07-06",
    ],
    [
        "comex-settle-2017",
        "https://www.cftc.gov/filings/orgrules/rule092617comexdcm001.pdf",
        "",
        "2026-12-01",
        sha("rule092617comexdcm001.pdf"),
        "Metals settlement windows as harmonized 2017-10-23",
    ],
    [
        "nyse-moc-2019",
        "https://www.nyse.com/publicdocs/nyse/markets/nyse/NYSE_MOC_LOC_Cutoff_Time_Change.pdf",
        "",
        "2026-12-01",
        "",
        "NYSE closing imbalance publication moves from 15:45 to 15:50, planned for 2019-04-01",
    ],
    [
        "wmr-2015",
        "https://ECB.eu/paym/groups/pdf/fxcg/2015/1211/2015-11-12_WM_presentation.pdf",
        "",
        "2026-12-01",
        "",
        "WM/Reuters 16:00 London fix; five-minute window from 2015-02-15",
    ],
    [
        "cme-tick-6j",
        "https://www.cftc.gov/filings/ptc/ptc060515cmedcm001.pdf",
        "",
        "2026-12-01",
        "",
        "Japanese yen futures minimum tick halved from 2015-06-22",
    ],
    [
        "cme-tick-6e",
        "https://www.cftc.gov/filings/orgrules/rule122315cmedcm001.pdf",
        "",
        "2026-12-01",
        "",
        "Euro FX futures minimum tick halved from 2016-01-11",
    ],
    [
        "cme-tick-6s",
        "https://www.cftc.gov/filings/ptc/ptc051022cmedcm002.pdf",
        "",
        "2026-12-01",
        "",
        "Swiss franc futures minimum tick halved from 2022-05-02",
    ],
    [
        "cme-brl-calendar",
        "https://www.cmegroup.com/markets/fx/emerging-market/brazilian-real/calendar",
        "",
        "2026-12-02",
        "86d31b962ab7c1d51e4c57723193cb37d1a18c843d35618511cf719e0ae4d981",
        "CME Brazilian real futures calendar: first and last trade date of each listed month (hash of the page text as retrieved)",
    ],
    [
        "contract-rules",
        "https://www.cmegroup.com/rulebook/",
        "",
        "2026-12-01",
        "",
        "Last-trade and notice rules from CME, CBOT, NYMEX and COMEX rulebook chapters as restated in CFTC filings; each computed date was compared with the contract's last traded bar",
    ],
    [
        "cl-rule-2018",
        "https://www.cftc.gov/sites/default/files/filings/ptc/18/10/ptc102018nymexdcm002.pdf",
        "",
        "2026-12-01",
        "",
        "Crude oil termination of trading rule",
    ],
    [
        "index-rules",
        "https://www.lseg.com/content/dam/ftse-russell/en_us/documents/ground-rules/russell-us-equity-indexes-history-of-ground-rule-updates.pdf",
        "",
        "2026-12-01",
        "",
        "Russell reconstitution after the close on the fourth Friday of June; December reconstitution from 2026",
    ],
    [
        "opex-rule",
        "https://www.cboe.com/tradable_products/sp_500/spx_options/specifications/",
        "",
        "2026-12-01",
        "",
        "Standard options expire on the third Friday or the preceding business day when the exchange is closed",
    ],
    [
        "target-days",
        "https://www.ecb.europa.eu/press/pr/date/2000/html/pr001214_4.en.html",
        "",
        "2026-12-01",
        "",
        "TARGET closing days from 2002: 1 January, Good Friday, Easter Monday, 1 May, 25 and 26 December",
    ],
    [
        "library",
        "https://github.com/rsheftel/pandas_market_calendars",
        "",
        "2026-12-01",
        "",
        "Open days and session times from the pinned pandas-market-calendars release",
    ],
    [
        "bars",
        "",
        "",
        "2026-12-01",
        "",
        "Observed one-second outright bars in the Databento GLBX.MDP3 archive through 2026-08-30 UTC",
    ],
    [
        "cme-holiday-files",
        "https://www.cmegroup.com/tools-information/holiday-calendar/",
        "https://web.archive.org/web/2020/https://www.cmegroup.com/tools-information/holiday-calendar/",
        "2026-12-01",
        "",
        "CME Globex holiday schedule documents; each exception row names its file in the note",
    ],
    ["press", "", "", "2026-12-01", "", "Press reports of exchange outages; times are approximate"],
    [
        "sec-mwcb-2020",
        "https://www.sec.gov/files/rules/sro/nyse/2021/34-92428-ex3.pdf",
        "",
        "2026-12-01",
        "",
        "Market-wide circuit breaker halts of March 2020",
    ],
]
observations = Path(__file__).with_name("contract_observations.csv")
sources.append(
    [
        "native-contract-identities",
        "https://databento.com/docs/schemas/ohlcv",
        "",
        "2026-12-02",
        hashlib.sha256(observations.read_bytes()).hexdigest(),
        "Additional GLBX.MDP3 native contract identities through archive end; input lists source job IDs, UTC first and last prints.",
    ]
)
write(REF / "sources.csv", ["source", "url", "archive_url", "retrieved", "sha256", "note"], sources)

# ---------------------------------------------------------------- product terms (ticks checked against the bars)
E = "2027-12-31"
T = "Outright tick confirmed by the share of traded volume on the price grid, each month through 2026-08"
pt = [
    ["6B", "2010-06-07", E, "0.0001", "62500", "USD", "cme-specs-201007", T],
    ["6E", "2010-06-07", "2016-01-08", "0.0001", "125000", "USD", "cme-specs-201007", T],
    ["6E", "2016-01-11", E, "0.00005", "125000", "USD", "cme-tick-6e", T],
    ["6J", "2010-06-07", "2015-06-19", "0.000001", "12500000", "USD", "cme-specs-201007", T],
    ["6J", "2015-06-22", E, "0.0000005", "12500000", "USD", "cme-tick-6j", T],
    ["6L", "2010-06-07", E, "0.00005", "100000", "USD", "cme-specs-201007", T],
    ["6S", "2010-06-07", "2022-04-29", "0.0001", "125000", "USD", "cme-specs-201007", T],
    ["6S", "2022-05-02", E, "0.00005", "125000", "USD", "cme-tick-6s", T],
    ["CL", "2010-06-07", E, "0.01", "1000", "USD", "cme-specs-201007", T],
    ["ES", "2010-06-07", E, "0.25", "50", "USD", "cme-specs-201007", T],
    ["GC", "2010-06-07", E, "0.10", "100", "USD", "cme-specs-201007", T],
    ["NG", "2010-06-07", E, "0.001", "10000", "USD", "cme-specs-201007", T],
    ["NQ", "2010-06-07", E, "0.25", "20", "USD", "cme-specs-201007", T],
    ["PL", "2010-06-07", E, "0.10", "50", "USD", "cme-specs-201007", T],
    ["RTY", "2017-07-10", E, "0.10", "50", "USD", "cme-rty-launch", T],
    ["SI", "2010-06-07", E, "0.005", "5000", "USD", "cme-specs-201007", T],
    ["YM", "2010-06-07", E, "1", "5", "USD", "cme-specs-201007", T],
    ["ZN", "2010-06-07", E, "0.015625", "1000", "USD", "cme-specs-201007", T],
]
write(
    REF / "product_terms.csv",
    [
        "product",
        "valid_from",
        "valid_through",
        "tick_size",
        "multiplier",
        "currency",
        "source",
        "note",
    ],
    pt,
)

# ---------------------------------------------------------------- session exceptions
exceptions = (
    read(BASE / "exceptions-final.csv")
    if (BASE / "exceptions-final.csv").exists()
    else read(BASE / "exceptions-observed.csv")
)
write(
    REF / "session_exceptions.csv",
    list(exceptions[0].keys()),
    [list(r.values()) for r in exceptions],
)

# ---------------------------------------------------------------- contracts
NOTES = {
    "match": "Last bar within the hour before the last-trade time",
    "same_day": "Last bar on the last-trade day",
    "early": "Last bar before the last-trade day (thin trading)",
    "open": "Not expired at the end of the scanned bars",
    "none_past": "Listed by the product's month cycle; no bars in the archive",
    "none_future": "Listed by the product's month cycle; no bars by the end of the scan",
}
from strategy_core import reference_calendar as rc

comparison = {(r["product"], r["delivery"]): r for r in read(BASE / "contract-compare.csv")}
for observation in read(observations):
    root, delivery_month = observation["product"], observation["delivery"]
    key = (root, delivery_month)
    if comparison.get(key, {}).get("first_bar_utc"):
        sys.exit(f"Duplicate supplemental observation for {key}")
    y, m = map(int, delivery_month.split("-"))
    lt, tm = terms.last_trade(root, y, m)
    if lt <= terms.HORIZON:
        tm = terms.clamp(rc, root, lt, tm)
    end = rc.to_utc(datetime.fromisoformat(f"{lt}T{tm}"), CH)
    last = datetime.fromisoformat(observation["last_bar_utc"])
    if last > end:
        sys.exit(f"Supplemental observation after expiration: {key}")
    comparison[key] = dict(
        observation,
        rule_last_trade=str(lt),
        rule_time_ct=tm,
        **{"class": "early" if str(lt) < "2026-11-30" else "open"},
    )
rows, expiry = [], []
for r in comparison.values():
    root = r["product"]
    y, m = map(int, r["delivery"].split("-"))
    clock = r["rule_time_ct"]
    fn = terms.first_notice(root, y, m)
    basis = "rule+observed" if r["class"] in ("match", "same_day") else "rule"
    last_obs = r["last_bar_utc"][:10] if r["class"] in ("match", "same_day", "early") else ""
    source = "cl-rule-2018" if root == "CL" else "contract-rules"
    note = NOTES[r["class"]]
    if (root, y, m) in terms.CME_LISTED:
        if r["rule_last_trade"] != terms.CME_LISTED[(root, y, m)].isoformat():
            sys.exit(f"{root} {r['delivery']}: rerun contract_terms.py, its output is stale")
        basis, source = "document", "cme-brl-calendar"
        note = "Date listed on CME's contract calendar, which differs from the month-end rule"
    rows.append(
        [
            root,
            r["delivery"],
            r["symbol"],
            r["first_bar_utc"][:10],
            last_obs,
            r["rule_last_trade"],
            clock,
            CH,
            fn.isoformat() if fn else "",
            basis,
            source,
            note,
        ]
    )
    expiry.append(
        [
            f"last_trade_{root.lower()}",
            r["rule_last_trade"],
            clock,
            CH,
            "scheduled",
            "exact",
            source,
            f"{r['symbol']} {r['delivery']}",
        ]
    )
    if fn:
        expiry.append(
            [
                f"first_notice_{root.lower()}",
                fn.isoformat(),
                "00:00",
                CH,
                "scheduled",
                "approx",
                "contract-rules",
                f"{r['symbol']} {r['delivery']}: first notice day (date-level event, marked at midnight)",
            ]
        )
rows.sort(key=lambda r: (r[0], r[1]))
write(
    REF / "contracts.csv",
    [
        "product",
        "delivery_month",
        "symbol",
        "first_observed",
        "last_observed",
        "last_trade",
        "last_trade_time",
        "zone",
        "first_notice",
        "basis",
        "source",
        "note",
    ],
    rows,
)
write(REF / "event_dates/contract_dates.csv", HEAD, sorted(expiry, key=lambda r: (r[1], r[0])))

# The launch notice in the reviewed RTY source edition names these five expiries,
# including contracts still silent at launch. This is documentary listing evidence.
launch = json.loads(
    (Path(__file__).resolve().parents[2] / "docs/project/editions/rty-launch.json").read_text()
)
write(
    REF / "listings.csv",
    ["product", "delivery_month", "listed", "source"],
    [
        ("RTY", v["delivery_month"][:7], v["listed"], "cme-rty-launch")
        for v in launch["deliveries"].values()
    ],
)

# ---------------------------------------------------------------- computed index and benchmark dates
import pandas_market_calendars as mcal

OPEN = {d.date() for d in mcal.get_calendar("NYSE").valid_days("2010-01-01", "2028-01-31")}


def third_friday(y, m):
    d = date(y, m, 1)
    d += timedelta(days=(4 - d.weekday()) % 7 + 14)
    while d not in OPEN:
        d -= DAY
    return d


def easter(year):  # Gregorian (anonymous algorithm)
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    return date(year, month, (h + l - 7 * m + 114) % 31 + 1)


idx = []
for y in range(2010, 2028):
    for m in range(1, 13):
        d = third_friday(y, m)
        if not date(2010, 6, 7) <= d <= date(2027, 12, 31):
            continue
        idx.append(
            [
                "equity_opex",
                d.isoformat(),
                "09:30",
                NY,
                "scheduled",
                "exact",
                "opex-rule",
                "Monthly option expiration day, marked at the opening settlement"
                + ("; quarterly futures and options expiry" if m % 3 == 0 else ""),
            ]
        )
        if m % 3 == 0:
            idx.append(
                [
                    "sp_rebalance",
                    d.isoformat(),
                    "16:00",
                    NY,
                    "scheduled",
                    "approx",
                    "index-rules",
                    "S&P quarterly rebalance takes effect after this close (by rule)",
                ]
            )
        if m == 12:
            idx.append(
                [
                    "nasdaq100_reconstitution",
                    d.isoformat(),
                    "16:00",
                    NY,
                    "scheduled",
                    "approx",
                    "https://www.nasdaq.com/press-release/the-nasdaq-100-index-special-rebalance-to-be-effective-july-24-2023-2023-07-07",
                    "Annual reconstitution takes effect after this close (by rule)",
                ]
            )
    j = date(y, 6, 1)
    j += timedelta(days=(4 - j.weekday()) % 7 + 21)
    if j >= date(2010, 6, 7):
        idx.append(
            [
                "russell_reconstitution",
                j.isoformat(),
                "16:00",
                NY,
                "scheduled",
                "exact" if y in (2019, 2021, 2023, 2024) else "approx",
                "index-rules",
                "Takes effect after this close (fourth Friday of June)",
            ]
        )
idx.append(
    [
        "russell_reconstitution",
        "2026-12-11",
        "16:00",
        NY,
        "scheduled",
        "exact",
        "https://www.lseg.com/en/media-centre/press-releases/ftse-russell/2026/ftse-russell-announces-december-2026-russell-us-indexes-reconstitution-schedule",
        "First December reconstitution",
    ]
)
idx.append(
    [
        "nasdaq100_reconstitution",
        "2023-07-24",
        "09:30",
        NY,
        "scheduled",
        "exact",
        "https://www.nasdaq.com/press-release/the-nasdaq-100-index-special-rebalance-to-be-effective-july-24-2023-2023-07-07",
        "Special rebalance effective before this open",
    ]
)
write(REF / "event_dates/index_events.csv", HEAD, sorted(idx, key=lambda r: (r[1], r[0])))
target = []
for y in range(2010, 2028):
    e = easter(y)
    for d in (date(y, 1, 1), e - 2 * DAY, e + DAY, date(y, 5, 1), date(y, 12, 25), date(y, 12, 26)):
        if d.weekday() < 5 and d >= date(2010, 6, 7):
            target.append(
                [
                    "ecb_reference_rate",
                    d.isoformat(),
                    "14:15",
                    "Europe/Berlin",
                    "cancelled",
                    "exact",
                    "target-days",
                    "TARGET closing day: no reference rate",
                ]
            )
write(REF / "event_dates/target_closing_days.csv", HEAD, sorted(target, key=lambda r: r[1]))

# ---------------------------------------------------------------- unscheduled events
U = [
    [
        "globex_halt",
        "2014-08-24",
        "17:00",
        CH,
        "unscheduled",
        "exact",
        "bars",
        "Sunday open delayed; all five product groups silent until 21:00",
    ],
    [
        "globex_resume",
        "2014-08-24",
        "21:00",
        CH,
        "unscheduled",
        "exact",
        "bars",
        "Delayed Sunday open",
    ],
    [
        "globex_halt",
        "2018-04-29",
        "17:00",
        CH,
        "unscheduled",
        "exact",
        "bars",
        "Sunday open delayed; all five product groups silent until 17:30",
    ],
    [
        "globex_resume",
        "2018-04-29",
        "17:30",
        CH,
        "unscheduled",
        "exact",
        "bars",
        "Delayed Sunday open",
    ],
    [
        "globex_halt",
        "2019-02-26",
        "18:40",
        CH,
        "unscheduled",
        "approx",
        "bars",
        "Globex outage; last bars between 18:40 and 18:45 by product (press: 18:39)",
    ],
    [
        "globex_resume",
        "2019-02-26",
        "21:45",
        CH,
        "unscheduled",
        "exact",
        "bars",
        "End of the outage",
    ],
    [
        "globex_halt",
        "2025-11-27",
        "20:44",
        CH,
        "unscheduled",
        "approx",
        "bars",
        "Data-centre outage; last bars between 20:44 and 20:49 by product (press: about 20:40)",
    ],
    [
        "globex_resume",
        "2025-11-28",
        "07:30",
        CH,
        "unscheduled",
        "exact",
        "bars",
        "End of the outage",
    ],
    [
        "metals_halt",
        "2026-02-25",
        "12:00:02",
        CH,
        "unscheduled",
        "approx",
        "bars",
        "Metals halted (press: 12:15); gold and silver silent from 12:00:02",
    ],
    ["metals_resume", "2026-02-25", "13:45", CH, "unscheduled", "exact", "bars", "Metals reopened"],
    [
        "us_circuit_breaker",
        "2020-03-09",
        "09:34:13",
        NY,
        "unscheduled",
        "exact",
        "sec-mwcb-2020",
        "Level 1 market-wide halt at 09:34:13 for 15 minutes",
    ],
    [
        "us_circuit_breaker",
        "2020-03-12",
        "09:35:44",
        NY,
        "unscheduled",
        "exact",
        "sec-mwcb-2020",
        "Level 1 market-wide halt at 09:35:44 for 15 minutes",
    ],
    [
        "us_circuit_breaker",
        "2020-03-16",
        "09:30:01",
        NY,
        "unscheduled",
        "exact",
        "sec-mwcb-2020",
        "Level 1 market-wide halt at 09:30:01 for 15 minutes",
    ],
    [
        "us_circuit_breaker",
        "2020-03-18",
        "12:56:17",
        NY,
        "unscheduled",
        "exact",
        "sec-mwcb-2020",
        "Level 1 market-wide halt at 12:56:17 for 15 minutes",
    ],
]
write(REF / "event_dates/unscheduled.csv", HEAD, U)

# ---------------------------------------------------------------- holiday settlement times
import glob

special = {}
for path in sorted(glob.glob(str(BASE / "collected/cme-holidays/settlements-*.csv"))):
    for r in read(path):
        if not r["local_time"] or not r["local_date"]:
            continue
        product, note = r["product"].lower(), (r["note"] + " " + r["product"]).lower()
        if r["group"] == "equity":
            regime = "15:15" if r["local_date"] < "2020-10-26" else "15:00"
            other = "15:00" if regime == "15:15" else "15:15"
            if other in product:
                continue
            events = ["settle_equity"]
        elif r["group"] == "energy":
            events = ["settle_energy"]
        elif r["group"] == "metals":
            events = [
                e
                for k, e in (
                    ("gold", "settle_gold"),
                    ("silver", "settle_silver"),
                    ("platinum", "settle_platinum"),
                )
                if k in product
            ]
            events = events or ["settle_gold", "settle_silver", "settle_platinum"]
        elif r["group"] == "rates":
            # Rows for other contracts (2-, 3- and 5-year notes, Yield futures) name them in
            # `product`; a footnote about them in `note` leaves the group's own time.
            if "not the 10-year note" in product:
                continue
            events = ["settle_rates"]
        elif r["group"] == "fx":
            events = ["settle_fx", "settle_6l"]  # the notices' "FX Products" include 6L
        else:
            continue
        for e in events:
            key = (e, r["local_date"])
            row = [
                e,
                r["local_date"],
                r["local_time"],
                r["zone"],
                "scheduled",
                "exact",
                "cme-holiday-files",
                f"Holiday settlement time: {r['document']}",
            ]
            if key not in special or row[2] < special[key][2]:
                special[key] = row
write(
    REF / "event_dates/holiday_settlements.csv",
    HEAD,
    [special[k] for k in sorted(special, key=lambda k: (k[1], k[0]))],
)

# ---------------------------------------------------------------- collected dated series
for name in ("fomc.csv", "us_bls.csv", "treasury_auctions.csv"):
    write(REF / "event_dates" / name, HEAD, [list(r.values()) for r in read(OUT / name)])
EXTRA = OUT / "collected"
if EXTRA.exists():
    for path in sorted(EXTRA.glob("*.csv")):
        write(REF / "event_dates" / path.name, HEAD, [list(r.values()) for r in read(path)])

# ---------------------------------------------------------------- event types and rules
subprocess.run(
    [sys.executable, str(Path(__file__).with_name("build_events.py")), str(REF)], check=True
)
types = read(REF / "event_types.csv")
have = {t["event"] for t in types}
extra_types = [
    (
        "equity_opex",
        "index_event",
        "US options exchanges",
        NY,
        "equity",
        1,
        "Monthly equity and index option expiration day",
    ),
    (
        "sp_rebalance",
        "index_event",
        "S&P Dow Jones Indices",
        NY,
        "equity",
        1,
        "S&P quarterly index rebalance",
    ),
    (
        "nasdaq100_reconstitution",
        "index_event",
        "Nasdaq",
        NY,
        "NQ equity",
        1,
        "Nasdaq-100 annual reconstitution and special rebalances",
    ),
    (
        "russell_reconstitution",
        "index_event",
        "FTSE Russell",
        NY,
        "RTY equity",
        1,
        "Russell US index reconstitution",
    ),
    (
        "globex_halt",
        "market_halt",
        "CME Globex",
        CH,
        "all",
        0,
        "Start of an unscheduled Globex halt or delayed open",
    ),
    (
        "globex_resume",
        "market_halt",
        "CME Globex",
        CH,
        "all",
        0,
        "End of an unscheduled Globex halt",
    ),
    ("metals_halt", "market_halt", "CME Globex", CH, "metals", 0, "Start of a metals-only halt"),
    ("metals_resume", "market_halt", "CME Globex", CH, "metals", 0, "End of a metals-only halt"),
    (
        "us_circuit_breaker",
        "market_halt",
        "US equity markets",
        NY,
        "equity",
        0,
        "Market-wide circuit breaker halt",
    ),
]
for root in [
    "6B",
    "6E",
    "6J",
    "6L",
    "6S",
    "CL",
    "ES",
    "GC",
    "NG",
    "NQ",
    "PL",
    "RTY",
    "SI",
    "YM",
    "ZN",
]:
    extra_types.append(
        (
            f"last_trade_{root.lower()}",
            "contract_expiry",
            "CME Group",
            CH,
            root,
            1,
            f"Last trade of each {root} delivery month",
        )
    )
    if root in ("GC", "SI", "PL", "ZN"):
        extra_types.append(
            (
                f"first_notice_{root.lower()}",
                "first_notice",
                "CME Group",
                CH,
                root,
                1,
                f"First notice day of each {root} delivery month",
            )
        )
REGISTRY = Path(__file__).with_name("extra_event_types.csv")
if REGISTRY.exists():
    for r in read(REGISTRY):
        extra_types.append(
            (
                r["event"],
                r["category"],
                r["venue"],
                r["zone"],
                r["scope"],
                int(r["scheduled"]),
                r["description"],
            )
        )
for e in extra_types:
    if e[0] not in have:
        types.append(
            dict(
                zip(
                    ["event", "category", "venue", "zone", "scope", "scheduled", "description"],
                    e,
                    strict=False,
                )
            )
            | {"covered_from": "", "covered_through": ""}
        )
# coverage of dated series = first and last dated row, unless a wider published horizon is declared
HORIZON = {
    "us_circuit_breaker": ("2010-06-07", "2026-11-30"),
    "globex_halt": ("2010-06-07", "2026-08-30"),
    "globex_resume": ("2010-06-07", "2026-08-30"),
    "metals_halt": ("2010-06-07", "2026-08-30"),
    "metals_resume": ("2010-06-07", "2026-08-30"),
    "russell_reconstitution": ("2010-06-07", "2026-12-31"),
    "nasdaq100_reconstitution": ("2010-06-07", "2027-12-31"),
}
# Every listed delivery month with a last trade through 2027-12-31 is present; later rows
# are contracts that already trade, and are not a complete series.
# They start on the local date of the product's first session open (the Sunday evening
# before its first trade date), so the countdown to its first expiry counts from the open.
starts = {
    r["product"]: (date.fromisoformat(r["sessions_from"]) - timedelta(days=1)).isoformat()
    for r in read(REF / "products.csv")
}
for row in expiry:
    start = min(r[1] for r in expiry if r[0] == row[0])
    product = next(p for p in starts if row[0].endswith("_" + p.lower()))
    HORIZON[row[0]] = (min(start, starts[product]), "2027-12-31")
spans = collections.defaultdict(lambda: ["9999", "0000"])
for path in sorted((REF / "event_dates").glob("*.csv")):
    for r in read(path):
        s = spans[r["event"]]
        s[0] = min(s[0], r["local_date"])
        s[1] = max(s[1], r["local_date"])
rules = {r["event"] for r in read(REF / "event_rules.csv")}
for t in types:
    e = t["event"]
    if e in HORIZON:
        t["covered_from"], t["covered_through"] = HORIZON[e]
    elif e in spans and e not in rules:
        t["covered_from"], t["covered_through"] = spans[e]
write(
    REF / "event_types.csv",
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
    ],
    [
        [
            t[k]
            for k in (
                "event",
                "category",
                "venue",
                "zone",
                "scope",
                "scheduled",
                "covered_from",
                "covered_through",
                "description",
            )
        ]
        for t in types
    ],
)
print(
    "assembled",
    len(types),
    "event types;",
    sum(1 for _ in (REF / "event_dates").glob("*.csv")),
    "dated files",
)
