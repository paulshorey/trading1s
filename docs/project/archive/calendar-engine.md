# Reference calendar in the OHLCV engine

The source-shard recipe below feeds the [one-second publisher](../one-second-decisions.md#build-and-inspect). The GC entry filter and its results describe the archived calendar comparison.

## Source partitions (Step 1)

`uv run research reference-sessions PRODUCT START END OUTPUT` builds monthly native shards, splitting again at a tick change. Dates are inclusive clearing dates. The builder reads the reference edition for each segment, delivery month, expiry, first notice, tick and multiplier. A shard records its edition, first ordinal and previous clearing date and close. GC's ordinal is anchored to the verified January 4, 2021 benchmark. Other products start at their first reference segment. Use the reference shards together in chronological order; some older exploratory shards used a local ordinal of one.

A range build checks the parent checksum and streams its DBN records forward once. It stages one shard of original native rows on disk and rereads those rows to reconcile the published partitions. Add `--verify-windows` to compare every bulk window against second-by-second replay. The optional parity receipt records the source manifest and counts. The part of a segment beyond the requested native archive is unknown, even when its earlier seconds contain prints. When a whole scheduled segment has no outright bar for the product, every delivery retains an unknown interval there. A silent delivery in a segment with product activity still needs mapping, listing evidence and available source coverage. Pass consecutive shard directories to `feature-view` in order to carry per-delivery state and re-rank the front at shard boundaries. Standalone decision, indicator and pivot commands are bounded-shard diagnostics. Features start a new warm-up at a tick change. Raw validation may span the archive; feature and label builders reject reserved dates from September 1, 2026 onward.

Documentary listing dates live in `listings.csv` and `market.calendar_listing`. The initial rows cover the five RTY launch contracts. Elsewhere the first observed UTC bar date provides an upper bound on the listing date. Within that UTC day, seconds before evidence remain unknown. A listing boundary affects pre-listing price and indicator coverage. With a verified full native scan, the previous session’s traded volume includes every print even when the listing time is unknown. A contract needs positive completed prior volume and a current dated mapping to lead. A raw symbol without a resolved delivery month stops the build for investigation.

The policy excludes cash-settled deliveries on their last trade date. GC keeps the seven-calendar-day buffer before the delivery month, capped at first notice or last trade. Other physically delivered products use a research buffer of seven calendar days before the earlier of first notice and last trade, using last trade where the reference has no first notice. These are historical research assumptions. Deliverable FX and NYMEX energy use end-of-trading delivery procedures. [CME FX delivery](https://www.cmegroup.com/markets/fx/fx-delivery) · [NYMEX crude oil rules](https://www.cmegroup.com/content/dam/cmegroup/rulebook/NYMEX/2/200.pdf) · [NYMEX natural gas rules](https://www.cmegroup.com/content/dam/cmegroup/rulebook/NYMEX/2/220.pdf)

## Decision clocks (Step 3)

`uv run research reference-clocks SOURCE OUTPUT` checks every source date and interval against the resolver and returns a manifest. The separate dataset stores sparse instants once for the product. It pins the source manifest, reference edition, coverage, units, event order, calculation code and payload hash. Each applicable event exposes seconds since the preceding occurrence and until the next scheduled one, plus a flag on each side for approximate timing. Unknown distances and their flags are missing. At an exact scheduled event both distances can be zero. An unscheduled event can only reset the elapsed clock. The four session clocks use segment opens and closes, including breaks and shortened sessions.

Call `ClockDataset(manifest_path, source_sha256, product).at(trade_date, ends_ns)` from `backtest_runner.reference_clocks` for all columns at any completed seconds, or pass a list of named events as the third argument to `at`. London cash, Shanghai cash and Shanghai futures have distinct names. Feature-view builds also publish segment and FOMC clocks for each delivery feature day. The original sealed indicator files remain readable by their recorded schema. The reference builder verifies its current edition when consuming a reference shard. After a calendar edition changes, publish newly verified shards into a separate directory before rebuilding dependent features. The historical checkout and pinned artifacts reproduce the earlier edition.

## Frozen GC comparison (Step 5)

Run these commands from the primary checkout:

```sh
uv run research reference-clocks data/research/gc-history-v4/GC-2021 data/research/reference-clocks
uv run research simulate-gc-2021 data/research/gc-calendar-simulations --calendar-clocks PATH_TO_MANIFEST
uv run research simulate-gc-2021 data/research/gc-calendar-simulations --calendar-clocks PATH_TO_MANIFEST --calendar-policy
```

The first simulation attaches the clocks and replays the four control policies. The second adds the original combined price/RSI/volume rule with an entry veto. It requires more than 300 seconds until the segment closes and vetoes new entries within 300 seconds on either side of an exact FOMC statement, CPI or US employment report. Approximate and missing release times do not trigger the veto. A missing segment close prevents a new entry. The comparison uses the original common eligible minute closes, execution rules and costs. It manages existing positions identically across policies. The September 2026 holdout remains reserved.

### GC 2021 results

Both replays used 252 sessions and 334,636 common eligible minutes. The attached clocks reproduced the published four control ledgers. The table reports realized USD for the combined one-contract rule.

| Scenario | Entry filter | Closed trades | Gross P&L | Net P&L |
| --- | --- | ---: | ---: | ---: |
| Base costs | Original | 7,593 | −$18,810 | −$208,635 |
| Base costs | Calendar | 7,555 | −$18,320 | −$207,195 |
| Doubled costs | Original | 7,703 | −$21,710 | −$406,860 |
| Doubled costs | Calendar | 7,663 | −$20,930 | −$404,080 |

At base costs the calendar rule closed 38 fewer trades. Its $1,440 improvement comprised $490 of gross movement and $950 of avoided modeled costs. Both rules lost money before costs. An independent check reconciled the original trade ledger and checked the signal time of every filtered trade against the segment and release records at both costs.

The clock dataset ID is `35cb834c4b69180e6540da1e406c4610bbaf82d77ddef72ded59fef02ace91ee`. The base comparison run ID is `958e07789edb2b2c76a1cf8b38719f596b5ba9f443cd0788675126115f7e34f5`. The doubled-cost comparison is `86eae2f5ac5526f80bb785b6eb6dcc8dd110c39014cf10cd5efcb095942626c3`.

### Source verification

The source planner validated the boundaries, terms and ordinal continuity for 2,887 monthly or tick-regime shards covering 60,517 product trade dates. Raw partition and replay checks used the bounded fixtures below. Raw fixture checks reconciled the 2017 RTY launch, Thanksgiving 2012 GC and the January 2016 euro tick change. Across those fixtures 5,316,450 bulk windows matched incremental replay. GC retained 69,300 seconds with no product prints as unknown. A source-only check reconciled 11,894 outright records across all 15 products on the partially archived November 30, 2026 clearing date. Each product marked the scheduled time beyond the archive end unknown.
