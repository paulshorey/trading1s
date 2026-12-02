# Reference calendar in the OHLCV engine

## Source partitions (Step 1)

`uv run research reference-sessions PRODUCT START END OUTPUT` builds monthly native shards, splitting again at a tick change. Dates are inclusive clearing dates. The builder reads the reference edition for each segment, delivery month, expiry, first notice, tick and multiplier. A shard records its edition, first ordinal and previous clearing date and close. GC's ordinal is anchored to the verified January 4, 2021 benchmark. Other products start at their first reference segment. Use the reference shards together in chronological order; some older exploratory shards used a local ordinal of one.

A range build checks the parent checksum and streams its DBN records forward once. It stages one shard of original native rows on disk and rereads those rows to reconcile the published partitions. Add `--verify-windows` to compare every bulk window against second-by-second replay. The optional parity receipt records the source manifest and counts. The part of a segment beyond the requested native archive is unknown, even when its earlier seconds contain prints. When a whole scheduled segment has no outright bar for the product, every delivery retains an unknown interval there. A silent delivery in a segment with product activity still needs mapping, listing evidence and available source coverage. Pass consecutive shard directories to `feature-view` in order to carry per-delivery state and re-rank the front at shard boundaries. Standalone decision, indicator and pivot commands are bounded-shard diagnostics. Features start a new warm-up at a tick change. Raw validation may span the archive; feature and label builders reject reserved dates from September 1, 2026 onward.

Documentary listing dates live in `listings.csv` and `market.calendar_listing`. The initial rows cover the five RTY launch contracts. Elsewhere the first observed UTC bar date provides an upper bound on the listing date. Within that UTC day, seconds before evidence remain unknown. A contract needs positive completed prior volume and a current dated mapping to lead. A raw symbol without a resolved delivery month stops the build for investigation.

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
