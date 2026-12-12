# Reference calendar: sessions, events and contract dates

The reference calendar stores every time the backtest needs for the 15 products: scheduled Globex sessions, recurring market events, dated releases and meetings, and each contract's last-trade and notice dates. It covers trade dates from June 7, 2010. It implements the storage and most of the collection in the [research checklist](event-calendar-plan.md), and advances Steps 1 and 3 of the [conversion plan](plan.md).

## How events reach the model

Each event type becomes two inputs at every decision: the time since its previous occurrence and the time until its next scheduled one. The model sees only the nearest occurrence on each side of each type. Nothing tracks when a schedule became public. Paul set this on December 1, 2026, replacing the earlier plan to gate every schedule by its publication time.

Two things follow:

- An **unscheduled** occurrence (an outage, an emergency rate cut, a circuit-breaker halt) never supplies a countdown, since nobody could have counted down to it. It counts as the previous occurrence once it has happened.
- A release that was postponed is recorded on the date it was actually published. In the days before a postponement was announced, the countdown therefore already points at the later date. This touches the government-shutdown months of 2013, 2018–19 and 2025–26 and is accepted.

Three functions in `reference_calendar` return these inputs for an array of decision times:

| Function | Event type |
| --- | --- |
| `distances(ends_ns, event)` | One named event, such as `fomc_statement` or `eia_petroleum` |
| `category_distances(ends_ns, category, product)` | The nearest event of a category that applies to the product, such as any central-bank decision |
| `session_distances(product, ends_ns)` | The product's own session open and close |

Values are seconds. They are missing outside an event's covered range and before a product has sessions. Scaling and capping them for the model is not done here.

## Where the times live

The source of truth is a set of CSV files in [`lib/strategy-core/src/strategy_core/reference/`](../../lib/strategy-core/src/strategy_core/reference). Every time is a local wall-clock time with an IANA zone. [`reference_calendar.py`](../../lib/strategy-core/src/strategy_core/reference_calendar.py) resolves them to UTC with the pinned tzdata release and refuses a local time that a clock change skips or repeats.

| File | One row is | Key columns |
| --- | --- | --- |
| `products.csv` | A product | Exchange, session group, first trade date with sessions |
| `product_terms.csv` | A tick and multiplier regime | Product, effective dates, tick size, multiplier |
| `session_templates.csv` | A regular weekly segment for a group and era | Trade-date weekdays, open and close day offset and local time, zone |
| `session_exceptions.csv` | A dated segment that replaces the template for one trade date, or a closed day | Scope, trade date, local open and close, kind, evidence |
| `event_types.csv` | A named event | Category, venue, zone, products it applies to, whether it is scheduled, covered date range |
| `event_rules.csv` | A recurring time for an event and era | Local time or an `open`/`close` anchor, zone, gating calendar, evidence |
| `event_dates/*.csv` | A dated occurrence | Event, local date and time, zone, status, time precision |
| `listings.csv` | A documented delivery listing | Product, delivery month, first listed trade date, source |
| `contracts.csv` | A delivery month | Last trade date and local time, first notice, first and last observed bar date |
| `sources.csv` | A document | URL, archive URL, retrieval date, SHA-256 where the file was saved |

How the pieces combine:

