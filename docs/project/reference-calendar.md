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
| `contracts.csv` | A delivery month | Last trade date and local time, first notice, first and last observed bar date |
| `sources.csv` | A document | URL, archive URL, retrieval date, SHA-256 where the file was saved |

How the pieces combine:

- **Sessions.** A product uses its group's template (equity, FX, energy, metals, rates) unless its trade date has exception rows. A product-level row overrides a group row. Segments on a holiday without clearing carry the next clearing trade date. A Good Friday session keeps Friday.
- **Recurring events.** A rule applies on its weekdays when its gate allows: `weekdays`, an open day of a library calendar (`mcal:NYSE`), an instant inside a group's scheduled session (`globex:metals`), or an instant inside a session that clears on that date (`clearing:metals`, used by settlements and pit hours, so a bank holiday with Globex trading has none). An unknown gate is an error. An `open` or `close` anchor follows that venue's actual hours, so an early close moves the event, and a fixed time after an early close disappears. A `night` anchor takes the evening open of a venue whose sessions start the day before (the Shanghai night open from the library's SHFE gold calendar, which drops pre-holiday evenings and the 2020 suspension).
- **Dated rows override rules.** A dated row replaces the rule for that event and local date. A `cancelled` row removes the occurrence.
- **Coverage.** Each event has a covered date range. Outside it both distances are missing, so an unknown period never reads as "no event".

`rc.edition()` is a digest of every file, the resolver and the calendar packages. A change to any of them is a new edition.

## Commands

```sh
uv run research calendar check                                   # validate every file, print counts
uv run research calendar sessions --product ES --start 2021-11-24 --end 2021-11-29
uv run research calendar events --product ZN --start 2021-11-03 --end 2021-11-03
uv run research calendar load                                    # store this edition in PostgreSQL
```

`load` applies migration 0019 and writes one immutable edition to `market.calendar_edition`, `calendar_session`, `calendar_event`, `calendar_occurrence`, `calendar_contract`, `calendar_product`, `calendar_product_term` and `calendar_source`. `check` exits with an error when it finds a problem. Without `--start` and `--end`, `check` and `load` cover every trade date in the files (June 7, 2010 to December 31, 2027). The range limits the stored sessions. Event occurrences are stored over each event's whole covered range, so a decision near either end still finds its neighbours. Loading the same edition again changes nothing; loading it for a different range is refused, so load the full range. The files stay the source of truth. The tables are for queries and the UI.

## What is stored and how it was checked

Evidence labels: **document** means an exchange or publisher document states it. **observed** means it was derived from the archive's one-second bars. **library** means it comes from the pinned calendar package. **partial** means a secondary source or an unverified period. Bar checks used data through August 30, 2026 UTC and never the reserved holdout.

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

Last-trade dates and times are computed from each product's rule and business days. The files hold 2,252 delivery months: every month each product listed with a last trade from June 7, 2010 through December 31, 2027, plus later contracts that already trade. The month cycles were checked against every outright in the archive's symbol mappings. 2,185 of the months have bars. Where a last-trade day closed early, the time is the early close (NG on November 26, 2021). No contract has a bar after its computed last-trade time. For 1,585 the last bar falls on the last-trade day, and for crude oil and natural gas that holds for all 195 expired months each. Two business-day rules come from the bars: the Friday after Thanksgiving through 2012 and December 31, 2010 were not business days for NYMEX energy (CME Clearing Advisory 10-475 confirms the first), and the currency contracts skip Columbus Day. The expiry and first-notice series are complete through 2027. Later rows lie outside their covered range. The first observed bar is not a listing date: listing dates remain open.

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
| Market halt | 3 | Unscheduled Globex halts and the March 2020 circuit breakers | Bars, an SEC filing and press reports |

About 19,000 dated rows are stored. Of the scheduled ones, 89% have a documented time and 11% carry `approx` (a rule-based date, a nominal time, or a date-level event).

## Known gaps

- **Recurring-event evidence.** 32 of 69 rules are marked partial. The largest are settlement windows before 2015 and 2020, pit hours after 2010, the London fixings before the auctions replaced them, and Shanghai futures hours, whose day-session open days come from the cash-equity calendar.
- **Not collected.** Euro-area, UK, Japanese, Swiss, Brazilian and Chinese data releases. VIX settlement. Fed speeches. Treasury refunding announcements and Fed purchase schedules. Platts windows, gas bidweek, weather-model cycles. Exchange holidays for B3, SGE and LME beyond what the library calendars give.
- **Missing pieces of collected series.** Two 2025 OPEC meetings. IEA reports before 2019. ISM and Conference Board dates for 2027. Treasury auctions after October 22, 2026. Notation-vote FOMC statements whose release time is not on the Fed's pages.
- **Contract terms.** Listing dates, and source documents for each product's last-trade rule beyond crude oil. Price-limit regimes are not stored. Deliveries after 2027 list only contracts that traded by August 2026, so the far-dated expiry series have gaps; the covered ranges of the CL and NG expiry series end in 2032.
- **Unscheduled halts.** Only halts seen as group-wide silence of 30 minutes or more are recorded. Limit-up and limit-down locks and short halts are not. The 2019 and 2025 outages are marked at the first product's last bar, so a few minutes of other products' trading follow the recorded halt.
- **FOMC.** The press conferences after the unscheduled actions of March 3 and March 15, 2020 are not recorded: the Fed's pages give no start time.
- **Columbus and Veterans Day 2018–2021.** No Globex schedule was archived. The bars show regular hours.
- **Consumers.** The session builder, the dated JSON editions and `venue_clock` do not read this calendar yet. Wiring them is the next step, and it changes the fingerprints of sealed datasets.

## Rebuilding

The collection and derivation scripts are in [`scripts/calendar/`](../../scripts/calendar). They read saved documents, collected CSVs and bar-scan outputs under `~/tmp_trading/calendar-build/` and write the reference files with `assemble.py`. That working folder is outside git, so a full rebuild needs it or a fresh collection. Edit a CSV by hand for a correction and name its source. Run `uv run research calendar check` before committing.
