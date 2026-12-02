# Historical times and events: research plan and checklist

This plan lists the dated times and events the backtest needs for each of the 15 products, where to find them and the order to gather them. It advances Step 1 of the [conversion plan](plan.md#1-archive-to-per-contract-sessions) (exchange calendars, hours and contract terms) and Step 3 (clocks to opens, closes and scheduled releases). It is the reference work named as the [remaining rollout dependency](status.md). The [reference calendar](reference-calendar.md) now stores most of it, and its known gaps list what remains. The coverage table below describes the older clock files only.

## How a time is recorded

> **Superseded in part, December 1, 2026.** Paul decided against tracking when each schedule became public. Each event type reaches the model as the time since its previous occurrence and the time until its next scheduled one. The `known_at` gating, reschedule history and edition-availability rules in this section no longer apply to new work. Unscheduled events still never supply a countdown. The formats in use are described in the [reference calendar](reference-calendar.md).

Bars carry UTC timestamps. A market's schedule is fixed in its own wall-clock time, so the UTC instant of the same event moves when that market changes its clocks. Each record therefore keeps the local time and the zone, and the UTC instant is derived.

- **Rule**: event, venue, IANA zone, local time, effective start and end dates, source. This is the existing [`rules.csv`](../../lib/strategy-core/src/strategy_core/schedules/rules.csv) format. A change of hours ends one rule and starts another. Where a rule's anchor names a calendar time field, as `globex_open` and `globex_close` do with `market_open` and `market_close`, `venue_clock` takes the time from the calendar library rather than the row's local time, so a dated row alone does not move those instants and the change belongs in the calendar resolver. Anchors that only select the date, such as SGE's `night`, use the row's local time. Rules carry no `known_at` today, so every rule occurrence is visible from its effective date. Rule records need the source's verified availability time, with fields and loader semantics defined before historical regimes are collected, and a replay check for a rule whose evidence postdates its effective start.
- **Dated occurrence**: event, local date and time, source and `known_at`, the earliest verified time the schedule was public. This is the existing [`published.csv`](../../lib/strategy-core/src/strategy_core/schedules/published.csv) format. A reschedule or cancellation must retire the earlier row from the notice's `known_at` while keeping it visible before then. Record the actual release time and its source separately where available, visible only from its own availability time and never before the actual instant, as [Step 3](plan.md#3-causal-structure-and-clocks) requires, since a delayed release moves the market reaction. The format has no occurrence identifier, actual-release field or supersede and cancel field yet, and `venue_clock` uses every row, so a design for those fields comes before any reschedule is recorded. Its planned tests replay decisions before and after the notice, at the abandoned time and after a cancellation.
- **Unscheduled event**: a halt, outage, emergency announcement or closure. Record the actual start and end, the first public notice, and separately the notice that announced the reopening. A decision can use each fact only after its own notice. It never supplies a countdown. Keep it in its own timed record, outside the session edition. No schema or consumer exists yet: `venue_clock` and the edition loader read no halt intervals, so the format, availability fields and how it marks built coverage unknown are defined before section F collection.
- **Session edition**: per product and trade date, the open and close of every segment and the trade date each segment belongs to. This is the existing [dated edition](editions) format, which stores segment ends as UTC instants with no zone, so the source's local times and zone go into the edition's evidence (or new fields) to keep each conversion auditable. Its single `known_at` must precede every segment open, and the feature archive uses it for the countdown to the close. A schedule amendment announced in advance becomes a new edition visible only from its notice. Cutting a surprise halt into an edition would give earlier decisions a countdown to that halt. A notice issued during an open session, such as a 10:00 notice moving that day's close to noon, cannot be represented: the edition validator rejects a `known_at` after the open, and backdating it leaks the new close. How to model it is an open design decision. Until then, keep the originally announced countdown up to the notice and suppress it from the notice onward. Replay with and without the notice must give identical values and missingness before it.

Rules for every record:

1. Use the zone the event follows, which is usually the one its source states. CME ties the 6L settlement to São Paulo time and ICE keeps the Brent settlement on New York time, so neither belongs in the exchange's home zone. Never store a UTC offset or a "winter/summer" pair. Resolve instants with the pinned tzdata wheel, as `venue_clock.instant` does, and fail on a nonexistent or ambiguous local time.
2. Keep the source URL, retrieval date and a SHA-256 of the retrieved document. The CSV and edition formats hold only the URL today, so this needs a content-addressed source manifest that every record references, defined before bulk collection. Prefer the exchange or publisher, then an archived copy of its page, then a secondary source marked as such.
3. Keep unknown periods unknown. A rule with no evidence for a date yields a missing clock, never a carried-forward time.
4. Set `known_at` from a publication stamp. Where none exists, use the retrieval date and accept the coverage gap. For a session edition this cannot work today: the loader rejects a `known_at` after any segment open, and backdating leaks the close countdown. Sessions known only from later evidence need separate semantics for the factual schedule (used to build partitions) and its causal availability (gating the countdown), an open design decision that precedes such editions.

### Zones and clock changes

| Zone | Used for | Clock changes, 2010–2026 |
| --- | --- | --- |
| `America/Chicago` | CME Globex sessions, CME and CBOT settlement, contract expiry times | Second Sunday of March to first Sunday of November |
| `America/New_York` | NYMEX and COMEX settlement, ICE Brent settlement, US cash equities, Treasury, US releases | Same dates as Chicago |
| `Europe/London` | 6B, WMR fix, LBMA auctions, LME, ICE session | Last Sunday of March to last Sunday of October |
| `Europe/Berlin`, `Europe/Zurich` | 6E, 6S, ECB, Eurex, Xetra, SNB, SIX | Same dates as London |
| `Asia/Tokyo` | 6J, Tokyo and Osaka sessions, BoJ | None |
| `Asia/Shanghai`, `Asia/Hong_Kong`, `Asia/Singapore` | SGE, SHFE, cash equities, China releases | None |
| `America/Sao_Paulo` | 6L settlement, B3, PTAX, Copom, IBGE | Southern summer time until February 2019, then none |
| `UTC` | Weather model cycles | None, so their US local time moves with the season |

The US and Europe change on different Sundays. For two or three weeks in March and one week in October–November, London and Frankfurt events fall one hour earlier or later in Chicago time than in the rest of the year. Brazil's old summer time ran opposite to the northern one, so the São Paulo–Chicago gap took three values in a year. Every transition in these zones falls on a weekend while Globex is closed, so no futures segment contains a clock change. Tests still cover both transition weekends for each zone pair in use.

## Current coverage

| Input | Implemented | Missing |
| --- | --- | --- |
| Globex open and close rule | 2016–2027, from the calendar library | 2010–2015. The library holds one undated regular-hours regime per CME calendar, so earlier hours need exchange notices |
| Session editions | GC July 2010 and all of 2021 with five Monday holidays and Thanksgiving, built by the GC pilot calendar rather than a JSON edition, so they have no edition `known_at` and no close countdown. GC before September 21, 2015 uses the 16:15 Chicago close. Dated JSON editions for CL, RTY, ZN and GC January 3, 2022 | Every other product-period. The JSON edition loader accepts trade dates only through December 2022, so 2023–2026 documents cannot yet become editions |
| Venue clocks | NYSE open and close and Tokyo sessions 2016–2027, with the November 5, 2024 Tokyo close change. NYSE closing imbalance and metals detail (COMEX, London, LME, Shanghai) from November 2025. Osaka and WMR from January 2026 | Energy, FX and rates profiles. Nasdaq. NYSE imbalance and metals detail before November 2025. Osaka and WMR before 2026 |
| Published releases | 44 US, euro area, UK and China event series with occurrences between November 10, 2025 and December 31, 2026. Coverage within that span varies by series: some have a single date | Per-series missing occurrences and missing contemporaneous `known_at` across the whole authorized period, including inside that span (for example, jobless claims start November 19, 2026 and the January 9, 2026 payrolls schedule is known only from January 21). Only the 2021 FOMC statement schedule is in the feature archive |
| Contract terms | GC 2021 even months and February 2022: delivery cutoffs and the eligibility buffer, checked against clearing advisories. Listing is evidenced only by prior prints. RTY launch: RTYU7, RTYZ7, RTYH8, RTYM8 and RTYU8 listed July 10, 2017 per the launch bulletin | Exact first-trade dates for the GC deliveries and every other delivery. Listing, first notice, last trade, tick and multiplier regimes for all other deliveries |

## What to gather for each product

### Own exchange (all 15 products)

All are CME Group contracts traded on Globex. Session times are published in Chicago time. NYMEX and COMEX settlement conventions are published in New York time.

| Item | Why it is needed | Granularity |
| --- | --- | --- |
| Daily open, close and maintenance break | Scheduled seconds, ordinals, time to close | Session segments in the edition or a dated calendar resolver per group and era, which set scheduled seconds and ordinals. A matching rule adds the clocks |
| Intraday scheduled halts | Scheduled closure versus silence | Session segments in the edition or calendar resolver, per group and era. A rule alone adds only clocks, so the halt would count as open time |
| Sunday open and Friday close | Week boundaries | Rule |
| Holiday closures, early closes, halts and reopenings | Segments and trade-date assignment | Edition per holiday per product, from group-level evidence |
| Trade-date labeling of holiday segments | Partition identity | Edition, with the June 19, 2026 change |
| Daily settlement window | Clock event. Volume concentrates there | Rule per product and era |
| Former pit (floor) hours | Reference "main hours" for early years | Rule per product, ending when the pit closed |
| Listing date, last trade day and time, first notice, first intent, delivery period | Eligibility, roll cutoffs, expiry-day early close | Contract-term record per delivery. Front selection reads the edition's `deliveries` entries, and `published.csv` carries clock timing only, so a versioned contract-term schema and loader come before section B collection |
| Tick size and multiplier regimes | Tick floors, costs | Dated regime per product. An edition holds one tick and multiplier, so editions split at each regime boundary until a dated product-terms resolver exists |
| Price limits and circuit-breaker rules | Explains scheduled and triggered halts | Source-only annotation per product and era. `rules.csv` cannot hold thresholds or reference prices, so a limit-regime format comes before any model use |
| Unscheduled halts and outages | Marks unknown seconds | Unscheduled event |

### Reference markets, benchmarks and releases by product

| Products | Exchange and zone | Reference markets and sessions | Benchmarks and fixed daily events | Scheduled releases |
| --- | --- | --- | --- | --- |
| ES, NQ, RTY, YM | CME (YM: CBOT), Chicago | NYSE and Nasdaq pre-market, open, close, early closes and closures (New York). Frankfurt and London cash open and close. Tokyo, Hong Kong and Shanghai sessions with lunch breaks | Closing-auction imbalance publication. Futures daily settlement. Quarterly final settlement at the cash open. Monthly and weekly option expiries. VIX settlement. Russell, S&P and Nasdaq-100 index rebalance dates | Shared US macro set. FOMC |
| 6E | CME, Chicago | Frankfurt and London sessions. TARGET closing days | ECB reference rate. WMR London 16:00 fix. New York 10:00 option cut. CME FX settlement | ECB decision and press conference. Euro area HICP and GDP. German Ifo and ZEW. Shared US set |
| 6B | CME, Chicago | London session. UK bank holidays | WMR fix. Option cut. CME FX settlement | BoE decision, minutes and reports. UK CPI, labour market, GDP, retail sales. Shared US set |
| 6J | CME, Chicago | Tokyo session and lunch break. Japanese holidays | Tokyo 09:55 fixing. Tokyo 15:00 option cut. WMR fix | BoJ decision (no fixed time) and press conference. Tankan, CPI, GDP. Shared US set |
| 6S | CME, Chicago | Zurich session. Swiss holidays | WMR fix. Option cut | SNB quarterly assessment. Swiss CPI and KOF. ECB events. Shared US set |
| 6L | CME, Chicago | B3 USD/BRL futures and spot hours. Brazilian holidays including Carnival | PTAX consultation windows and publication. Month-end PTAX, which settles the contract | Copom decision (after the local close) and minutes. IPCA and IPCA-15. Shared US set |
| CL | NYMEX, Chicago session and New York settlement | ICE Brent session (London). Shanghai INE crude from 2018 | NYMEX settlement window. Trade at settlement. ICE Brent settlement. Platts London window. Expiry day | EIA weekly petroleum report. API weekly bulletin. Baker Hughes rig count. OPEC and OPEC+ meetings. EIA, OPEC and IEA monthly reports. Shared US set |
| NG | NYMEX, Chicago session and New York settlement | Henry Hub cash trading and bidweek. ICE gas | NYMEX settlement window. Expiry day late in the month before delivery | EIA weekly storage report. Baker Hughes rig count. EIA monthly outlook. NOAA outlooks. Weather model cycles in UTC |
| GC, SI, PL | COMEX (PL: NYMEX), Chicago session and New York settlement | London bullion hours. LME. Shanghai SGE and SHFE day and night sessions. Tokyo and Osaka. Chinese and Japanese holidays | LBMA gold, silver and platinum auctions and their predecessors. Separate COMEX and NYMEX settlement windows. Shanghai benchmark. WMR fix. Delivery notice dates | Shared US set. FOMC. China activity and price data. CFTC positions report |
| ZN | CBOT, Chicago | Cash Treasury market: SIFMA holidays and early closes, Tokyo and London handovers. Eurex Bund session. JGB session | CBOT settlement. Treasury auction bid deadlines and results. Month-end index extension. Delivery intent and notice dates | Shared US set (the main driver). FOMC statement, minutes and speeches. Treasury refunding announcements. Fed purchase schedules |

The shared US set is the US series among the 44 published event series in `rules.csv`. FX, energy and rates need new profiles beside `metals` and `equities`.

## Checklist

Each item is done when its records exist in the formats above with sources, and the acceptance check in [validation](#validation) passes. Every input named in the product tables is in scope even if no item below names it. Prerequisites for section A beyond 2022: extend and test the JSON edition loader, which rejects later trade dates. Bar-based checks run only on authorized periods. For the reserved holdout, gather documents only.

Status on December 2, 2026: ticked items are stored in the [reference calendar](reference-calendar.md). Unticked items are missing or only partly evidenced, as its known gaps describe.

### A. Exchange sessions and trade dates (gates Step 1)

Work by product group, since hours are set per group: equity index (ES, NQ, RTY, YM), FX (6B, 6E, 6J, 6L, 6S), energy (CL, NG), metals (GC, SI, PL), Treasuries (ZN).

- [x] Regular hours for each group from June 2010 to the September 21, 2015 change, with the notice for every change.
- [x] Regular hours for each group from September 21, 2015 to November 2026, confirming the library's 17:00–16:00 regime against notices.
- [x] Equity index intraday halt and reopening times, with start and end dates. Trade date of the 15:30–16:30 Chicago segment before November 19, 2012.
- [x] Holiday schedule for every US holiday in every year, 2010–2026: New Year, Martin Luther King Jr. Day, Presidents Day, Good Friday, Memorial Day, Juneteenth (from 2022), Independence Day, Labor Day, Thanksgiving and the day after, Christmas Eve, Christmas, New Year's Eve, and Columbus Day and Veterans Day, when bond markets and some pits closed. Source evidence can be shared within a group, since groups differ on the same holiday, but each edition names one product, so every product gets its own entry.
- [x] Good Friday treated separately. Hours vary by group and by whether the payrolls report falls on that day.
- [x] Trade-date assignment for every holiday segment, and the June 19, 2026 labeling change.
- [ ] Unscheduled closures and late opens (section F) recorded as timed events for the affected dates, leaving the editions' announced schedules unchanged. Closures announced in advance, such as days of mourning, get a new edition visible from the notice.
- [x] GC regular close before and after September 21, 2015. GC July 2010 and 2021 holidays.
- [x] RTY launch sessions, July 10–11, 2017.

### B. Contract lifecycle and terms (gates Step 1)

- [ ] Listed month cycle per product and its changes.
- [ ] For every delivery month of every product: first trade date, last trade date and local time, first notice and first intent where deliverable, final settlement method.
- [ ] Expiry-day session differences (early last-trade time on the final day).
- [x] Tick size and multiplier regimes with effective dates, with editions split at each boundary.
- [ ] Raw symbol aliases and one-digit year reuse, checked against DBN mappings.
- [ ] Price-limit and circuit-breaker rule regimes, as source-only annotations until a limit-regime format exists.
- [x] GC 2021 even months and February 2022 delivery cutoffs and eligibility buffer against clearing advisories. Their exact first-trade dates remain open.

### C. Fixed daily events on the product's own venue

- [ ] Daily settlement window per product, with every change of time or method.
- [ ] Trade-at-settlement cutoffs where they exist.
- [ ] Former pit hours per product, to the date each pit closed.
- [ ] Final settlement times: equity index quarterly, FX, Treasury, energy and metals.

### D. Reference market sessions

- [ ] NYSE regular hours, early closes and closures before 2016, and its closing-imbalance time before November 2025.
- [ ] Nasdaq for the whole period: regular hours, early closes, closures, closing-cross and imbalance times.
- [ ] Frankfurt (Xetra, Eurex), London (LSE, LME, ICE), Zurich (SIX) sessions and holidays, 2010–2026. TARGET closing days.
- [ ] Henry Hub cash trading hours and bidweek dates, and ICE gas sessions, for NG.
- [ ] Tokyo before 2016 and Osaka before 2026, including lunch-break and closing-time changes and the 2020 metals transfer.
- [ ] Shanghai SGE and SHFE before November 2025, including the start of night sessions and holiday closures of the night session. INE crude hours, session changes and holidays from its 2018 launch.
- [ ] Hong Kong and Shanghai cash equities.
- [ ] B3 hours and Brazilian holidays.
- [ ] SIFMA recommended bond-market holidays and early closes.

### E. Benchmarks and fixes

- [x] WMR London fix time and calculation window, with the window change.
- [x] ECB reference rate fixing time (14:15 Frankfurt). The publication time is not stored.
- [ ] Tokyo fixing and the New York and Tokyo option cuts.
- [x] PTAX windows and publication, with methodology changes.
- [ ] London gold, silver and platinum fixes and the auctions that replaced them. Shanghai Gold Benchmark auction times from April 2016, resolving the 14:15 versus 15:00 afternoon conflict.
- [ ] ICE Brent settlement and the Platts window.
- [ ] Treasury auction calendar: announcement, bid deadline and result times per auction. Month-end index extension dates, quarterly refunding announcements and Fed purchase schedules.
- [ ] Index rebalance and option expiry dates. VIX settlement instants and their changes.

### F. Scheduled releases and unscheduled events

- [ ] Shared US set, every series across the authorized period, including gaps after October 2025: scheduled local date and time, `known_at`, reschedules and the actual release time where available. Include the release-time changes of each series.
- [x] Government shutdown postponements and cancellations, recorded as reschedules once the supersede and cancel fields exist.
- [x] FOMC: statement, projections, press conference and minutes for every meeting, plus unscheduled actions.
- [x] ECB, BoE, BoJ, SNB and Copom decision dates and times, with changes of time.
- [ ] Energy: EIA petroleum and storage reports with holiday shifts, API, Baker Hughes, OPEC meetings. EIA, OPEC and IEA monthly reports, the EIA monthly outlook, NOAA outlooks and the UTC weather-model cycles.
- [ ] Regional data for each currency (table above).
- [ ] China data for metals before November 2025.
- [ ] Unscheduled events: Globex outages, market-wide circuit-breaker halts, limit-up and limit-down episodes, weather and mourning closures, emergency central-bank actions.

### Validation

- [ ] Every rule resolves to UTC for each date in its range with the pinned tzdata, including both transition weekends for each zone pair.
- [ ] For each changed regime, one end-to-end clock instant matches the notice, as the GC 16:15 close correction in `calendars.py` does.
- [ ] Each proposed session edition is compared with observed bars using `audit-activity`. Silent scheduled segments are listed and explained or left open. Bars outside scheduled segments keep the period pending until the edition is corrected, because the partition builder rejects them even when explained. Run the audit over UTC bounds chosen independently of the proposed edition, so a bar after a too-early final close is caught and assigned to the right period.
- [ ] As a diagnostic, volume in a liquid contract peaks at the recorded settlement and fix times in a sample month from each regime. A peak one hour off suggests a zone or regime error. A quiet contract may show no peak.
- [ ] Each contract's last observed bar falls on or before its recorded last trade time.
- [ ] No decision before an occurrence's `known_at` sees it. An occurrence whose source was published after its scheduled time stays a scheduled occurrence with a coverage gap, as the January 9, 2026 payrolls row does.
- [ ] A changed rule, source file or tzdata version produces a new edition digest.

## Regime changes found so far

These came from a first source check on December 1, 2026. Each is a lead for a dated rule. Apart from the November 5, 2024 Tokyo close, none is in `rules.csv` yet. "Partial" means the date or time rests on a secondary source or a detail is unconfirmed.

### CME Group sessions, settlement and limits

CME publishes in Chicago time. NYMEX and COMEX documents use New York time. Dates are trade dates.

| Effective | Products | Change | Status and source |
| --- | --- | --- | --- |
| July 2010 | CL, NG, GC, SI, PL | Globex 18:00–17:15 New York, Sunday to Friday, 45-minute break | Partial. Archived specification pages show this in July 2010. The captures are not yet linked and June 6–30, 2010 is unconfirmed |
| July 2010 | 6B, 6E, 6J, 6L, 6S | Globex 17:00–16:00 Chicago | Partial, as above |
| July 2010 | ZN | Globex 17:30–16:00 Chicago | Partial, as above |
| July 2010 | ES, NQ, YM | Globex 17:00–15:15 and 15:30–16:30 Chicago, closed 16:30–17:00 | Partial, as above |
| July 2010 | Pit hours | CL, NG 09:00–14:30 New York. GC 08:20–13:30, SI 08:25–13:25, PL 08:20–13:05 New York. ZN and FX 07:20–14:00 Chicago. S&P 08:30–15:15 Chicago | Partial, as above. Changes to 2015 unchecked |
| June 20, 2011 | 6L | Daily settlement tied to 16:00 São Paulo (window 15:59:30–16:00:00). It was 14:00 Chicago before. While Brazil kept summer time this fell at 12:00, 13:00 or 14:00 Chicago | Verified. [Rulebook](https://www.cmegroup.com/rulebook/files/S_5801.pdf), [SER 7762](https://www.cmegroup.com/notices/ser/2016/10/SER-7762.pdf) |
| October 3, 2011 | ZN | Globex open moves from 17:30 to 17:00 Chicago | Verified. [CME advisory](https://www.cmegroup.com/tools-information/lookups/advisories/electronic-trading/20110919.html) |
| November 19, 2012 | ES, NQ, YM | Trading day ends 16:15 Chicago (was 15:15), halt 15:15–15:30, closed 16:15–17:00. Confirm which trade date the earlier 15:30–16:30 segment carried. Price limits anchored to a 14:59:30–15:00:00 reference, 5% overnight | Verified. [Clearing advisory 12-423](https://www.cmegroup.com/tools-information/lookups/advisories/clearing/Chadv12-423.html), [SER 6466](https://www.cmegroup.com/rulebook/files/ser-6466_modification_of_cme_and_cbot_equity_index_price_limit_methodology_20121114.pdf) |
| April 8, 2013 | ES, NQ, YM | Limits of 7, 13 and 20% calculated daily. 5% overnight kept | Verified. [SER 6602](https://www.cmegroup.com/rulebook/files/ser_6602_-_proforma_stock_index_futures_price_limits_2013-03-21.pdf) |
| July 6, 2015 | All but S&P 500 | Last day of futures pits. Equity index pits other than S&P 500 were planned to close after the June 19, 2015 expiry. Energy settlement becomes Globex-only | Verified. An earlier release gave July 2. [CME release](https://www.cmegroup.com/media-room/press-releases/2015/6/23/cme_group_delaysclosureofopenoutcryfuturestradinginchicagoandnew.html), [NYMEX filing](https://www.cftc.gov/filings/orgrules/rule060815nymexdcm001.pdf) |
| September 21, 2015 | Equity index, energy, metals | Close moves from 16:15 to 16:00 Chicago, reopen 17:00. FX and Treasuries already closed at 16:00 | Verified. [CME advisory](https://www.cmegroup.com/tools-information/lookups/advisories/electronic-trading/20150914.html), [CFTC 15-384](https://www.cftc.gov/filings/ptc/ptc090415cmedcm001.pdf) |
| October 12, 2020 | Equity index | Overnight limit becomes 7% with a 3.5% dynamic limit | Verified. [SER 8658](https://www.cmegroup.com/content/dam/cmegroup/notices/ser/2020/09/SER-8658_.pdf) |
| October 26, 2020 | Equity index | Daily settlement moves from 15:14:30–15:15:00 to 14:59:30–15:00:00 Chicago | Verified. [SER 8591](https://www.cmegroup.com/notices/ser/2020/09/SER-8591.pdf) |
| June 28, 2021 | ES, NQ, RTY, YM | 15:15–15:30 Chicago halt removed | Verified. [CFTC 21-244](https://www.cftc.gov/filings/orgrules/rule061421cmedcm002.pdf) |
| June 19, 2026 | All | Trades on a Friday US holiday take the next clearing trade date | Verified. Already used by `venue_clock`. [CME notice](https://www.cmegroup.com/notices/electronic-trading/2026/06/20260615.html) |

Current settlement windows, from CME's [daily settlement table](https://cmegroupclientsite.atlassian.net/wiki/spaces/EPICSANDBOX/pages/457085528/Daily+Settlement+Time+Details): CL and NG 14:28:00–14:30:00, GC 13:29:00–13:30:00, SI 13:24:00–13:25:00 and PL 13:03:00–13:05:00 New York. ZN and the FX majors 13:59:30–14:00:00 Chicago. Windows for metals and energy before 2015 and for ZN and FX before 2020 are unverified.

Closures and halts found. Those announced before the affected session opened, such as the October 30, 2012 Sandy close and the 2018 and 2025 days of mourning, become new editions visible from their notice, as section A requires. The rest are recorded as timed events:

| Date | Products | What happened | Status |
| --- | --- | --- | --- |
| February 13, 2012 | Crude complex | Halted about 14:00–15:15 New York | Press report |
| October 29, 2012 | Equity index, rates | Hurricane Sandy. Equity index closed 08:15 Chicago. Rates closed 11:00. Both reopened 17:00. Globex energy and metals stayed open | Verified. [Advisory 12-464](https://www.cmegroup.com/tools-information/lookups/advisories/clearing/Chadv12-464.html) |
| October 30, 2012 | Equity index | Announced on October 29 before the 17:00 reopening: equity index closes 08:15 Chicago, so this session is a new edition, not an event. Rates stayed open | Verified. [Advisory 12-464](https://www.cmegroup.com/tools-information/lookups/advisories/clearing/Chadv12-464.html) |
| August 24, 2014 | All | Sunday open delayed from 17:00 to 21:00 Chicago | Press report |
| December 5, 2018 | Equity index, rates | Day of mourning. Equity index closed 08:30 Chicago. Rates closed from the December 4 close. Both reopened 17:00 | Verified. [SER 8289](https://www.cmegroup.com/notices/ser/2018/12/SER-8289.pdf) |
| February 26, 2019 | All | Globex halted 18:39–21:45 Chicago | Press report |
| March 9, 12, 16 and 18, 2020 | Equity index | Cash market halted 15 minutes at 09:34:13, 09:35:44, 09:30:01 and 12:56:17 New York. ES was limit-down overnight before the first three. Exact lock times unverified | Verified. [NYSE filing exhibit](https://www.sec.gov/files/rules/sro/nyse/2021/34-92428-ex3.pdf) |
| January 9, 2025 | Equity index, rates | Day of mourning. Equity index closed 08:30 and rates 12:15 Chicago | Verified. Published December 30, 2024, although CME's URL path says 2025. [CME release](https://www.cmegroup.com/media-room/press-releases/2025/12/30/cme_group_announcestradinghoursforusnationaldayofmourningtohonor.html) |
| November 27–28, 2025 | All | Data-centre outage, halt from about 20:40 Chicago, reopened 07:30. Reports differ on when every market was open | Press report |
| February 25, 2026 | Metals, NG | Halted 12:15 Chicago. Gas reopened 12:50, metals 13:45 | Press report |

**Calendar library gaps.** pandas-market-calendars uses one undated 17:00–16:00 Chicago session for its Globex equity, rates, energy and metals calendars. Its `CMEGlobex_FX` class says it is accurate for 2020–2022 only. Its `CME_Equity` calendar closes at 16:00 from November 19, 2012, where CME had 16:15 until September 2015. Use it for holiday dates and take hours from the notices above.

**Holiday files.** CME's schedules follow `cmegroup.com/tools-information/holiday-calendar/files/YYYY-<holiday>.pdf` or `.xls`. The web archive holds 640 such files for 2009–2027, with 14 to 33 per year for 2010–2015.

### Reference markets and benchmarks

| Effective | Change | Zone | Status and source |
| --- | --- | --- | --- |
| July 1, 2011 | PTAX set from four two-minute consultations starting inside 10:00–10:10, 11:00–11:10, 12:00–12:10 and 13:00–13:10, published with the last. Test phase from January 21, 2011 | `America/Sao_Paulo` | Verified. [BCB Circular 3.506](https://www.bcb.gov.br/pre/normativos/circ/2010/pdf/circ_3506_v2_l.pdf) |
| November 21, 2011 | Tokyo Stock Exchange morning session extended to 11:30 | `Asia/Tokyo` | Partial, secondary sources |
| July 5, 2013 | SHFE gold and silver night session starts, 21:00–02:30 | `Asia/Shanghai` | Partial. The SHFE notice was not retrieved |
| August 15, 2014 | LBMA Silver Price replaces the London silver fix, 12:00 | `Europe/London` | Verified. [CME release](https://www.cmegroup.com/media-room/press-releases/2014/8/15/lbma_silver_pricelaunchesnewerainpricingpreciousmetals.html) |
| December 1, 2014 | Platinum and palladium auctions move to the LME, 09:45 and 14:00. ICE Benchmark Administration takes over on July 1, 2026 | `Europe/London` | Verified. [LBMA](https://www.lbma.org.uk/articles/lbma-platinum-and-palladium-prices) |
| February 15, 2015 | WMR 16:00 fix window widens to 15:57:30–16:02:30 | `Europe/London` | Verified. [WM presentation to the ECB contact group](https://ECB.eu/paym/groups/pdf/fxcg/2015/1211/2015-11-12_WM_presentation.pdf) |
| March 20, 2015 | LBMA Gold Price replaces the London gold fix, 10:30 and 15:00 | `Europe/London` | Verified. [LBMA](https://www.lbma.org.uk/prices-and-data/lbma-gold-price/lbma-gold-price) |
| August 6, 2015 | Bank of England publishes decision, minutes and report together | `Europe/London` | Verified. The 12:00 time is from secondary sources. [BoE](https://www.bankofengland.co.uk/monetary-policy-summary-and-minutes/2015/mpc-august-2015) |
| April 19, 2016 | Shanghai Gold Benchmark Price starts, auctions at 10:15 and 14:15 | `Asia/Shanghai` | Verified for the launch. [SGE](https://en.sge.com.cn/eng_news_News/537464). Open: `rules.csv` has `sge_gold_pm` at 15:00, so the afternoon time changed later or the two name different events |
| July 1, 2016 | ECB reference rate publication moves from about 14:30 to about 16:00. The fixing stays at 14:15 | `Europe/Berlin` | Verified. [ECB](https://www.ecb.europa.eu/press/pr/date/2015/html/pr151207.ga.html) |
| October 2018 | Nasdaq closing-cross cutoff and imbalance feed move from 15:50 to 15:55 | `America/New_York` | Partial, exact day not found. [Federal Register](https://www.govinfo.gov/content/pkg/FR-2019-03-18/html/2019-04945.htm) |
| April 1, 2019 (planned) | NYSE closing imbalance publication moves from 15:45 to 15:50 | `America/New_York` | Partial, go-live day unconfirmed. [NYSE notice](https://www.nyse.com/publicdocs/nyse/markets/nyse/NYSE_MOC_LOC_Cutoff_Time_Change.pdf) |
| April 25, 2019 | Brazil ends summer time. The last period ended February 17, 2019. The 2018 start had moved to November 4 | `America/Sao_Paulo` | Verified. [Decree 9.772](https://www2.camara.leg.br/legin/fed/decret/2019/decreto-9772-25-abril-2019-788024-normaatualizada-pe.html) |
| November 4, 2019 to March 10, 2024 | B3 dollar futures close varies with the US season (18:00, 18:15 or 18:30). From March 11, 2024 the session is 09:00–18:30 all year. Hours before 2019 are unverified | `America/Sao_Paulo` | Partial. [B3](https://www.b3.com.br/pt_br/noticias/horario-de-negociacao-8AE490C88C61EBB7018D3875DEA00899.htm) |
| July 27, 2020 | Precious metals move from TOCOM to the Osaka Exchange, hours unchanged. Earlier and later TOCOM and Osaka hours changes have conflicting sources | `Asia/Tokyo` | Partial. [JPX](https://www.jpx.co.jp/english/corporate/news/news-releases/0060/20200727-01.html) |
| July 21, 2022 | ECB decision moves from 13:45 to 14:15 and the press conference from 14:30 to 14:45 | `Europe/Berlin` | Verified. [ECB](https://www.ecb.europa.eu/press/pr/date/2022/html/ecb.pr220627~73acedf868.en.html) |
| July 24, 2023 | Nasdaq-100 special rebalance before the open | `America/New_York` | Verified. [Nasdaq](https://www.nasdaq.com/press-release/the-nasdaq-100-index-special-rebalance-to-be-effective-july-24-2023-2023-07-07) |
| November 5, 2024 | Tokyo Stock Exchange close moves from 15:00 to 15:30 | `Asia/Tokyo` | Verified. Already in `rules.csv`. [JPX](https://www.jpx.co.jp/english/corporate/news/news-releases/1030/20241105-01.html) |
| December 11, 2026 | First December Russell reconstitution, after the close. June stays on the fourth Friday | `America/New_York` | Verified. [FTSE Russell](https://www.lseg.com/en/media-centre/press-releases/ftse-russell/2026/ftse-russell-announces-december-2026-russell-us-indexes-reconstitution-schedule) |

Other findings that shape the rules:

- **ICE Brent settlement follows New York.** It is 19:28–19:30 London, but ICE moves it to 18:28–18:30 London in the weeks when the US and UK clocks differ, so it stays at 14:28–14:30 New York. Record it in the zone it tracks. Seen in the [2026 circular](https://www.ice.com/publicdocs/circulars/26022.pdf). Earlier years are unchecked.
- **Unscheduled events with a known time.** The SNB dropped its franc floor at 10:30 Zurich on January 15, 2015. NYSE closed on October 29–30, 2012, December 5, 2018 and January 9, 2025.
- **No fixed time.** The BoJ announces minutes after its meeting ends, roughly 11:25–12:35 Tokyo. Copom announces after the local close, "from 18:30" since late 2020 and from 18:00 before. These need actual release times per meeting.
- **Conventions without a rulebook.** The Tokyo 09:55 fixing and the Tokyo 15:00 option cut rest on market practice and secondary sources. The New York 10:00 cut is [documented by CME](https://www.cmegroup.com/education/lessons/fx-options-expiration-time-change.html).
- **Bond-market holidays.** SIFMA publishes its recommendations for [1996–2019](https://www.sifma.org/wp-content/uploads/2017/08/Misc-US-Historical-Holiday-Market-Recommendations-SIFMA.pdf) and [2015–2025](https://www.sifma.org/resources/general/us-holiday-archive/). Early closes are usually 14:00 New York and sometimes 12:00.
- **Treasury auctions.** The [Fiscal Data auctions query](https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/auctions_query) returns announcement date, auction date and both closing times for every auction since 1979. Announcement dates carry no clock time.

### Scheduled releases

| Series | Local time and changes | Status and source |
| --- | --- | --- |
| FOMC statement | From April 27, 2011, about 12:30 New York on press-conference days with the briefing at 14:15. From March 2013, 14:00 at every scheduled meeting with the press conference about 14:30. The 14:15 time on other days before 2013 is implied only | Verified. [2011](https://www.federalreserve.gov/newsevents/pressreleases/monetary20110324a.htm), [2013](https://www.federalreserve.gov/newsevents/pressreleases/monetary20130313a.htm) |
| FOMC unscheduled | March 3, 2020 at 10:00, March 15 at 17:00 and March 23 at 08:00 New York. The Fed's yearly history pages list other unscheduled meetings and notation votes | Verified. `federalreserve.gov/monetarypolicy/fomchistoricalYYYY.htm` |
| FOMC schedule publication | Published between May and September of the prior year, so `known_at` varies by year | Partial |
| Employment, CPI | 08:30 New York, no permanent change found. Yearly BLS schedules exist for 2000–2026 | Verified. [BLS archive](https://www.bls.gov/bls/archived_sched.htm) |
| Shutdown reschedules | 2013: [BLS revised dates](https://www.bls.gov/bls/updated_release_schedule.htm). 2018–19: [Census revised calendar](https://census.gov/newsroom/press-releases/2019/revised-indicator-calendar.html), BLS unaffected. 2025: [BLS revised dates](https://www.bls.gov/bls/2025-lapse-revised-release-dates.htm), with the October jobs report, CPI and PPI cancelled. A shorter 2026 lapse moved the January jobs report and CPI | Verified for BLS and Census. BEA partial |
| Michigan sentiment | Tiered release at 09:54:58, 09:55 and 10:00 New York under Thomson Reuters. The two-second tier stopped July 8, 2013. Bloomberg distributes from January 2015 | Partial. The end of the 09:55 tier is unverified |
| EIA petroleum report | Wednesday 10:30 New York. Holiday weeks move to Thursday at 11:00 in earlier years and 12:00 now. EIA keeps no archive of past schedules | Partial. [Current schedule](https://www.eia.gov/petroleum/supply/weekly/schedule.php) |
| EIA gas storage | Thursday 10:30 New York. A Tuesday or Wednesday holiday moves it to Friday 10:30, a Thursday holiday to Wednesday noon | Verified. [Schedule](https://ir.eia.gov/ngs/schedule.html) |
| API bulletin, rig count | Tuesday about 16:30 New York, Wednesday after a Monday holiday. Rig count at noon Chicago on the last workday of the week | Partial |
| CFTC positions | Friday 15:30 New York. Delayed in 2013, 2019, 2023 and 2025 | Verified. [Special announcements](https://www.cftc.gov/MarketReports/CommitmentsofTraders/HistoricalSpecialAnnouncements/index.htm) |
| UK statistics | 09:30 London. Market-sensitive releases at 07:00 from March 25, 2020 | Verified. [ONS calendar](https://www.ons.gov.uk/releasecalendar) |
| Swiss CPI | 09:15 Zurich through 2018, 08:30 from January 2019 | Verified |
| Japan | Tankan 08:50 and CPI 08:30 Tokyo | Verified |
| Euro area HICP, OPEC meetings | 11:00 Berlin for Eurostat is unverified. OPEC's press releases were unreachable | Open |

FRED's [release dates](https://fred.stlouisfed.org/docs/api/fred/release_dates.html) give dates as published by each source, with no clock time and no publication stamp. They can cross-check dates and cannot supply `known_at`.

### Contract terms

| Products | Rule found | Status |
| --- | --- | --- |
| ES, NQ, YM, RTY | Final settlement at the special opening quotation on the third Friday, trading ends at the cash open (08:30 Chicago). Quarterly | Partial. Reported from a 2020 filing whose identifier is not yet recorded |
| 6B, 6E, 6J, 6S | Trading ends 09:16 Chicago on the second business day before the third Wednesday. Monthly serials for 6E, 6J and 6B from February 27, 2017 | Partial |
| 6L | Trading ends on the last Brazilian central-bank business day of the prior month. Cash settled to PTAX. Monthly. The time moved from 14:00 to 09:15 Chicago from the October 2011 contract. Year-end dates deviate | Verified rule, partial time |
| CL | Trading ends the third business day before the 25th of the prior month, adjusted when the 25th is not a business day. The rule and the specification page word this differently | Partial. Reported from 2012 and 2018 filings whose identifiers are not yet recorded |
| NG | Trading ends the third business day before the delivery month | Partial. Reported from a 2012 filing whose identifier is not yet recorded |
| GC, SI, PL | Trading ends the third-last business day of the delivery month. First notice on the last business day of the prior month is derived. Final-day times of 12:30 (GC) and 12:25 (SI) Chicago rest on secondary sources | Partial |
| ZN | No trading in the last seven business days of the month. Final day ends 12:01 Chicago. Quarterly | Partial. Reported from a 2009 filing whose identifier is not yet recorded |

Tick changes found: 6J halved June 22, 2015, 6E January 11, 2016 and 6S May 2, 2022. No 6B change was found. The other products showed the same tick wherever checked, which does not cover the whole period. Weekly options were added in stages (ES Wednesday 2016, Monday 2017, Tuesday and Thursday 2022, with similar steps for crude and gold in 2014–2024), so expiry-day counts differ by era.

## Sources

| Need | Source | Limits |
| --- | --- | --- |
| CME hours, holiday schedules, settlement and rule changes | CME notices, special executive reports, rulebook chapters, CFTC self-certification filings, archived holiday calendar files | Early years depend on web archive coverage |
| Contract terms by date | Databento `definition` schema. CME product reference files and expiration calendar. Clearing advisories | Reference files on the public listing start after the development period. Only Paul submits Databento downloads |
| Actual halts | Databento `status` schema. CME incident notices | Sparser early status history. Databento describes data before May 21, 2017 as a legacy-feed backfill |
| Other venues | pandas-market-calendars for holidays, checked against each exchange's notices | Regular-hours regimes are not dated in the library for the CME calendars |
| US releases | Agency release schedules and archives. ALFRED release dates. Federal Reserve calendars | Dates are easier to recover than times and publication stamps |
| Non-US releases | Central bank and statistical office calendars | Historical publication stamps are rare |

## Order of work

1. Sections A and B for one product group at a time, in this order: metals (extends verified GC work), equity index, Treasuries, energy, FX. Start each group with its earliest regime and one holiday-heavy month, then fill years.
2. Section C for the same group, checked against volume.
3. Shared US releases and FOMC for the development period (section F), since they serve all 15 products.
4. Sections D and E per group, starting with the venues in the group's row above that trade during liquid Globex hours.
5. Unscheduled events last, as an exclusion and annotation table. The exception is an outage or closure that changes a period's coverage: an otherwise available date treats empty scheduled seconds as ordinary silence, so that evidence belongs to the period's admission. The period stays pending until the rebuilt output marks the affected seconds unknown or excluded, not merely until the outage is recorded.

Admit a product-period to the full-history build, first time or after a correction, only when A and B are complete for it, the boundary audit over independently chosen UTC bounds shows no bar outside its assigned segments, the shard builds successfully, its output marks the seconds of coverage-changing outages unknown or excluded, and it meets the [continuous ordinal requirement](plan.md#before-expanding-to-the-full-archive). An explained bar does not satisfy the gate. When a correction moves a final close or changes the scheduled count, recheck the successor's predecessor close and ordinal. The planned regression covers a too-early close left pending after explanation, its correction, the successful rebuild and a stale successor that still fails. Clocks from C–F can be added later as new editions without changing partitions.
