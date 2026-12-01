# OHLCV-1s conversion plan

Implement and validate each boundary before switching its consumers. The GC partition and window pilot passed. No historical tick results or weights qualify as a baseline on the new dataset.

## Immediate continuity work

The GC 2021 benchmark implements dated front selection and expands replay verification to a product-year. July 2010 is the regression fixture for the COMEX close-time change and cross-closure holiday assignment. See the [benchmark](gc-calendar-benchmark.md) and [results](status.md). The [decision view](decision-view.md) joins the selected delivery’s warmed windows each second and records coverage, roll and horizon masks. The indicator sidecar warms same-phase RSI and ATR on each verified delivery before joining the selected values. The close-confirmed pivot pilot processes each observed delivery independently. Front selection is limited to the seven verified deliveries. Expand dated listing, intent and expiry evidence and validate holiday schedules before enabling new products or years. Surface requested versus observed ranges in the catalog, beginning with RTY.

## 1. Archive to per-contract sessions

The range-aware catalog, checksum verification, native contract-day reader and catalog UI are implemented. The initial jobs are unsplit. The copied daily-file catalog, DB registration and tick decoder assume daily payloads and cannot register these jobs.

- Stream each parent file once in bounded batches. Build resumable partitions by contract and date with the source job/hash, builder version, dated instrument mapping and input interval. Detect overlaps and duplicate records before publishing a partition atomically. Benchmark GC for one month and a product-year before sizing storage or launching 15 products.
- Validate UTC timestamps, OHLC bounds, signed prices (including negative energy prices), volume, tick grids, duplicate seconds, condition dates, symbol changes, spreads and off-calendar bars. Audit exchange calendars, historical hours, tick values, contract multipliers and listing dates per product. Definitions and historical event schedules are separate inputs with their own provenance.
- Use completed prior-session volume for a causal front contract decision. Specify ties, expiry, overnight sessions and missing evidence. Warm features on each actual contract. Avoid a synthetic roll gap in indicators, labels or returns.
- Materialize scheduled-open seconds with explicit quality. Distinguish observed bars, a verified no-trade slot, a degraded/unknown slot and a closed market. Make carried prices and zero-volume no-trade rows identifiable. Never fill an outage with invented trades. Compare per-contract counts, OHLC and total volume against the native reader across a session, closure and roll.

## 2. Bars to windows and indicators

Add a native bar input at the engine boundary. The existing trade arrays, `stage_bar_1s`, `metrics` and book fields cannot act as an adapter. No synthetic open/high/low/close prints, timestamps, sides or quote records. Separate base OHLCV and quality from optional source-specific metrics.

Reuse the calendar ordinal and timeframe classes. Merge 1s into completed 10s and 1m steps with first open, maximum high, minimum low, last close and summed volume. Compute each rolling window from 60 scheduled step rows and each indicator from same-phase, non-overlapping windows. The decision builder joins only completed middle and slow rows as of each second. Preserve warm-up across closures within a contract. Verify equal output across single-second, arbitrary chunk and session replay, including early closes and missing observations.

Use an explicit, versioned tick-size floor for ATR distances in price units. Keep execution costs separate. Test scale invariance, zero ranges and negative/near-zero prices before enabling any percentage or log transform. Register only available inputs. Book imbalance, spread, depth, microprice, order flow, aggressor volume, CVD, trade count/size distributions, true trade VWAP and subsecond timing are unavailable. Candidate volume signals include relative participation against a trailing same-session-phase baseline and volume on pullbacks versus trend legs. Price-weighted volume or candle direction are proxies and need distinct names.

## 3. Causal structure and clocks

Compute ATR pivots of price and RSI, normalize RSI moves in RSI units, and record the extreme and its later confirmation separately. Begin with close-based price confirmations. Define ambiguous high/low crossings before testing a range-based variant. Snapshot pivot state each second. Test HH/HL/LH/LL, consolidation, ATR expansion between confirmed pivots, price/RSI agreement or divergence, and whether relative volume confirms a move. Test that later data never revises a published signal.

