# Decision-time price and RSI structure

This guide documents the historical three-frame GC benchmark and its SQL view. The [one-second decision guide](one-second-decisions.md) covers the current training and replay commands.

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

All 33 columns are missing on an ineligible decision. Files use NaN and PostgreSQL uses NULL. The view also carries observed-print and coverage flags, the scheduled ordinal, UTC nanosecond end time, dated instrument ID and the selected delivery. Coverage and eligibility reflect retrospective vendor conditions. In SQL, name the model feature columns explicitly and use flags and metadata for screening, joins and provenance. The nine agreement columns are deterministic combinations of six trend columns. Training experiments should record the exact column subset and common eligibility mask. Keep labels in a separate dataset. When attaching event clocks, match the product and decision timestamp, retain the calendar edition and require that the notice was available at the decision. Compare event and event-free variants on the same eligible rows.

On the 116,343 GC 2021 minute closes that had an observed print and eligible source windows, RSI change was available on 115,346 fast, 116,324 middle and 116,099 slow closes. Signed pivot distance was available on 66,535 fast, 73,184 middle and 77,701 slow closes. Distance requires a directional price trend and a supporting pivot. A distance of zero means the close touched the pivot. Preserve NULL for an unavailable distance. Filtering out every NULL distance changes the population even in experiments that only need RSI change.

A future fourth timeframe needs a new dataset edition with an explicit window and step, ordinal/phase and warm-up tests, separate feature names and a new numbered migration. Compare its incremental effect on matching decisions while retaining the original three-frame control. Before extending across years, carry the RSI history and invalidation state with the delivery checkpoint or require fresh pivot confirmations after a declared reset.

## Build, load and query

From the checkout containing the raw bar archive and published annual features, run:

```sh
uv run research structure-gc-2021 data/research/gc-structure
uv run research load-structure "$structure_manifest"
uv run research simulate-gc-2021 data/research/gc-structure-simulations --structure "$structure_manifest"
uv run research simulate-gc-2021 data/research/gc-structure-simulations --structure "$structure_manifest" --slippage-ticks 2 --fee-cents 500
```

Set `structure_manifest` to the manifest path printed by the first command. Its filename stem is the dataset ID. The seal fingerprints the builder, feature definitions, source partitions' manifest, decision and feature datasets, dates, selection and daily file digests. Readers use the declared format, pinned inputs and ordered columns to check compatibility and retain the original code hashes as build provenance. Changes to the meaning or representation of a column require a new format version.

The loader uses the project's `TRADING1S_DATABASE_URL`, requires database `trading1s`, and applies the additive structure migration when earlier migrations are current. Each day is a transaction. On every load, the loader checks the registered metadata and verifies SQL values against the sealed day file using binary COPY read-back in decision order. The training view exposes a dataset after all dates are verified. This check covers the values at the last successful load. Rerun the loader before training if a privileged writer may have edited the stored rows. A confirmed database mismatch hides the dataset until the stored values are repaired and a retry verifies all dates. Pin the dataset ID when querying.

The sealed annual files and manifest totaled 396,139,714 bytes. In fresh PostgreSQL 18 rehearsals, loading and reading back all values took 139–235 seconds with other local work running. A second full verification took 70 seconds. The second table and its index occupied about 3.84 GB, or 181 bytes per scheduled decision. These sizes exclude source bars, the original indicator archive, WAL and backups.

```sql
SELECT end_ns, symbol, middle_price_trend, middle_agree_rsi_fast,
       middle_agree_rsi_middle, middle_agree_rsi_slow,
       middle_opposing_breach, middle_trend_invalidated,
       middle_support_distance_atr, middle_rsi_change_points
FROM research.structure_training
WHERE dataset = 'bf0a94bf56369af70619ab675e4d7c39d360c0a98664445fee5db548ec43b896'
  AND trade_date = DATE '2021-11-24' AND eligible
ORDER BY end_ns;
```

To read the same fields directly from the verified daily file, use the archive reader.

```python
from pathlib import Path
from backtest_runner.structure_archive import open_dataset, read_day

root = Path("data/research/gc-structure")
dataset = "bf0a94bf56369af70619ab675e4d7c39d360c0a98664445fee5db548ec43b896"
manifest = root / dataset / (dataset + ".json")
publication = open_dataset(manifest)
day = read_day(manifest.parent, publication["days"]["2021-11-24"])
print(day["end_ns"], day["middle_price_trend"], day["middle_trend_invalidated"])
```

