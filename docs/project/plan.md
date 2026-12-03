# OHLCV-1s conversion plan

Implement and validate each boundary before switching its consumers. The GC partition and window pilot passed. No historical tick results or weights qualify as a baseline on the new dataset.

## Immediate continuity work

The [GC benchmark](gc-calendar-benchmark.md) covers dated front selection and a product-year of replay. July 2010 covers the COMEX close-time change and holiday assignment. The [decision view](decision-view.md) joins each selected delivery’s warmed windows. The [per-delivery feature archive](delivery-features.md) publishes Step 2 indicators, confirmed Step 3 structure and dated clocks with a separate front decision. Dated editions extend validation to bounded CL, RTY, ZN and January 2022 GC sessions. See the [results](status.md) and the rollout gates below.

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

Compute time before and after opens, closes and publicly scheduled releases from the [reference calendar](reference-calendar.md). Each event type gives the time since its previous occurrence and until its next scheduled one. An unscheduled event never supplies a countdown. External market sessions and release calendars can be added independently of the price/RSI/volume baseline. For each market, record the venue and session (for example, Shanghai cash equities versus Shanghai futures), historical timezone and daylight saving rules, dated segments, breaks and holiday exceptions. Preserve unknown periods. For each announcement, record the time it was actually released and its source. An unscheduled communication can first affect decisions at its recorded time.

Build a versioned allowlist and one feature manifest per training dataset. Fingerprint calendar, feature order, units, costs and source hashes. Reject copied tick-model artifacts.

The [calendar engine](calendar-engine.md) implements reference-backed source shards, per-event decision clocks and the frozen GC entry filter. Validate the calendar-only change on the sealed GC year and verify each new product-period before admitting it.

### Before expanding to the full archive