- **Sessions.** A product uses its group's template (equity, FX, energy, metals, rates) unless its trade date has exception rows. A product-level row overrides a group row. Segments on a holiday without clearing carry the next clearing trade date. A Good Friday session keeps Friday.
- **Recurring events.** A rule applies on its weekdays when its gate allows: `weekdays`, an open day of a library calendar (`mcal:NYSE`), an instant inside a group's scheduled session (`globex:metals`), or an instant inside a session that clears on that date (`clearing:metals`, used by settlements and pit hours, so a bank holiday with Globex trading has none). An unknown gate is an error. An `open` or `close` anchor follows that venue's actual hours, so an early close moves the event, and a fixed time after an early close disappears. A `night` anchor takes the evening open of a venue whose sessions start the day before (the Shanghai night open from the library's SHFE gold calendar, which drops pre-holiday evenings and the 2020 suspension).
- **Dated rows override rules.** A dated row replaces the rule for that event and local date. A `cancelled` row removes the occurrence.
- **Coverage.** Each event has a covered date range. Outside it both distances are missing, so an unknown period never reads as "no event".

`rc.edition()` is a digest of every file, the resolver and the calendar packages. A change to any of them is a new edition.

## Using the calendar

Read times through the resolver or the database copy. Do not parse the CSV files directly: rules, dated overrides, gates and zone conversion are applied by the resolver.

### From Python

`strategy_core.reference_calendar` needs no database or network. Instants are UTC. Each record also carries the local wall time and its zone.

```python
from datetime import UTC, date, datetime

import numpy as np
from strategy_core import reference_calendar as rc

# Scheduled segments of a product, by trade date.
for s in rc.segments("ES", date(2021, 11, 24), date(2021, 11, 29)):
    print(s.trade_date, s.open_local, s.close_local, s.zone, s.open, s.close, s.kind)

# Which events apply to a product, and one event's occurrences by local date.
names = [e for e in rc.event_types() if rc.applies(e, "ZN")]
for o in rc.occurrences("fomc_statement", date(2021, 11, 1), date(2021, 12, 31)):
    print(o.local, o.zone, o.at, o.status, o.precision)

# Model inputs for decision times given as UTC nanoseconds.
ends = np.array([int(datetime(2021, 11, 3, 13, tzinfo=UTC).timestamp()) * rc.NS])
since, until = rc.distances(ends, "fomc_statement")  # 3,610,800 s and 18,000 s
since, until = rc.category_distances(ends, "macro_release", "ZN")  # 2,700 s and 3,600 s
clocks = rc.session_distances("ZN", ends)  # open_since, open_until, close_since, close_until
```

`rc.event_types()` lists every event with its category, zone and scope. `rc.coverage(event)` gives the local-date range inside which its distances are defined. `rc.contracts()` returns the delivery months. `rc.edition()` identifies the files in use: record it with any dataset built through the resolver. A dataset read from PostgreSQL records the database edition instead (below).

### From the command line

```sh
uv run research calendar check                                   # validate every file, print counts
uv run research calendar sessions --product ES --start 2021-11-24 --end 2021-11-29
uv run research calendar events --product ZN --start 2021-11-03 --end 2021-11-03
uv run research calendar events --event fomc_statement --start 2020-01-01 --end 2020-12-31
uv run research calendar load                                    # store this edition in PostgreSQL
```

`sessions` and `events` print JSON Lines. `check` exits with an error when it finds a problem. Without `--start` and `--end`, `check` and `load` cover every trade date in the files (June 7, 2010 to December 31, 2027). Always load the full range into the shared database: an edition is stored once, and loading it again for a different range is refused. A range limits the stored sessions only; occurrences cover each event's whole range.

### From PostgreSQL

`load` applies any pending migrations (0019 creates the calendar tables) and writes one immutable edition to the `trading1s` database. The first edition was loaded on December 2, 2026. The files stay the source of truth: the tables are a copy for queries and the UI, and are never edited by hand.

| Table | One row is | Columns to know |
| --- | --- | --- |
| `market.calendar_edition` | A loaded edition | `edition`, `loaded_at`, `first_date`, `last_date`, package versions |
| `market.calendar_product` | A product | `product`, `session_group`, `sessions_from` |
| `market.calendar_product_term` | A tick and multiplier regime | `valid_from`, `valid_through`, `tick_size`, `multiplier` |
| `market.calendar_session` | A scheduled segment | `trade_date`, `segment`, `opens_at`, `closes_at`, `open_local`, `close_local`, `zone`, `kind`, `evidence` |
| `market.calendar_event` | An event type | `event`, `category`, `zone`, `scope`, `scheduled`, `covered_from`, `covered_through` |
| `market.calendar_occurrence` | A resolved occurrence | `event`, `occurs_at`, `local_at`, `zone`, `status`, `time_precision`, `source` |
| `market.calendar_listing` | A documented delivery listing | `delivery_month`, `listed`, `source` |
| `market.calendar_contract` | A delivery month | `delivery_month`, `symbol`, `last_trade_at`, `last_trade_local`, `first_notice`, `basis` |
| `market.calendar_source` | A document | `source`, `url`, `retrieved`, `sha256` |

Every table is keyed by `edition`. `opens_at`, `closes_at`, `occurs_at` and `last_trade_at` are instants (`timestamptz`). The `_local` columns are wall times in the row's `zone`. Pick one edition in every query, normally the latest. For a dataset, read the edition once, use that value in every query and record it: a corrected edition reaches the database only when it is loaded after its merge, so `rc.edition()` from a checkout can differ from the latest stored one.

```sql
-- Scheduled segments around Thanksgiving 2021.
SELECT trade_date, segment, open_local, close_local, zone, kind, evidence
FROM market.calendar_session
WHERE edition = (SELECT edition FROM market.calendar_edition ORDER BY loaded_at DESC LIMIT 1)
  AND product = 'GC' AND trade_date BETWEEN '2021-11-24' AND '2021-11-29'
ORDER BY opens_at;

-- Every event that applies to ZN on one UTC day. An event applies when its scope names
-- the product, its session group, or "all".
SELECT o.occurs_at, o.event, e.category, o.local_at, o.zone, o.status
FROM market.calendar_occurrence o
JOIN market.calendar_event e USING (edition, event)
JOIN market.calendar_product p ON p.edition = o.edition AND p.product = 'ZN'
WHERE o.edition = (SELECT edition FROM market.calendar_edition ORDER BY loaded_at DESC LIMIT 1)
  AND e.scope && ARRAY['all', p.product, p.session_group]
  AND o.occurs_at >= '2021-11-03 00:00+00' AND o.occurs_at < '2021-11-04 00:00+00'
ORDER BY o.occurs_at, o.event;

-- The occurrences behind the two model inputs for one event at one decision time: the
-- previous occurrence of any status and the next scheduled one.
SELECT (SELECT max(occurs_at) FROM market.calendar_occurrence
        WHERE edition = c.edition AND event = 'fomc_statement' AND occurs_at <= c.at) AS previous,
       (SELECT min(occurs_at) FROM market.calendar_occurrence
        WHERE edition = c.edition AND event = 'fomc_statement' AND status = 'scheduled'
          AND occurs_at >= c.at) AS next_scheduled
FROM (SELECT edition, timestamptz '2020-03-15 21:30+00' AS at
      FROM market.calendar_edition ORDER BY loaded_at DESC LIMIT 1) c;

-- The next crude oil expiries.
SELECT delivery_month, symbol, last_trade_local, zone, basis
FROM market.calendar_contract
WHERE edition = (SELECT edition FROM market.calendar_edition ORDER BY loaded_at DESC LIMIT 1)
  AND product = 'CL' AND last_trade_at > now()
ORDER BY last_trade_at LIMIT 3;
```

The third query returns the unscheduled March 15, 2020 action as the previous statement and April 29 as the next scheduled one. The query does not apply coverage: when the decision's local date in the event's zone falls outside `covered_from` to `covered_through`, both inputs are missing (as `rc.distances` returns them), even though the query still finds a neighbour.

### What to keep in mind

- **Trade dates are clearing dates.** A session on a bank holiday belongs to the next clearing date, and a trade date can hold several segments. To place a bar, match it to a segment of the same edition and product whose interval holds its start (`s.product = b.product AND s.opens_at <= b.bar_start AND b.bar_start < s.closes_at`) and take that segment's `trade_date`, never the calendar date of the bar. Joining on `trade_date` alone matches every segment of the day.
- **Scheduled is not observed.** A scheduled segment can have no bars (the nine holiday half-sessions of 2012 to 2014), and bars can be missing inside one on days the vendor marks degraded.
- **Use `status` and `time_precision`.** Only `scheduled` rows may feed a countdown. `approx` marks a rule-based date, a nominal time or a date-level event such as an OPEC meeting.
- **Check `evidence`.** Session rows say `document`, `observed`, or both. Recurring rules say `document`, `library` or `partial` in `event_rules.csv`.
- **Convert through the zone.** To show an instant in another market's time, convert the instant. Never add a fixed offset: zones change clocks on different dates.

### Changing the data

1. Edit `products.csv` and `session_templates.csv` by hand. Every other file is written by the scripts in `scripts/calendar/`: `assemble.py` writes `sources.csv`, `contracts.csv`, `listings.csv`, `product_terms.csv`, `session_exceptions.csv` and `event_dates/`, and runs `build_events.py`, which writes `event_rules.csv` and `event_types.csv` before `assemble.py` finishes the latter. Change the script or its input rather than its output, so the next rebuild keeps the change; rerun it and every script after it through `assemble.py`, and check that every packaged file the change touches moved (an expiry is both a `contracts.csv` row and a `last_trade_*` occurrence). A new document gets a row in the `sources` list in `assemble.py`. `contract_terms.py` reads the packaged sessions to shorten an expiry on an early-close day, so a session change that can move an expiry needs three passes: `assemble.py`, then `contract_terms.py`, then `assemble.py` again.
2. Run `uv run research calendar check` and the tests in `lib/strategy-core/tests/test_reference_calendar.py`.
3. Open a PR. After it merges, run `uv run research calendar load` from the primary checkout. It stores a new edition beside the earlier ones, which stay for datasets that recorded them.

## What is stored and how it was checked

Evidence labels: **document** means an exchange or publisher document states it. **observed** means it was derived from the archive's one-second bars. **library** means it comes from the pinned calendar package. **partial** means a secondary source or an unverified period. Session, tick-grid and historical expiry checks used data through August 30, 2026 UTC. A later inventory checked native instrument identity and observation dates through the archive end. It used no price or volume in the reserved period and produced no model features, outcomes or trading results there.

### Sessions

Regular hours come from CME notices and archived specification pages. The [regime table](event-calendar-plan.md#cme-group-sessions-settlement-and-limits) lists each change. Two checks against the bars of all 15 products, June 2010 to August 2026:

- **Scheduled closures match group-wide silence.** The check took the no-record gaps of ten minutes or more in each product and intersected them per group (6L and PL, the thinnest markets, were left out). No part of a scheduled closure of a minute or more lies outside that group-wide silence. Single bars inside a closure are not ruled out by this check.
- **Every silent stretch of 30 minutes or more inside a scheduled session** was classified. Those next to a US holiday became dated exceptions, with halt and reopening times read from the bars. All boundaries fell on five-minute marks. Those on days the vendor marks degraded are data or exchange outages and stay out of the schedule. The few left over are recorded as unscheduled halts.

Holiday schedules were then transcribed from CME's own Globex holiday documents for 2010 to 2027 (about 300 archived PDFs and workbooks, plus CME's trading-hours data for 2024 on) and compared with the bars:

| Evidence on an exception row | Meaning |
| --- | --- |
| `document+observed` | The document and the bars give the same segments |
| `document` | The document states the schedule. The bars are absent, later than the scan, or disagree for a recorded reason |
| `observed` | Derived from the bars alone. No schedule document was transcribed for that date |

The documents and the bars disagree in three understood cases, and the document wins in each:

- **Holiday half-sessions with no bars.** From Thanksgiving 2012 to Presidents Day 2014, nine sessions per group that the schedules list as open (for example Sunday 17:00 to the Monday halt) have no bars for any product. The vendor does not mark those days degraded. They stay scheduled, and the partition builder must treat their seconds as unobserved.
- **The November 27–28, 2025 outage.** The schedule keeps the planned Thursday 17:00 reopening. The outage is an unscheduled halt.
- **One equity hour.** The 15:30–16:30 session before Thanksgiving 2010 is in the schedule and has no bars.

Trade dates follow the documents: sessions on a bank holiday carry the next clearing date, and a Good Friday session keeps Friday. Before June 19, 2026 CME Globex tagged a traded Friday bank holiday with Friday's date while clearing used Monday. The calendar uses the clearing date throughout, so that change is not a break in the series.

Special settlement times on shortened days come from CME's holiday settlement notices and override the daily rule on those dates.

### Contracts and ticks

Last-trade dates and times are computed from each product's rule and business days. The files hold 2,259 delivery months: every month each product listed with a last trade from June 7, 2010 through December 31, 2027, plus later contracts that already trade. The month cycles were checked against every outright in the archive's symbol mappings. 2,213 of the months have bars. The supplemental inventory identified 28 additional traded deliveries, seven beyond the earlier month list. Where a last-trade day closed early, the time is the early close (NG on November 26, 2021). No contract has a bar after its computed last-trade time. In the original scan, for 1,585 the last bar falls on the last-trade day, and for crude oil and natural gas that holds for all 195 expired months each. Two business-day rules come from the bars: the Friday after Thanksgiving through 2012 and December 31, 2010 were not business days for NYMEX energy (CME Clearing Advisory 10-475 confirms the first), and the currency contracts skip Columbus Day. Two Brazilian real dates follow CME's contract calendar where it differs from the month-end rule: June 2027 ends on May 28, the Friday before US Memorial Day, and January 2028 on December 31, 2027. The expiry and first-notice series are complete through 2027. Later rows lie outside their covered range. The first observed bar is not a listing date: the five RTY launch listings have separate documentary evidence.

Outright tick sizes were confirmed month by month from the share of traded volume on each price grid. The yen tick halved in June 2015, the euro in January 2016 and the franc in May 2022, as the filings say. No other product changed. Spread legs print on finer grids, so a price's own grid is not the outright tick.

### Events

| Category | Series | What they are | Source and time quality |
| --- | ---: | --- | --- |
| Settlement | 8 | Daily settlement per product group, with dated holiday overrides | CME filings and the current settlement table. Windows before 2015 (energy, metals) and before 2020 (rates, FX) are marked partial |
| Pit session | 12 | Former floor open and close per product, to July 6, 2015 | Archived July 2010 specification pages. Partial for later changes |
| Venue session | 18 | New York, London, Frankfurt, Tokyo, Shanghai and Hong Kong cash sessions, the US bond market close, Shanghai futures | Library calendars for open days and early closes. Tokyo regimes from exchange notices |
| Fix and auction | 12 | WMR 16:00 London, ECB reference rate, LBMA gold, silver and platinum auctions, Tokyo fixing, New York option cut, PTAX windows, ICE Brent settlement, NYSE closing imbalance | Publisher documents. Earlier fixings and conventions are marked partial |
| Central bank | 12 | FOMC statement, press conference and minutes. ECB, BoE, BoJ, SNB and Copom decisions, press conferences and minutes | Each bank's own pages. Unscheduled actions carry `unscheduled` |
| Macro release | 24 | Seven BLS series from its yearly schedules. GDP, income and outlays, retail sales, durable goods, factory orders, housing, trade, construction, industrial production, jobless claims, ISM, consumer sentiment and confidence, ADP | Agency schedules, confirmed against ALFRED release dates. Shutdown-delayed releases sit on their actual dates |
| Energy report | 7 | EIA petroleum and gas storage, API, Baker Hughes, EIA, OPEC and IEA monthly reports | EIA archive and schedule captures, API schedules. Monthly report times are approximate |
| Producer meeting | 3 | OPEC conferences, monitoring committee and voluntary-cut meetings | OPEC press releases. Date-level, marked at noon Vienna |
| Treasury auction | 2 | Close of competitive bidding for coupons and bills | Treasury Fiscal Data, through October 22, 2026 |
| Contract expiry and first notice | 19 | Last trade per product and first notice for GC, SI, PL and ZN | Rule, checked against the bars |
| Index event | 4 | Monthly option expiry, S&P and Nasdaq-100 rebalances, Russell reconstitution | Rules. Dates not individually sourced are approximate |
| Positions report | 1 | CFTC Commitments of Traders, Friday 15:30 | Rule. Holiday and shutdown delays are not modelled |
| Market halt | 5 | Exchange-wide and metals-only halts and resumptions, and the March 2020 circuit breakers | Bars, an SEC filing and press reports |

About 19,000 dated rows are stored. Of the scheduled ones, 89% have a documented time and 11% carry `approx` (a rule-based date, a nominal time, or a date-level event).

## Known gaps

- **Recurring-event evidence.** 32 of 69 rules are marked partial. The largest are settlement windows before 2015 and 2020, pit hours after 2010, the London fixings before the auctions replaced them, and Shanghai futures hours, whose day-session open days come from the cash-equity calendar.
- **Not collected.** Euro-area, UK, Japanese, Swiss, Brazilian and Chinese data releases. VIX settlement. Fed speeches. Treasury refunding announcements and Fed purchase schedules. Platts windows, gas bidweek, weather-model cycles. Exchange holidays for B3, SGE and LME beyond what the library calendars give.
- **Missing pieces of collected series.** Two 2025 OPEC meetings. IEA reports before 2019. ISM and Conference Board dates for 2027. Treasury auctions after October 22, 2026. Notation-vote FOMC statements whose release time is not on the Fed's pages.
- **Contract terms.** Additional documentary listing dates, and source documents for each product's last-trade rule beyond crude oil. Price-limit regimes are not stored. Deliveries after 2027 list only contracts that traded by the November 2026 archive end, so the expiry series are covered only through December 31, 2027.
- **Unscheduled halts.** Only halts seen as group-wide silence of 30 minutes or more are recorded. Limit-up and limit-down locks and short halts are not. The 2019 and 2025 outages are marked at the first product's last bar, so a few minutes of other products' trading follow the recorded halt.
- **FOMC.** The press conferences after the unscheduled actions of March 3 and March 15, 2020 are not recorded: the Fed's pages give no start time.
- **Columbus and Veterans Day 2018–2021.** No Globex schedule was archived. The bars show regular hours.
- **Consumers.** Native source shards, new feature-day clocks, and the GC calendar policy use the [calendar engine](archive/calendar-engine.md). The original GC benchmark and the archived tick engine retain their historical inputs.

## Rebuilding

The collection and derivation scripts are in [`scripts/calendar/`](../../scripts/calendar). They read collected CSVs and bar-scan outputs under `~/tmp_trading/calendar-build/` and archived documents under `~/tmp_trading/cme-research/dl/`, and write the reference files with `assemble.py`, which hashes each archived document into `sources.csv` and writes an empty hash when the document is missing. Both folders are outside git, so a full rebuild needs them or a fresh collection; without the second, recorded hashes are lost. Make corrections as described in [Changing the data](#changing-the-data).

The supplemental contract inventory can be reproduced with `uv run python scripts/calendar/collect_listing_evidence.py NEW.csv`. Compare the result with `scripts/calendar/contract_observations.csv` before running the assembler. It checks each source hash and each added contract’s exact last print against expiry, and keeps only the UTC observation dates and source digest in the input file.
