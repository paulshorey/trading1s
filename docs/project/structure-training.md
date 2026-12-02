# Decision-time price and RSI structure

Steps 3, 5 and 6 publish causal structure, compare fixed entry filters and expose each feature as a separate SQL column. The first supported edition is the verified GC 2021 development year. The selected delivery, decision clock and eligible windows come from the [annual decision view](decision-view.md). The builder warms each selected outright on its own earlier partitions, including sessions before it becomes front. A missing delivery partition ends its state. A scheduled closure preserves it.

## Training columns

The prefixes `fast`, `middle` and `slow` denote 1m@1s, 10m@10s and 1h@1m. The underlying 60-step window, same-phase Wilder RSI and close-confirmed pivot definitions are in [delivery features](delivery-features.md). Each prefix has eleven properties. The code declares their order and units in [decision_structure.py](../../lib/strategy-core/src/strategy_core/decision_structure.py).

| Suffix | Value at the completed decision second |
| --- | --- |
| `price_trend`, `rsi_trend` | +1 when the last confirmed high and low are both higher than the previous high and low, −1 when both are lower and 0 for equal or mixed structure. Both comparisons must be known. |
| `agree_rsi_fast`, `agree_rsi_middle`, `agree_rsi_slow` | Compare the prefix's price trend to the named RSI trend. +1 means both up or both down, −1 means opposite directions and 0 means at least one neutral trend. |
| `close_above_high`, `close_below_low` | Compare the current observed one-second close strictly with the most recently confirmed level on the prefix's timeframe. A confirmation on this same completed second is available. Equality gives 0. |
| `opposing_breach` | In an uptrend, the current observed close is below the low. In a downtrend, it is above the high. A recovery clears the flag. Neutral trends and quiet seconds have no current breach value. |
| `trend_invalidated` | The first opposing breach latches the directional trend invalid. A recovered close alone leaves it invalid. A high and a low both confirmed strictly after the first breach rearm it. That second's close can immediately breach again. A newly confirmed opposite trend starts its own state. Mixed or equal structure hides the latch and preserves its last directional state. Unknown coverage clears it and requires fresh confirmations on both sides. Known quiet seconds can retain a latch. |
| `support_distance_atr` | In an uptrend, observed close minus the confirmed low. In a downtrend, confirmed high minus observed close. Divide by the latest completed frame ATR floored at one verified tick. A negative value means the close breached the supporting level. |
| `rsi_change_points` | Current Wilder RSI minus the RSI emitted 60 scheduled frame steps earlier on this same delivery. Units are signed RSI points. Both observations must exist. Between frame emissions the last completed change is held. |

All 33 columns are missing on an ineligible decision. Files use NaN and PostgreSQL uses NULL. The view also carries observed-print and coverage flags, the scheduled ordinal, UTC nanosecond end time, dated instrument ID and the selected delivery. The nine agreement columns are deterministic combinations of six trend columns. Training experiments should record the exact column subset and common eligibility mask. Keep labels in a separate dataset.

## Build, load and query

From the checkout containing the raw bar archive and published annual features, run:

```sh
uv run research structure-gc-2021 data/research/gc-structure
uv run research load-structure "$structure_manifest"
uv run research simulate-gc-2021 data/research/gc-structure-simulations --structure "$structure_manifest"
uv run research simulate-gc-2021 data/research/gc-structure-simulations --structure "$structure_manifest" --slippage-ticks 2 --fee-cents 500
```

Set `structure_manifest` to the manifest path printed by the first command. Its filename stem is the dataset ID. The seal fingerprints the builder, feature definitions, source partitions' manifest, decision and feature datasets, dates, selection and daily file digests. The loader uses the project's `TRADING1S_DATABASE_URL`, requires database `trading1s`, and applies the additive structure migration when earlier migrations are current. Each day is a transaction. The loader verifies the bytes of every SQL value in decision order by binary COPY read-back, including on retry. The training view exposes a dataset after all dates are registered. Pin the dataset ID when querying.

```sql
SELECT end_ns, symbol, middle_price_trend, middle_agree_rsi_fast,
       middle_agree_rsi_middle, middle_agree_rsi_slow,
       middle_opposing_breach, middle_trend_invalidated,
       middle_support_distance_atr, middle_rsi_change_points
FROM research.structure_training
WHERE dataset = $1 AND trade_date = DATE '2021-11-24' AND eligible
ORDER BY end_ns;
```

## Fixed policy comparison

Use the [original GC simulator's](gc-bar-simulator.md) minute-end price rule, execution logic, single-contract risk, latency, bracket and base/doubled costs. Compare nine variants on identical observed eligible minute closes with known fast and slow normalized price changes, middle price trend and all three RSI agreement codes. A directional middle trend also requires available breach and latch states. The price control is rerun on this exact sample.

Compare price alone, current breach veto, persistent invalidation veto, fast RSI alone, middle RSI alone, slow RSI alone, unanimous RSI, unanimous RSI with current breach veto, and unanimous RSI with persistent veto. Price direction uses middle structure plus matching fast and slow same-phase close changes. RSI confirmation means each selected RSI trend agrees with that middle price direction. Each portfolio can enter only when flat. Compare base net P&L against the same-sample price control and zero. Report turnover, gross and net per trade, realized drawdown and stress net. A reduction in total loss can arise solely from a reduction in trades. This development-year experiment does not select a production rule. Additional timeframes and fitted forecast evaluation require their own prespecified comparisons.
