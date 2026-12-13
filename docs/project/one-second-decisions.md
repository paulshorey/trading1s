# One-second decision data

The chart, rule-study exporter, model fitter and single-position replay read the same versioned decision dataset. A product has one row per completed scheduled second. The clearing date can contain several segments. Each delivery warms on its own history before front selection. An abstention has rows, calendar features and a reason.

## Build and inspect

From a checkout with the native archive, build a verified development product-period. Multiple adjacent sources for the same product can follow the command. The optional `--through YYYY-MM-DD` publishes a prefix and a subsequent invocation resumes from its last delivery checkpoint.

```sh
uv run research seconds data/research/gc-history-v4/GC-2021
pnpm dev
```

Open [the explorer](http://localhost:4400/signals/) or [the inventory](http://localhost:4400/inventory/). Both chart addresses, `/signals/` and `/panel/`, use the same reader. The chart opens with **Rolling 1m @ 1s** candles. Select **Rolling 1h @ 1s** for the hour or **Display OHLC** to aggregate observed bars at the current zoom. Use **Inspect seconds** to zoom around the center. Chart buckets end inside a single contract and session segment. The cursor shows the last decision in each bucket. Shading marks whole excluded sessions. Roll markers name the outgoing and incoming contracts when both are known. Page warnings and loading messages appear at the bottom of the sidebar. Archived panel, simulator and inventory screens remain accessible with `?archive=1`.

Hover over a decision to see the delivery, any session exclusion or coverage gap, and the readiness requirement for each unavailable input. Peer inputs identify the dataset pin they require.

`GET /api/seconds/catalog` returns each product's current dataset fingerprint. Pin that mapping for a reproducible read. `GET /api/seconds/timeline?product=GC` returns definitions, readiness requirements, segments, contracts and exclusions. `GET /api/seconds/window` takes product, start and end in UTC seconds, display step, comma-separated columns and optionally candle (`display`, `1m`, `1h`), `where` (condition clauses to shade matching buckets) and pins (a JSON object). The interval is open on the left and closed on the right.

### Inspecting charts with AI agents

Click any candle in `/signals/` to pin a decision second (the URL hash records `p`, `a`, `b`, `c`, `candle`, `s`, `at`, `w`, `pv`, `run` and `pins`), jump directly to a UTC timestamp, toggle calendar events, overlay causal confirmed **Pivots** (`1m`, `15m`, `60m` on Price and the matching `rsi_<frame>` pane, where markers track pivots of the phase-averaged RSI and respect the chart's decision-time right-edge cutoff), overlay published **Replay** runs (retrospective simulation outcomes: entry/exit markers, dotted trade paths colored by closed outcome, initial volatility-scaled stop/target bracket boxes, a compact full-run **Replay Equity (net ticks)** pane and `◀ Trade` / `Trade ▶` stepping), search conditions with **Find where**, copy a structured Markdown snapshot via **Copy for AI** / **Snapshot**, or save and generalize positive and negative pattern examples in **Tags** (`data/research/annotations.jsonl`, development dates only).

```sh
uv run research second-inspect --url '/signals/#...'
uv run research second-inspect --product GC --start 2021-11-23T14:30:00Z --end 2021-11-23T15:30:00Z --at 2021-11-23T15:10:00Z --columns rsi_15,rsi_low_class_15,mom_60
uv run research second-find GC --where "rsi_low_class_15 = 1; price_low_class_15 = -1; rsi_15 < 45"
uv run research second-annotations compare --tag rsi_hl_bull_div
```

Corresponding API endpoints: `GET /api/seconds/point`, `GET /api/seconds/inspect`, `GET /api/seconds/events`, `GET /api/seconds/pivots` (`product`, `start`, `end`, `frame` in `1,15,60`, `series` in `price,rsi`, `limit`, `pins`; matches confirmations in `(start, end]` and returns `available=false` and empty `pivots` on partitions built before `pivots.npz`), `GET /api/seconds/runs` (`product`; lists ledger-validated development-period `second-replay` runs under `data/research/second-runs` newest-first), `GET /api/seconds/trades` (`run`, optional `start`, `end`, `limit=500`, `meta=0|1`; returns closed trades overlapping `(start, end]` with fixed-point prices converted to display units, bracket levels, trade navigation anchors, and the full-run cumulative equity curve), `GET /api/seconds/find`, `GET/POST/DELETE /api/seconds/annotations` (writes require `X-Research-Client: research-web`), and `GET /api/seconds/annotations/compare`.

## Which rows qualify

- During continuous trading, the previous one-minute candle at the same phase ends 60 scheduled seconds earlier. The previous hour ends 3,600 ordinals earlier. Same-phase Wilder RSI(14) starts with 15 valid closes. Unknown coverage and entirely empty windows have distinct statuses. Scheduled closures preserve a delivery's state.
- Each strategy declares its required inputs. Eligibility requires an active selected delivery, known coverage and finite values for those inputs. A missing twenty-session volume baseline affects only strategies that use it. A neutral trend is a defined value. A pivot can first affect a feature at its confirmation second.
- Each front decision uses the prior completed session's eligible volume and dated cutoffs. A volume change schedules a full outgoing session before the switch. A known cutoff can schedule that session in advance. The first full incoming session is also excluded. Missing evidence can extend abstention. A clearing date with an early close or two segments still counts as one session.
- A named peer input requires a ready value on the same UTC decision second in the peer's selected contract. A peer blackout, closed market or missing pinned dataset makes that input unavailable. The host's other inputs remain visible.
- The outcome exporter measures observed close-to-close moves in ticks over the specified scheduled horizon within the same clearing date. It requires coverage throughout and rejects both roll exclusion sessions. Outcomes are separate files. Event countdowns come from the edition-pinned reference calendar; unscheduled occurrences supply elapsed time only.

## Freeze a strategy

Save a JSON specification with `product`, `pins` from the catalog, exact first and last clearing dates, `condition` (semicolon-separated clauses supporting numeric comparisons `mom_60 > 0`, feature-to-feature comparisons `rsi_15 > rsi_60`, and strictly causal sequence operators `was_true(clause, window_seconds)`, `crossed_above(feat, rhs)`, `crossed_below(feat, rhs)`, and `flipped(feat, target, window_seconds)` evaluated over scheduled decision seconds within each clearing date with complete finite lookback windows; feature-to-feature and temporal operators are rejected by the archived minute panel), `inputs`, and positive integer `horizon_seconds`. Optional settings are `sample_seconds` (default 1; 60 samples minute closes), `side` (+1 or −1), `round_trip_ticks` (default zero), and volatility-scaled bracket exit multiples `stop_vol`, `target_vol`, and `breakeven_vol` (which automatically require `vol_ticks`). Sampling uses the scheduled ordinal. The union of explicit inputs and condition inputs, together with temporal lookback readiness, defines readiness.

```sh
uv run research second-screen GC ES --horizons 60,300,900,3600
uv run research second-what-followed GC --where "rsi_15 < 35; mom_60 > 0" --horizons 60,300,900
uv run research second-study strategy.json data/research/second-studies
uv run research second-fit strategy.json data/research/second-fits --test-start 2021-11-26
uv run research second-fit strategy.json data/research/second-fits --model gbdt --target bracket --lags 0,60,300 --walk-forward-days 20 --stop-vol 1.0 --target-vol 2.0
uv run research second-replay strategy.json data/research/second-runs
```

`second-screen` ranks common features by date-resampled Spearman rank correlation with forward moves: omitting `--features` runs a per-feature catalog discovery sweep (so unscheduled event countdowns like `globex_halt.until` never zero out observed features), whereas passing an explicit `--features` list defaults to `--common-rows` (comparing all named features on the joint eligible row mask and shared product set; pass `--per-feature` to disable). Passing requires complete finite bootstrap draws and consistent sign across the requested product set (or `n - 1` when `n >= 5`). `second-what-followed` summarizes forward outcomes where a condition held with whole-date resampled standard errors (`strategy_core.conditions.summary`) in one shared outcome unit across selected products. Both accept `--pins` (JSON `{product: revision}` mapping, recording all requested and referenced peer pins, full request parameters, and calculation code/`uv.lock` provenance), are confined to the development period, and append every outcome read to `data/research/looks.jsonl`.

The study writes eligible inputs and separate labels by clearing date. Its counts include rows lost to each required input, which may overlap. The fitter reads those same examples from the pinned dataset. The condition selects rows, and the ordered `inputs` list defines the model columns. With the default `--model ridge --target ticks --lags 0`, the fitter learns feature scales and ridge coefficients before `--test-start` and evaluates mean absolute and root mean squared errors against the training-mean baseline on and after that date. Passing `--model gbdt`, `--target bracket` (using `--stop-vol`/`--target-vol` or strategy spec defaults `1.0`/`2.0` to forecast close-based two-sided volatility-scaled bracket excursions without fills — decision close to horizon close, distances rounded to whole ticks floored at 1 — with Brier, log-loss, calibration bins and expected net ticks estimated causally from training conditional outcomes minus `round_trip_ticks`), `--lags` (causal same-day lagged feature stacks with one estimator-independent readiness mask over declared lagged inputs), or `--walk-forward-days` (expanding-window folds over whole clearing dates) records per-fold and pooled out-of-sample metrics. Labels settle within their clearing date, so whole-date splits exclude overlapping horizons. The fit report seals the strategy, dataset pins, model code and parameters. Fit runs stay in the development period and measure forecasts without fills. Compare strategies on identical decisions under the [evaluation rules](roadmap.md#how-results-are-judged).

Replay models one contract entered at the next second's observed open, with one-second order validity. A market closure expires the entry order. It charges the supplied round-trip tick cost and targets a time exit at a subsequent observed open. When `stop_vol` and/or `target_vol` (and optional `breakeven_vol`) are set in the strategy spec, replay computes per-trade volatility-scaled stop and target distances from the entry decision's `vol_ticks * sqrt(horizon / 60)` rounded to whole ticks (floored at 1 tick) so all levels lie on the delivery's tick grid, checks each bar's opening print against both barriers (timestamping open exits at bar start) before applying conservative stop-first resolution on simultaneous intrabar touches (`ambiguous`, timestamped at bar end), arms break-even stops causally for subsequent bars, tracks coverage interruptions (`crossed_unknown`, closing on the first observed open as `after_unknown` or carrying `crossed_unknown=true` through `time`, `session_end`, and `roll_recovery` exits — including all roll recoveries since `first_other_opens` does not prove prior held-delivery coverage — while keeping interrupted trades separate from verified P&L), and records `exit_reason` (`stop`, `target`, `time`, `session_end`, `roll_recovery`, `after_unknown`), `stop_price`, `target_price`, `ambiguous`, `crossed_unknown`, `gross_ticks`, and `net_ticks` in `trades.jsonl` with verified and interrupted summaries in `run.json`. Entries must have room for their horizon before the session ends. A position awaiting an exit retains its original delivery, including during a roll or abstention. The report lists any outstanding position separately from realized trades.

## Physical layout and transition

The decision table uses compressed, column-selectable NPZ partitions by product and clearing date with raw OHLCV, instrument identity, native one-minute and hourly windows, and normalized feature arrays, alongside a checksummed `pivots.npz` sidecar holding confirmed price and RSI pivot events emitted on that clearing date. Day metadata supplies the session clock and ordinal origin. Calendar clocks and peer features are resolved on read. Checksummed checkpoints hold per-delivery history. The product manifest seals source and feature identities. The current pointer is replaced atomically after verification. A fresh build requires the raw archives, dated mappings, source partitions and reference calendar. This store has no PostgreSQL schema prerequisite.

| Former inventory family | One-second disposition |
|---|---|
| Minute and hourly engine signals | Wilder RSI, normalized changes, confirmed price and RSI classifications, signed divergences (`bull_div_low`, `hidden_bull_div_low`, `bear_div_high`, `hidden_bear_div_high`), pivot recency (`seconds_since_*`), confirmed RSI pivot levels and deltas, price pivot deltas in ATRs, trend, agreement, consolidation, pivot scales, current breach, persistent invalidation and volume on rolling 1-, 15- and 60-minute frames. |
| 10-minute middle frame and rules requiring it | Retired from the new decision contract. Re-specify a strategy's intended rule and required inputs before testing it. |
| Research-panel RSI, momentum and participation | Delivery-native 1-, 15- and 60-minute RSI, 5-, 15- and 60-minute momentum and candle-direction flow. Activity is the share of traded seconds. Volume comparisons include the previous session and a 20-session baseline. |
| Daily levels and momentum | Price distances from the previous high, previous low and current open, and moves over 1, 5 and 20 clearing dates, scaled by prior daily volatility. |
| Calendar and peers | Applicable named event series and session clocks, plus individually named peer momentum inputs with separate product pins. |
| Longer minute-panel ranges, 240-minute pivot models, minute-panel ladders, historical screens, fits and ledgers | Historical study definitions. Their older results are accessible through the archive interface. The new registry lists only implemented second-resolution inputs. |

The archived SQL training view and `research study` minute-panel commands remain available for reproducing historical work. Canonical examples, fits and replay start from the file store, so constructing a fresh research baseline requires no migration or deletion. Disk forecasts should use measured compressed bytes, build throughput and eligible-row counts for each product-period.

### GC 2021 benchmark

The first annual build wrote 3,303,333,782 bytes including all delivery checkpoints and the selection manifest in 328 seconds. Among 252 clearing dates, 240 were active, five were outgoing roll exclusions, five were incoming exclusions, and two abstained. Of 21,264,300 scheduled seconds, the two roll exclusions accounted for 828,000. Feature readiness can exclude additional seconds for a particular strategy.

On November 23, 24 and 26, both stored candle widths matched an independent second-by-second read of native bars across all 305,100 rows. All 78 delivery inputs matched after checkpoint restoration with single-second and differently sized chunks. The chart read the same RSI and momentum values as the study sample. The outgoing and incoming sessions yielded no training examples or entries in the fixture replay.

### Planning history for daily inputs

Choose a product and clearing date in the inventory to see the prior sessions available when its selected delivery opened, the earliest date its session count could be met with uninterrupted qualifying history, and the date to start a fresh backfill for that input. The chart cursor shows the same counts. These figures use the incoming delivery’s own checkpoint from the previous clearing date. The pinned calendar counts split and shortened clearing dates once. The actual value also needs its declared denominator, market data and any other dependencies. Pivot readiness depends on a confirmation and has no scheduled date.

`GET /api/seconds/warmup?product=ES&day=2021-11-02` returns prior-session dependency counts and conditional dates. Supply the same `pins` as the chart to reproduce the read.
