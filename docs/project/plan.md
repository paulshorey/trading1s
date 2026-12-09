# OHLCV-1s conversion plan

The [one-second decision dataset](one-second-decisions.md) is the shared interface for inspection, research and replay. Validate each new product-period before publishing it. See [status](status.md) for the pilot and earlier experiment results.

## 1. Archive to per-contract sessions

The range catalog, native UTC-day reader and reference-backed session partition builder are implemented. Stream each immutable vendor job in bounded batches. Preserve dated instrument mappings, job and partition digests, effective tick sizes, and observed and degraded coverage. Validate session boundaries, signed prices, OHLC bounds, tick grids, volume and duplicate seconds against native bars.

Keep one slot per scheduled trading second. An absent print with verified coverage is a no-trade slot. A degraded or unmapped slot is unknown. Scheduled closures pause the ordinal. Derive front decisions from prior-session evidence and dated delivery cutoffs. See [source ingestion](ingestion.md) and [contract continuity](contract-continuity.md).

## 2. Bars to windows and indicators

One rolling minute, 15-minute window and hour each end at every completed trading second. Read the last 60, 900 or 3,600 scheduled seconds of the same delivery. For width W and end ordinal o, the previous same-phase window ends at o−W. Each delivery's warm-up state persists across scheduled closures and is restored from a verified checkpoint.

Register feature units, formulas and readiness. Use explicit tick-size floors and verify scale invariance, restart parity, irregular chunks, single-second replay, early closes and coverage gaps. OHLCV supports candle-direction volume proxies. Aggressor volume, trade sequence, order book fields and executable fills require other evidence.

## 3. Causal structure and clocks

Publish close-confirmed price and RSI structure per second. Keep pivot extremes and confirmation times distinct. Preserve the difference between a current breach and persistent invalidation. Treat confirmation as a readiness dependency where a feature requires it.

Resolve calendar clocks using the dataset's [reference edition](reference-calendar.md). A named peer input reads the peer's own selected delivery at the same UTC second, subject to its roll and input eligibility. Freeze the required inputs and dataset pins with the strategy. The product selection and its roll schedule are independent of indicator readiness.

### Before expanding to the full archive

- Reconcile each additional product-period against native bars. Use the [historical activity audit](contract-continuity.md#auditing-historical-session-boundaries-from-bars) and the [reference calendar](reference-calendar.md) where coverage, listings or dates need evidence.
- Join consecutive clearing dates from the reference edition. Each shard must start at the preceding shard's first ordinal plus its scheduled seconds. Keep degraded or unknown seconds in the count.
- Retain regressions for cross-year restart, rolls, early closes, degraded intervals, CL negative prices, ZN fractional ticks and DST, and RTY's listing boundary.
- Use the [GC benchmark and pilot coverage](one-second-decisions.md#gc-2021-benchmark) to size batches. Publish verified product-periods individually. Keep the [research splits](roadmap.md#how-results-are-judged) frozen.

## 4. Research loop

1. Freeze the dataset pins, condition, required inputs, sample cadence, target horizon and cost assumptions. Export decision inputs and separate, same-delivery outcomes with `uv run research second-study`. A coarse study sample uses the same second-level values at fewer decision times.
2. Use `uv run research second-fit` for the development-period ridge baseline. It fits before a clearing-date cutoff and evaluates on later dates against the training-mean baseline. Judge candidates on identical eligible rows and report how many decisions each required input costs.
3. Declare screens and comparisons before reading outcomes. Broader volatility and bracket models, calibrated probabilities and walk-forward comparisons remain research work. The [archived minute-panel studies](research-loop.md#results-on-the-development-period) record previous experiments and their limits.
4. Freeze a candidate only after its declared development and robustness checks pass. Audit its research and replay inputs, and read the confirmation period once for the frozen candidate under the [evaluation rules](roadmap.md#how-results-are-judged). The canonical tools currently cover development.

## 5. Execution and policy experiments

`uv run research second-replay` simulates one position chronologically on the pinned decisions. It assumes a fill at the immediately following second's open if that second is eligible, has a print, falls in the same segment and leaves enough scheduled seconds in the clearing date for the holding horizon. Otherwise the order expires. Replay charges the declared cost and retains the actual delivery for an outstanding exit. The final outgoing and first incoming clearing dates exclude new entries and training decisions. The replay report records the assumptions and lists any outstanding position separately from the closed simulated trades.

Future comparisons should use the same eligible decisions and equal risk. Predeclare the time horizon, bracket and break-even behavior. Specify latency, gaps, ambiguous OHLC excursion ordering, unfilled orders and costs before evaluating policy variants. Keep certification and any paper/live rollout separate.

## 6. Storage and UI

Store decision rows in checksummed file partitions by product and clearing date, with delivery checkpoints and versioned product manifests. Verify resumed outputs and atomic publication. Keep raw DBN immutable and generated artifacts out of version control.

The [explorer and inventory](../../apps/research-web/README.md) read the pinned decision data. The chart shows input availability, clearing-date exclusions and the contract boundary. Inspect exact decision seconds when validating a display change. Use explicit archive routes when reproducing older studies.