Compute time before/after opens, closes and publicly scheduled releases using the schedule available on the decision date. Preserve unknown historical schedules and DST/holiday exceptions. Build a versioned allowlist and one feature manifest per training dataset. Fingerprint calendar, feature order, units, costs and source hashes. Reject copied tick-model artifacts.

### Before expanding to the full archive

1. Keep the GC product-year for roll, closure, missing-data, causal-prefix and replay regression. Add small dated slices of CL across zero/negative prices, a fractional-tick product such as ZN, and RTY around its observed history start. Include a quiet delivery, a historical session-rule change, a DST transition and an early close. Reconcile actual contract rows, partial coverage and dated tick definitions before enabling each product.
2. Generalize the bounded session/decision/indicator CLI using product-specific listing, last-trade, delivery and calendar evidence. The inherited product table lacks CL and ZN, among others. Supply effective-dated definitions alongside each calendar. Enumerate all observed outrights by dated identity. Produce per-delivery indicators and pivots before joining a separately validated front policy. Preserve a reason for every omitted date or partition. The GC indicator sidecar currently publishes only selected decisions.
3. On adjacent date shards spanning a roll and year boundary, prove restarts and incremental appends equal uninterrupted history, including source hashes, warm-up, indicator and pivot state. Measure runtime, disk and peak memory on liquid and quiet contracts, including the cost of reading each parent archive. Then backfill validated products and dates in resumable batches. Keep the reserved holdout isolated from feature selection and evaluation.

## 4. Outcomes and probability model

Predeclare a primary near-term horizon (proposed 5 minutes) and auxiliary horizons (proposed 15, 60 and 240 minutes). Define a rising, falling or unchanged close against the decision close at the specified future scheduled slot. Record gaps, roll crossings, session ends and censored outcomes. Never silently shorten a horizon. Train on decision-time features only. Store labels separately, and score identical eligible rows across variants.

Get approval for the periods in the [roadmap](roadmap.md) and implement them in the bar dataset builder before fitting. Walk forward with a purge at least as long as the longest label, fit calibration only on earlier folds, compare against historical class frequencies and a simple trend rule. Predeclare tests adding RSI structure, volume confirmation, calendar context and each timeframe individually. Include calibration by side, product and era. One-second observations sharing a target interval are correlated.

## 5. Execution and policy experiments

Replace quote-arrival fills, queue assumptions and measured-spread floors throughout `execution`, `targets`, `dataset`, `yardstick` and `policy`. A signal at bar close may first act on a later eligible observed bar under an explicit latency assumption. Model fees, spread/slippage in ticks and stress multipliers per product. Specify gap-through-stop fills, limit touch versus trade-through, unfilled orders, and simultaneous stop/target hits. Use conservative ordering and report ambiguous counts plus outcome bounds. An OHLC range cannot establish a fill or the order of excursions.

Compare a frozen probability policy and simple trend baseline with equal risk and one portfolio. Switch the higher-timeframe trend filter, entry timing, volume and RSI confirmation, and break-even stop independently. Predeclare the favorable excursion that arms the break-even stop in slow ATR units and apply the modification only after that observation. Include fixed-stop control, intraday versus overnight holding, session exits and roll handling. Record costs and switches with every run.

## 6. Storage, UI and retirement

Keep raw DBN immutable. Store streamed research partitions on disk and use versioned file identities for derived rows. Size the proposed feature store from measured rows, bytes and throughput. Introduce new numbered database migrations for bar provenance, partitions and run/model metadata in the fork's `trading1s` database. Never repurpose copied MBP table columns or rewrite applied migrations. Build/retry tests must prove identical partition checksums and atomic registration.

Restore run setup, backtest, replay, trade inspector and training commands individually after their fixtures, source guards, provenance and bulk/incremental comparisons pass on bars. Distinguish assumed fills and costs in output. Then retire copied tick-only modules, migrations' runtime consumers, example specs, feature registries, UI components and legacy tests after checking imports and historical reproducibility. Keep historical result documents labeled. Approve paper/live trading separately after parity and latency checks.
