# Futures continuity and session partitions

## Which history exists

Keep vendor jobs immutable. The requested range belongs to the parent query. Record first and last observed outright dates separately, and keep contract listings, vendor dataset conditions, the exchange calendar and actual observations as distinct evidence. A missing OHLCV bar alone establishes neither a closure nor a data outage. A known pre-listing interval is ineligible for dataset generation, pair joins, labels and orders. A contract with no dated mapping is unavailable to the simulation.

CME first listed RTY on Sunday July 9, 2017 for the July 10 trade date. The earlier portion of its 2010-start request contains no RTY records to remove. Retain the original DBN, manifest and checksums. Display requested and observed intervals separately in the catalog in the next coverage release. Other products can have quiet or missing dates after their first observation. [CME listing notice](https://www.cmegroup.com/notices/ser/2017/04/SER-7877R.pdf)


### Observed outright coverage

Streaming all 15 parent archives through August 30, 2026 UTC, we counted distinct UTC dates containing at least one dated, mapped outright. The interval ends before the reserved holdout. The longest blank interval counts consecutive calendar dates between two observations and includes weekends and holidays. These counts cannot certify venue-session completeness.

| Product | First outright UTC date | Observed UTC dates | Longest internal blank (days) |
| --- | --- | ---: | ---: |
| 6B | 2010-06-06 | 5,037 | 3 |
| 6E | 2010-06-06 | 5,037 | 3 |
| 6J | 2010-06-06 | 5,037 | 3 |
| 6L | 2010-06-14 | 4,507 | 15 |
| 6S | 2010-06-06 | 5,037 | 3 |
| CL | 2010-06-06 | 5,041 | 3 |
| ES | 2010-06-06 | 5,037 | 3 |
| GC | 2010-06-06 | 5,039 | 3 |
| NG | 2010-06-06 | 5,040 | 3 |
| NQ | 2010-06-06 | 5,037 | 3 |
| PL | 2010-06-06 | 5,040 | 3 |
| RTY | 2017-07-09 | 2,848 | 2 |
| SI | 2010-06-06 | 5,039 | 3 |
| YM | 2010-06-06 | 5,042 | 3 |
| ZN | 2010-06-06 | 5,042 | 3 |

All 15 had outright records on August 30, 2026 UTC. The sparse 6L archive has no outright observations June 16–30, 2010 inclusive. For GC and several other products, September 23–25, 2014 UTC have no outright observations and the vendor marks all three dates degraded. Keep these slots unknown and exclude affected windows and labels. To certify continuity, compare every eligible contract-session with its effective-dated calendar, known listing and coverage status before publishing a tradable product-day.

## How to stitch the product

1. Stream the parent DBN in timestamp order. Resolve every instrument ID with the UTC date's vendor mapping. Partition each outright by exchange trade date and delivery month. Retain raw symbol, ID, integer prices, volume and source hash. Exclude spreads from outright features. Use venue session boundaries even when they cross UTC midnight or a holiday. Resolve overlapping source jobs explicitly before building.
2. Build a dated selection table keyed by product and **next trade date**. Before its open, rank eligible, mapped outrights by the preceding completed session's reliable volume. Initialize with an earlier completed session or abstain. On ties retain the incumbent, otherwise use nearest eligible expiry. Allow only forward rolls. Enforce product-specific first-notice/last-trade safety cutoffs from verified definitions, particularly for deliverables. Record candidates, input date, volume, reason and chosen delivery. With insufficient prior coverage, abstain and record why. Compare single-day versus persistent volume leadership as a declared rule variant.
3. Use the selected delivery's own warmed state. A product series is a view into per-contract rows. Orders, stops and fills retain their original delivery. Flatten or explicitly close/reopen under modeled costs at roll. Mask return labels that cross a delivery change unless modeling both legs. Keep outright prices for execution. Never calculate a return, pivot or ATR across the inter-contract price jump.
4. Carry windows over scheduled closures within a delivery. A sparse partition plus scheduled intervals defines its base clock. Within a covered mapped date an absent second means no reported trade. On degraded or unmapped dates suppress window prices; preserve partial observed volume. Missing entire contract-session partitions reset pilot warm-up. Before production, classify those absences using definitions, coverage and instrument status, and persist the dense eligibility mask and dated mappings for downstream readers.

## Historical calendars are an immediate gate

A July 2010 GC check found 1,449 of 483,917 parent records outside the inherited calendar within the pilot scan bounds. CME documented the regular close at 4:15 p.m. Chicago time then, versus the later 4:00 p.m. close. Preserve every record and quarantine mismatching periods. Verify effective dates, holiday/early-close overrides, session breaks and DST before recalculating the fixed-origin ordinals. The v4 native bar calendar corrects the regular-close regime and the July 2010 holiday, and the 2021 benchmark incorporates verified holiday trade dates. Fixed-origin phases can still change when remaining historical holiday schedules are validated. See the [GC calendar benchmark](gc-calendar-benchmark.md). [Historical GC hours](https://www.cmegroup.com/trading/metals/files/MT-023_NewMetals_WhitePaper_SR.pdf) · [CME contract specifications](https://www.cmegroup.com/markets/metals/precious/gold/specs)

CME Globex assigned both Thanksgiving 2021 trading segments to November 26. The pilot records that date correction in the manifest and preserves the closure separating the segments. The annual benchmark also handles five verified 2021 Monday holiday groupings. Other years still need dated calendar checks. [CME Globex 2021 Thanksgiving schedule](https://www.cmegroup.com/tools-information/holiday-calendar/files/2021-thanksgiving-holiday-schedule.xls)

## Operating the pilot

Run `uv run research session-pilot 2021-11 data/research/gc-history-v4` from the primary checkout. It verifies the vendor manifest, writes sparse native arrays into a staging directory, reconciles them with a second UTC-day read using the same source scanner and mappings, and compares all bulk OHLCV and quality emissions with second-by-second replay. The scan covers the interval from the first scheduled open through the last scheduled close. Closure intervals beyond those month boundaries require the historical calendar cross-check. The pilot publishes only after verification and requires at least one outright observation. An identical rerun verifies the existing partition checksums. Choose a new output root to retain both versions when a rebuild differs. The manifest records source digests, trade-date overrides, dated session intervals, scheduled seconds, UTC conditions, per-contract counts, volume and partition digests.

The bulk and incremental implementations consume completed seconds. The three streams emit only at their own step boundaries. The forecast layer must join the latest completed value as of each decision. Consumers must mask warm-up, empty and gap prices. These windows supply price and volume only. Bid/ask spread, trade direction, queue position, intrasecond price order, and stop-versus-target priority remain unobserved. Execution requires explicit cost, latency, gap-fill and ambiguity assumptions before a portfolio test.