1. Retain the GC annual roll, early-close, degraded-coverage and historical calendar regressions. The CL negative-price session, ZN fractional-tick/DST pair and RTY launch with silent listed deliveries now have native source and replay checks.
2. Build each new product-period from dated reference evidence. The generic CLI supports session partitions, standalone decision/indicator/pivot views and a resumable per-delivery feature archive. Use the [bar activity audit](contract-continuity.md#auditing-historical-session-boundaries-from-bars) to check candidate boundaries and investigate silent periods. Record abstentions and reset reasons. Complete listing, aliases, cutoff and holiday evidence for the remaining product-dates, following the [event and calendar research checklist](event-calendar-plan.md). Anchor local fixture ordinals before attaching more history.
3. Keep a restart regression spanning a roll and a year boundary. Use the [measured source and feature costs](delivery-features.md#bounded-source-and-cost-measurements) when sizing batches. Admit complete, verified product-periods individually. Reserve the September 2026 holdout and freeze the evaluation splits before fitting.

## 4. Research loop

Steps 1 to 3 certify data and features one product-period at a time. That path is slow by design. Discovery runs beside it on a lighter path, in this order. Each item states what exists.

1. **Frozen periods.** `backtest_runner.periods` holds the development, confirmation and holdout periods of the [roadmap](roadmap.md#how-results-are-judged). Implemented: the period bounds, `research_dates` (a range must stay inside one named period and never reach the holdout) and `record_confirmation_read` (appends one line with the stated purpose to `data/research/confirmation-reads.jsonl`). The research panel calls both: it builds the development period by default, and a confirmation build needs a stated purpose and is logged. Planned: the certification workflow, one logged read per frozen candidate, and defined behaviour for a failed or retried read.
2. **Research panel.** One row per scheduled minute of the causally selected front contract, for ES, NQ, CL, GC, ZN and 6E first. Minute bars come from the one-second bars with activity counts, realized variance, and the volume of rising and falling one-second bars (a candle-direction proxy, not aggressor volume). Sessions, trade dates, expiries and ticks come from the reference calendar. Labels live in separate files: forward returns at 5, 15, 60 and 240 scheduled minutes in volatility units, favourable and adverse excursion, the outcome of a volatility-scaled bracket, and forward realized volatility. Implemented for the development period of those six products: `uv run research panel`, described in the [research-loop guide](research-loop.md). Its front choices and volumes were checked against the certified GC 2021 benchmark.
3. **Cost against volatility.** The round-trip cost in ticks divided by the typical move over each horizon, by product, year and hour. A horizon is pursued only where this ratio leaves room. Calibrate the one-adverse-tick assumption against the MBP-1 archive of the source project where it overlaps. Implemented as the `cost` and `spreads` studies. The spread sample covers nine days of five products.
4. **Information screens.** Rank correlation of every input with every forward label, by product and era, with whole trade dates resampled and products pooled. Event studies around each calendar event type for both drift and volatility. Declare the screen before reading it and count every variant. Implemented as the `screen` and `events` studies.
5. **Missing input families.** Daily and weekly momentum, prior-day levels, overnight and opening ranges, one-second activity, realized volatility and signed-volume proxies, expiry and roll distance, and related products' recent moves. Each must pass the screen to stay. Implemented in the panel except overnight and opening ranges and weekly momentum beyond 20 dates. The panel's range structure approximates the engine's close-confirmed pivots and does not replace them.
6. **Models.** A volatility model and a bracket-outcome model for a simple trend rule's side, fitted walk-forward by year with a purge at least as long as the longest label, calibrated on earlier folds, and compared with prevalence and persistence baselines. Train on decision-time inputs only, never silently shorten a horizon, and score identical eligible rows across variants. Minutes that share a target interval are correlated, so intervals resample whole clearing dates. The policy trades when expected payoff exceeds cost by a declared margin. Implemented as the `volatility`, `direction` and `bracket` studies, with one untuned gradient-boosting configuration. Probability calibration on earlier folds is not implemented.
7. **Certification.** A candidate that passes on development folds is frozen, rebuilt through Steps 1 to 3 for its products and periods, replayed second by second, audited, and then read once on the confirmation period. Planned. The first candidate is the model-filtered trend rule of the [guide's results](research-loop.md#results-on-the-development-period). It has not been frozen or certified, and the confirmation period has not been read for it.

Exploration results use the panel's own fills-free arithmetic and are labelled as such. They rank ideas. They do not establish an executable edge.

## 5. Execution and policy experiments

The [first GC 2021 bar simulator](gc-bar-simulator.md) implements the fixed price, RSI and relative-volume comparison with a single contract per policy. The probability policy, calibrated cost model and broader experiments remain ahead.

Replace quote-arrival fills, queue assumptions and measured-spread floors throughout `execution`, `targets`, `dataset`, `yardstick` and `policy`. A signal at bar close may first act on a later eligible observed bar under an explicit latency assumption. Model fees, spread/slippage in ticks and stress multipliers per product. Specify gap-through-stop fills, limit touch versus trade-through, unfilled orders, and simultaneous stop/target hits. Use conservative ordering and report ambiguous counts plus outcome bounds. An OHLC range cannot establish a fill or the order of excursions.

Compare a frozen probability policy and simple trend baseline with equal risk and one portfolio. Switch the higher-timeframe trend filter, entry timing, volume and RSI confirmation, and break-even stop independently. Predeclare the favorable excursion that arms the break-even stop in slow ATR units and apply the modification only after that observation. Include fixed-stop control, intraday versus overnight holding, session exits and roll handling. Record costs and switches with every run.

## 6. Storage, UI and retirement

Keep raw DBN immutable. Store streamed research partitions on disk and use versioned file identities for derived rows. Size the proposed feature store from measured rows, bytes and throughput. Introduce new numbered database migrations for bar provenance, partitions and run/model metadata in the fork's `trading1s` database. Never repurpose copied MBP table columns or rewrite applied migrations. Build/retry tests must prove identical partition checksums and atomic registration.

Restore run setup, backtest, replay, trade inspector and training commands individually after their fixtures, source guards, provenance and bulk/incremental comparisons pass on bars. Distinguish assumed fills and costs in output. Then retire copied tick-only modules, migrations' runtime consumers, example specs, feature registries, UI components and legacy tests after checking imports and historical reproducibility. Keep historical result documents labeled. Approve paper/live trading separately after parity and latency checks.

The [decision-time structure guide](structure-training.md) defines individual training columns, delivery warm-up, the persistent invalidation rule, PostgreSQL publication and the fixed RSI timeframe comparison.