## Fixed policy comparison

Use the [original GC simulator's](gc-bar-simulator.md) minute-end price rule, execution logic, single-contract risk, latency, bracket and base/doubled costs. Compare nine variants on identical observed eligible minute closes with known fast and slow normalized price changes, middle price trend and all three RSI agreement codes. A directional middle trend also requires available breach and latch states. The price control is rerun on this exact sample.

Compare price alone, current breach veto, persistent invalidation veto, fast RSI alone, middle RSI alone, slow RSI alone, unanimous RSI, unanimous RSI with current breach veto, and unanimous RSI with persistent veto. Price direction uses middle structure plus matching fast and slow same-phase close changes. RSI confirmation means each selected RSI trend agrees with that middle price direction. Each portfolio can enter only when flat. Compare base net P&L against the same-sample price control and zero. Report turnover, gross and net per trade, realized drawdown and stress net. A reduction in total loss can arise solely from a reduction in trades. This development-year experiment does not select a production rule. Additional timeframes and fitted forecast evaluation require their own prespecified comparisons.

## GC 2021 results

All nine policies saw 108,452 common minute closes on 252 trade dates. The observed-close and common-feature requirements change the sample from the original four-policy benchmark. The amounts below are realized US dollars. Base execution assumes one adverse tick and $2.50 per side. Stress execution doubles both.

| Entry filter | Base trades | Base gross | Base net | Gross/trade | Net/trade | Closed-trade drawdown | Stress net |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Price control | 13,168 | −24,100 | −353,300 | −1.83 | −26.83 | 353,435 | −690,870 |
| Veto current breach | 12,962 | −25,480 | −349,530 | −1.97 | −26.97 | 349,665 | −681,270 |
| Veto persistent invalidation | 12,409 | −28,640 | −338,865 | −2.31 | −27.31 | 338,885 | −657,210 |
| Fast RSI | 4,363 | −2,830 | −111,905 | −0.65 | −25.65 | 112,090 | −224,660 |
| Middle RSI | 6,217 | −11,020 | −166,445 | −1.77 | −26.77 | 166,840 | −326,460 |
| Slow RSI | 3,913 | −9,190 | −107,015 | −2.35 | −27.35 | 107,200 | −207,390 |
| All three RSI | 578 | −1,300 | −15,750 | −2.25 | −27.25 | 16,100 | −30,080 |
| All three RSI and veto current breach | 572 | −1,160 | −15,460 | −2.03 | −27.03 | 15,810 | −29,680 |
| All three RSI and veto persistent invalidation | 560 | −1,240 | −15,240 | −2.21 | −27.21 | 15,590 | −29,220 |

All three RSI confirmations removed 95.6% of control trades. The lowest total base loss came from unanimity plus the persistent veto. Fast RSI alone had the smallest average gross and net loss per trade. Every policy lost before costs. The gross difference between unanimity and control was −$0.42 per trade. A paired whole-week bootstrap of this development year gave a 95% percentile interval from −$6.62 to +$6.27 for that difference. It resampled 52 ISO exit weeks with replacement, 20,000 times with NumPy seed 2021, and divided each policy’s resampled gross by its own resampled trade count. This experiment supplies no profitable rule and no out-of-sample evidence for adopting unanimity.

The annual development dataset contains 21,264,300 decisions. An independent file audit matched the original 24 codes on every row and reconstructed all six distance and RSI-change columns. A separate interval replay of the standalone pivot archive and native delivery closes reproduced all three persistent flags on every decision. There were 225,691 observed, eligible seconds with a directional middle trend where the close had recovered but the trend remained invalidated. These are seconds, not independent trades.

| Artifact | Content ID |
| --- | --- |
| Structure dataset | `bf0a94bf56369af70619ab675e4d7c39d360c0a98664445fee5db548ec43b896` |
| Base-cost simulation | `676922105a8bfd740dd35421436b8fb0e1b45cbc93e296bb285b553f1ddbccf0` |
| Doubled-cost simulation | `2e25051a82df6044fa0da7cc41e6f57b6d84d2d222662f07bfa1652c425fec82` |

The price control produced 22,236 qualifying minute signals and unanimity produced 891. Position state and execution reduced those to the trade counts above. Across all variants, a separate replay processing every scheduled second reproduced both annual summaries, all daily results and all 110,096 base and stress trades byte for byte. An independent ledger audit reconstructed the common eligible minutes and all signed filter decisions, then checked each executed trade’s direction, selected delivery and entry latency. All portfolios ended flat, with zero ambiguous exits or trades interrupted by unknown coverage.

### Requiring price structure on all three frames

A follow-up comparison asks whether all three **price** trends must also match the proposed trade. Run the simulator with both `--structure "$structure_manifest"` and `--frame-prices`. Repeat at doubled costs. The four fixed variants are the price control, all RSI, all price, and all price plus all RSI. Each receives the original comparison’s eligible minutes restricted to known fast and slow price trends. Compare net P&L against the control and zero and report gross and net per trade. This follow-up was specified after the nine-policy comparison. It uses the same development year.


The extra price-structure requirements left the common sample at 108,452 eligible minutes. The RSI-only and price controls reproduced their original trades. Price plus RSI unanimity retained 231 trades and increased the base net loss per trade to $31.58.

| Confirmation | Base trades | Base gross | Base net | Net/trade | Closed-trade drawdown | Stress net |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Price control | 13,168 | −24,100 | −353,300 | −26.83 | 353,435 | −690,870 |
| All three RSI | 578 | −1,300 | −15,750 | −27.25 | 16,100 | −30,080 |
| All three price trends | 1,976 | −950 | −50,350 | −25.48 | 50,675 | −102,390 |
| All three price and RSI trends | 231 | −1,520 | −7,295 | −31.58 | 7,645 | −13,230 |

Every-second replay also reproduced both follow-up ledgers. Across the four annual runs an independent audit checked 142,169 trade records, including the repeated controls. The follow-up base run is `254fdf452ed1319821fcc10983608ef529c05a32ebd07cbaeccf26439c667d58` and the stress run is `9260d2a287ff7e1b7f97631edd93ff6ff443c35db503b522039dec2a96e3c198`.

All four simulations above used the structure dataset in the artifact table. The reader also accepts the earlier v1 edition `61d5600357e63b1f79473366dd232cdc4f1e12f668270ab8899a7cdf3f80b88a`, whose 252 daily files match that dataset byte for byte. Each manifest records its own builder identity.

### Forward direction at 15 minutes

A separate diagnostic measured all qualifying signals, including those a portfolio would skip while holding a position. The comparison fixed the 900 scheduled-open-second horizon, three policies and evaluation rule before reading endpoint returns. It used the common 108,452 decision minutes above. A signal contributed only when the corresponding [decision horizon mask](decision-view.md) was zero, which requires observed endpoint closes on the same delivery and trade date with known intervening coverage. The target was direction times the difference in closes, divided by the verified GC tick size. This is a price-movement measure with no fill or fee assumptions.

The diagnostic used decision manifest SHA-256 `7edd1778fdb6acb61d70bff6f56f7db1cb8cc6aee37a4b6dd495f0a0dc9c4cdf`, per-delivery feature dataset `d364d848e7bb9b7176b08d40a5b1f0952f348c7feac5defaf3af650dd74800b3` and structure dataset `bf0a94bf56369af70619ab675e4d7c39d360c0a98664445fee5db548ec43b896`.

| Signal | Usable signals | Long / short | Favorable / flat / adverse | Mean signed move, ticks | 95% interval for difference from price control, ticks |
| --- | ---: | ---: | ---: | ---: | ---: |
| Price control | 10,653 | 5,298 / 5,355 | 5,315 / 237 / 5,101 | +1.43 | Reference |
| All three RSI | 418 | 214 / 204 | 207 / 4 / 207 | +3.72 | −4.02 to +8.90 |
| All three price and RSI trends | 163 | 96 / 67 | 71 / 0 / 92 | −1.58 | −12.51 to +5.95 |

The comparison resampled the same 252 whole trade dates with replacement for all policies, 20,000 times with NumPy seed 2021. Each sampled mean divides total signed ticks by the number of usable signals. The prespecified improvement criterion required the lower 95% percentile bounds for both mean movement and improvement over the price control to exceed zero. Neither confirmation rule met it. The intervals for mean movement were +0.17 to +2.69 ticks for price, −2.96 to +10.60 for all RSI and −11.48 to +7.70 for all price and RSI. Requiring a print exactly at the horizon selects a more actively traded sample. Keep these retrospective labels separate from decision-time features.

The [continuous-feature comparison](continuous-comparison.md) tests the two middle-frame derivatives across earlier and later development years on a shared decision sample, with independent policy switches and continuous-score ablations.
