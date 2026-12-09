# Research loop: explore on the panel, certify survivors

> Archived minute-panel build and study recipes. See the [one-second decision guide](one-second-decisions.md) for the current workflow.

This guide records the minute-level research panel and the studies that read it. Exploration ranks ideas in minutes. It uses no fills and is not evidence of an executable edge. A candidate that passes its declared screen is then rebuilt through the verified engine (Steps 1 to 3 of the plan) and read once on the confirmation period.

## The research panel

`uv run research panel ES NQ CL GC ZN 6E` builds one panel per product for the development period and stores it under `data/research/panel/PRODUCT-PERIOD-ID/`. A GC build took 78 seconds, 4.4 GB of memory and 2.8 GB of disk. Each column is one `.npy` file, so a study loads only what it reads. `manifest.json` records the calendar edition, the source file hashes, the code digest, the rolls and every column with its unit. A build stages its files under a hidden name and publishes them with one rename. A published folder is never rewritten: a build of an identity that exists returns the published manifest, and a folder of that name without a complete panel is an error. Related products' columns are written as a new `peers-*` generation and switched to by replacing the manifest in one rename; a peer whose recorded panel is unchanged is not rewritten. Earlier generations stay for readers that opened an older manifest, until the panel's folder is removed.

How a panel is made:

1. **One pass over the parent archive.** For each clearing date the front contract is chosen before that date's bars are read, from the previous date's volume. A contract may lead until its cutoff from `reference_source.lead_cutoff`, and the front never moves back to an earlier delivery.
2. **Minute bars from seconds.** The front's one-second bars become UTC minutes with open, high, low, close and volume, plus the number of seconds that traded, the volume of seconds that closed up and down, and the squared one-second changes. The up and down split is a proxy for signed flow. It is not the aggressor side.
3. **The scheduled grid.** Bars are laid on every scheduled minute from the [reference calendar](reference-calendar.md). A scheduled minute without a trade carries the last close with zero volume. A minute is unknown when no front is chosen, the vendor marks its UTC day degraded, or its whole segment has no print for the product. The last two are data-quality masks applied in hindsight to a whole day or segment. They read whether data exists and never a price.
4. **One continuous series.** Each roll's price gap, measured at the previous date's closes, is removed so that multi-day changes are comparable. No label crosses a contract change or an unknown minute. Range inputs need every minute of their window. An RSI chain needs each of its own sampled closes, so `rsi_15` and `rsi_60` continue across an unknown minute that falls between their samples. A momentum input is the change between two known closes and may span unknown minutes between them. No price input spans a roll whose gap could not be measured, and the six panels have no such roll.

Sessions, clearing dates, expiries, ticks and event times all come from the reference calendar. A panel is built inside one research period: `--period confirmation` needs `--purpose` and appends a line to `data/research/confirmation-reads.jsonl`, and holdout dates are refused. The panel explorer's [find-where](../../apps/research-web/README.md#panel-explorer) card appends every look at a condition's outcomes to `data/research/looks.jsonl`, so the number of hand-tried conditions can be counted against any lead they produce.

### Checked against the verified engine

The GC 2021 panel was compared with the certified GC benchmark. The five rolls fall on the same dates. The front contract agrees on all 249 dates where both choose one. The front's volume per clearing date equals the certified table on 250 of 251 dates, and the other date is the one with degraded vendor coverage, whose minutes the panel leaves unknown.

### Inputs

Each panel holds 95 to 97 inputs, depending on which events apply to the product. All are divided by a volatility scale, a range or a count, or are elapsed time.

| Family | Inputs | Unit |
| --- | --- | --- |
| Volatility | `vol_ticks` (one-minute scale, about one session's half-life), `vol_ratio` (last hour against it) | ticks, log ratio |
| Momentum | `mom_5`, `mom_15`, `mom_60`, `mom_240`, `mom_1380` over scheduled minutes. `mom_d1`, `mom_d5`, `mom_d20` since earlier clearing dates' closes | volatility units |
| Levels | `prev_high`, `prev_low` (distance from the previous date's extremes), `from_open` (since the date's first known open) | daily volatility units |
| Oscillator | `rsi_1`, `rsi_15`, `rsi_60` (same-phase Wilder RSI) and each one's change over its last step | index, RSI points |
| Range structure | `range_pos_*` and `range_width_*` over 60, 240 and 1380 minutes. `high_step_*`, `low_step_*`: the window's high and low against the window before | ratio, volatility units |
| Pivot structure | For the 15-, 60- and 240-minute frames: `pivot_trend_*`, `rsi_pivot_trend_*`, `pivot_agree_*`, `pivot_leg_*`, `pivot_high_*`, `pivot_low_*`, `pivot_breach_*`. See [pivot structure](#pivot-structure) | sign, that frame's ATR, flag |
| One-second detail | `flow_5`, `flow_15`, `flow_60` (up-second against down-second volume), `activity_5` (share of seconds that traded), `second_vol_5` | ratio, log ratio |
| Volume | `rel_volume_15` against the same clock minutes over the previous 20 dates | log ratio |
| Clock | `clock_sin`, `clock_cos` (Chicago time of day), `weekday`, and the four own-session distances | ratio, seconds |
| Events | Seconds since and until each of ten named events that apply, and the nearest of six categories (macro release, central bank, settlement, energy report, contract expiry, first notice) | seconds |
| Related products | `peer_*_mom_5`, `_15`, `_60`: two related products' recent moves at the same UTC minute | volatility units |

`vol_ticks` is the volatility scale divided by the tick. It is the one input that depends on the tick size, and the cost studies need it.

Every input is causal: its value at a minute reads bars completed by that minute's end. Tests change later bars and check that earlier values do not move, multiply sizes by a constant and check that nothing changes, and move the price level across an unmeasured roll and check the same.

### Pivot structure

The project's central idea, price and RSI pivot structure across timeframes, is published by the verified engine for GC 2021 only. The panel carries an exploration-grade copy for its six products and 12.5 years, on three frames of 15, 60 and 240 minutes. Each frame's candle covers that many minutes and steps by one minute, as the engine's one-hour frame does.

- **Threshold.** The frame's same-phase Wilder ATR (period 14) of its candles, floored at one tick. A pivot high is confirmed by the first printed close at least one threshold below it, with the threshold frozen from the minute before the high was set. Prices, candle extremes and the tick are put on the engine's fixed-point grid before any difference is taken, and detection reuses the engine's swing detector, so a reversal or retest of exactly one tick or level is decided the same way in any price unit. Lows mirror highs.
- **RSI pivots.** The same detection on the mean of the frame's RSI over its window, which holds each phase once, with each RSI rounded to a millionth of a point first and a threshold floored at a quarter point, as in the engine.
- **Breaks.** A window counts only when all its minutes are known and it lies in one era. A gap makes every window that holds it invalid, so the frame's ATR and RSI restart together and the pivot segment ends: nothing after it is compared with anything before it. Measured rolls continue the adjusted front series, where the engine keeps each delivery's own history.
- **Quiet minutes.** A window in which nothing printed is a flat candle at the carried close. The engine resets such a window instead. In the panel, resetting one phase would leave its threshold missing every few minutes for hours, and each missing threshold ends the segment.

| Input | Meaning |
| --- | --- |
| `pivot_trend_*` | +1 after a higher high and a higher low, −1 after a lower high and a lower low, 0 for other known pairs, missing until both comparisons exist |
| `rsi_pivot_trend_*` | The same for the RSI pivots |
| `pivot_agree_*` | Price trend times RSI trend |
| `pivot_leg_*` | +1 when the latest confirmation was a low (rising since), −1 when it was a high |
| `pivot_high_*`, `pivot_low_*` | Printed close minus the latest confirmed high or low, in the frame's ATR |
| `pivot_breach_*` | 1 when a printed close is beyond the level that supports the trend: below the low in an uptrend, above the high in a downtrend |

A pivot is known from the end of the minute whose close confirmed it, never from the extreme. The fields that compare a close with a level are published on printed minutes only. Each panel also stores every confirmed price pivot of each frame under `pivots/`, with its extreme time, confirmation time and the extreme close in its own contract, for the chart.

#### What the pivot screen found

Both screens were rerun on the rebuilt panels, ES, NQ, CL, GC, ZN and 6E together (`uv run research study screen ES NQ CL GC ZN 6E --entry next_open`, then `--entry close`). The 66 earlier inputs reproduced their stored correlations exactly and kept every pass. Of the 168 new pairs per screen (21 inputs, four horizons, direction and volatility), 47 passed with next-open entry and 49 with close entry. Exploration results, without fills:

- **Distance from a level points against the move.** `pivot_high_*`, `pivot_low_*` and `pivot_leg_*` pass for direction at 15 and 60 minutes on every frame, and at 5 minutes on the 15- and 60-minute frames, with rank correlations of −0.013 to −0.023 at 60 minutes. A close far above its last low tends to fall back, as for `mom_*`, `range_pos_*` and `rsi_*`.
- **The structure states carry no direction.** `pivot_trend_60`, `pivot_trend_240`, every `rsi_pivot_trend_*`, every `pivot_agree_*` and every `pivot_breach_*` stay within ±0.01 at 60 minutes and fail. Only `pivot_trend_15` passes (−0.016 at 60 minutes), and it too points against the move. Agreement of price and RSI structure, the project's central idea, adds nothing in this form.
- **Volatility.** `pivot_low_15` (−0.130) and `pivot_low_60` (−0.104) pass for the next hour's volatility: a close near its last low comes before a busier hour. `pivot_breach_15` passes at +0.059.

The engine's version differs: its fast and middle frames step by seconds, and its structure is judged per delivery. This screen does not test that version.

### Labels

Labels are stored in a separate folder and share no name with an input. For each horizon of 5, 15, 60 and 240 scheduled minutes, in units of the decision's volatility over that horizon:

| Label | Meaning |
| --- | --- |
| `fwd` | Close change over the horizon |
| `mfe`, `mae`, `range` | Largest rise, largest fall, and high minus low |
| `lvol` | Log of forward realized volatility over the current volatility scale |
| `long_hit`, `short_hit` | Bracket result with a stop of 1 and a target of 2: +1 target first, −1 stop first, 0 neither. A minute that touches both counts as the stop |
| `long_move`, `short_move` | The bracket's result in the same units |
| `same_date` | Whether the horizon ends on the same clearing date |

A label is missing when its horizon crosses a roll or an unknown minute. `same_date` is calendar information and is not masked that way: read it beside a known label. `next_open` is the next minute's first price against the decision close.

## Studies

`uv run research study NAME PRODUCT...` runs one study on the latest development panels and writes `data/research/studies/NAME-ID/summary.json`, archiving published summary bytes by SHA-256 under `data/research/studies/evidence/`. For summaries stored before evidence archiving existed (such as the 64 runs behind `robustness-50313b7f4ed8`), run `uv run research archive-evidence` once to idempotently copy all existing summaries into `evidence/` without altering any live folder or verdict. Each summary carries the screen that was declared before the results were read, the options, the bracket distances and contract multipliers it read, the version of the model library, and a digest of the study and panel code. A stored summary is read back only when all of those match.

| Study | Question |
| --- | --- |
| `cost` | How large is the round-trip cost against a typical move, by product, year and hour? |
| `spreads` | What quoted spread does the MBP-1 archive of the source project show (`--archive`), and how does it compare with the cost assumption? |
| `screen` | Which inputs rank forward movement and forward volatility, consistently across eras and products? |
| `events` | How large is the move around each event type, which way, and does the first reaction continue? |
| `volatility` | How much of forward volatility does a model explain, beyond the time of day? |
| `direction` | Does a model's forecast of the forward move rank outcomes, and do its strongest forecasts cover their cost? |
| `bracket` | Does a model pick the trend rule's better trades, after costs? |
| `robustness` | Does NQ's `bracket` policy survive changes that should not matter? It reads stored `bracket` runs and names any that are missing. Its own code is not part of a bracket run's identity, so a correction to the check scores the same runs again. |
| `combine` | Does any combination of the switched-on side rules beat the best that the same search reaches with sides flipped on whole dates? Built and not yet run; the [rules guide](rules.md#the-combine-study) describes it, its options (`--rules`, `--votes`, `--draws`, `--list`) and how to switch rules. |

Options: `--horizon` (model studies, default 60), `--entry close` or `next_open`, and `--cost base` or `spread`. The `bracket` study also takes `--stops level` or `gap`, `--offset`, `--seed` and `--inputs-of PRODUCT...`.

- **Entry.** `close` prices a decision at its own minute close. `next_open` moves the entry to the next minute's first price, which is the carried last trade when that minute has none. The bracket's stop and target stay anchored on the decision close. An entry already beyond the stop or the target is closed at once for no gain or loss and still pays its cost.
- **Stops.** `level` fills a stop at its level. `gap` fills it at the worse of its level and that minute's first price, so a stop that the market opens beyond costs the gap. A target always fills at its level.
- **Offset and seed.** Decisions are sampled every 15 scheduled minutes from row `--offset`. `--seed` sets the models' random state.
- **Inputs.** A model uses the inputs every panel of its fit holds. A fit on the six products has 66: it has no input measured on another product, because no peer is shared by all six, and none tied to one product's calendar. A fit on NQ alone would also get two inputs for Treasury coupon auctions and six from ES and ZN. `--inputs-of ES NQ CL GC ZN 6E` holds any fit to the inputs those products share.
- **Cost.** `base` charges one adverse tick and $2.50 a side. `spread` is a stress. It charges each side the larger of one tick and the whole quoted spread, twice the half spread a market order crosses, taking the spread as the product's 2026 ratio of spread to volatility times the minute's volatility. It is never below the base. Its ratios come from confirmation-period quotes, so it checks a candidate and does not select one.

Intervals in the `screen`, `direction` and `bracket` studies resample whole clearing dates, with every product together, because minutes that share a date are not independent. The `events` study uses simpler errors, described with its results. The `screen` study's era test ranks each product over its whole history and then splits the ranks by era. Its product test asks for agreement in all but one product when five or six are given, and in every product when fewer are. The model studies walk forward by year: each test year from 2015 to 2022 is forecast by a model trained on all earlier years, with the last two clearing dates of the training span removed. They use one gradient-boosting configuration that was not tuned. The `direction` study's bar for a strong forecast is set on the training rows, and the `bracket` policy's bar is the trade's own cost, so neither uses the test year.

## Results on the development period

All numbers are from the final runs on the committed code, for ES, NQ, CL, GC, ZN and 6E. The same studies were run while the code was being written and once more after an independent review changed it, so these are not first looks. Units are the decision's volatility over the horizon unless dollars or ticks are named.

### Cost against a typical move

Round-trip base cost divided by the typical move over each horizon. Medians over Chicago hours 08 to 14, all development years.

| Product | One-minute volatility (ticks) | Cost (ticks) | 5 min | 15 min | 60 min | 240 min | 1,380 min |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| ZN | 0.83 | 2.32 | 1.25 | 0.72 | 0.36 | 0.18 | 0.08 |
| ES | 1.73 | 2.40 | 0.62 | 0.36 | 0.18 | 0.09 | 0.04 |
| 6E | 2.95 | 2.80 | 0.41 | 0.24 | 0.12 | 0.06 | 0.03 |
| CL | 3.43 | 2.50 | 0.33 | 0.19 | 0.09 | 0.05 | 0.02 |
| NQ | 4.16 | 3.00 | 0.32 | 0.19 | 0.09 | 0.05 | 0.02 |
| GC | 3.54 | 2.50 | 0.32 | 0.18 | 0.09 | 0.05 | 0.02 |

At five minutes the cost is a third to more than the whole of a typical move. At 60 minutes it is a tenth to a third. A rule can trade only its largest forecasts, so the ratio is a hurdle and not a verdict. The earlier fixed-rule experiments traded where the hurdle is highest.

**Spreads.** Nine sampled days from December 2025 to August 2026 in the MBP-1 archive gave median quoted spreads of 1.03 ticks for ES, 1.25 for 6E, 1.58 for CL, 2.54 for NQ and 3.97 for GC. The archive has no ZN. One adverse tick a side matches a two-tick spread, so the base cost covers ES, 6E and CL and understates NQ and GC at 2026 volatility. These days lie in the confirmation period. The read was limited to quotes, has two lines in the confirmation log, and looked at no signal or outcome.

### Volatility is predictable

The `volatility` study forecasts the log ratio of the next 60 minutes' realized volatility to the current scale, every 15 minutes, from 67 inputs. Windows with no price change at all have no log and are left out.

| Forecast | Out-of-sample R², mean of 8 test years | Range |
| --- | ---: | ---: |
| Mean for the product and Chicago quarter hour (clock baseline) | 0.49 | 0.38 to 0.55 |
| Model without clock, session and event inputs | 0.56 | 0.52 to 0.61 |
| Model with every input | 0.70 | 0.65 to 0.74 |

The full model removes 42% of the squared error the clock baseline leaves. The clock, session and event inputs together lift the model from 0.56 to 0.70. The study does not separate the events from the clock.

### Events move volatility, not direction

Mean absolute move in the first five minutes after each event, where an ordinary five minutes averages 0.80.

| Event | ES | NQ | CL | GC | ZN | 6E |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Employment report | 5.4 | 5.0 | 2.8 | 8.6 | 10.3 | 6.3 |
| FOMC statement | 5.0 | 4.7 | 2.1 | 6.0 | 5.5 | 5.6 |
| CPI | 3.5 | 3.6 | 1.5 | 4.5 | 5.1 | 4.3 |
| ISM manufacturing | 2.8 | 2.8 | 1.9 | 2.9 | 3.7 | 2.5 |
| Retail sales | 1.7 | 1.7 | 1.3 | 3.4 | 4.3 | 2.9 |
| GDP | 1.7 | 1.6 | 1.3 | 3.0 | 2.7 | 2.0 |
| Jobless claims | 1.5 | 1.5 | 1.2 | 2.4 | 2.2 | 1.9 |
| EIA petroleum | | | 3.9 | | | |
| NYSE open | 1.8 | 2.3 | 1.4 | 1.3 | 0.9 | 0.9 |
| NYSE close | 1.0 | 1.1 | 0.4 | 0.5 | 0.6 | 0.4 |
| London open | 0.9 | 0.9 | 0.9 | 0.9 | 0.8 | 1.0 |

The mean signed move is within about two standard errors of zero for every scheduled release. The largest exceptions are about a tenth of a unit (NQ and ES after the NYSE close, NQ after the London open), well under the five-minute cost.

The study also asks whether the first five minutes' move continues. Across 61 event and product pairs and two later windows (122 comparisons), the leads are below. Their standard errors are approximations: a signed move's is the spread of the moves over the square root of their number, and a correlation's is one over the square root of the number of occurrences, its value when there is no relation. Neither resamples dates.

- After CPI, ES and NQ continue from minute 5 to 30: correlation 0.31 and 0.32 (standard error 0.08, 149 releases).
- After the FOMC statement, GC and 6E continue from minute 5 to 30 (0.30 and 0.34, standard error 0.10, 102 statements), and ZN from minute 30 to 120 (0.30).
- 6E reverses after the NYSE close (−0.21, standard error 0.02, 3,084 days). The moves there are half an ordinary one, so this is probably bid-ask bounce in a quiet hour.

These are leads to test on their own with a declared screen. Nothing was traded on them.

### Recent moves reverse

The `screen` study ranked 66 inputs shared by all six products against forward movement and forward volatility at four horizons: 528 pairs.

- **Volatility:** 134 pairs pass. The strongest for the next 60 minutes are one-second volatility over the last five minutes (0.68), the 60-minute range width (0.62), the last hour's volatility against the scale (0.61), the share of seconds that traded (0.60) and the time until the next settlement (−0.58).
- **Direction, priced at the close:** 87 pairs pass and 86 of them are negative. Recent momentum, RSI, position in the range and one-second flow all point against the next move. The strongest is one-minute RSI against the next five minutes (−0.067), and ZN is twice the others (−0.13).
- **Direction, priced at the next open:** 80 pairs still pass, 79 of them negative. The strongest falls to −0.041 and ZN falls to −0.046, in line with the other products. That fall is what the last trade bouncing between bid and ask would produce. Bars of last trades cannot separate bounce from a real one-minute reversal.

So at these horizons the measurable relation is reversal. No input passes with a trend-following sign. A correlation of 0.03 to 0.04 at five and fifteen minutes is small against the costs in the table above. No policy was tested at those horizons.

### Direction forecasts do not cover their cost

The `direction` study forecasts the forward move from every input. It then trades the test decisions whose forecast is at least as large as the largest tenth of the model's forecasts on its training rows. That bar picked 10.6% to 11.0% of test decisions.

| Horizon | Entry | Out-of-sample rank correlation (se) | Strong forecasts, net of base cost (se) | Declared screen |
| --- | --- | ---: | ---: | --- |
| 60 min | close | 0.048 (0.002) | −0.052 (0.008) | failed |
| 60 min | next open | 0.043 (0.002) | −0.040 (0.008) | failed |
| 240 min | close | 0.039 (0.004) | +0.018 (0.015) | failed |
| 240 min | next open | 0.036 (0.004) | +0.002 (0.016) | failed |

The forecast is real and stable: the correlation is positive in every test year. Before costs the strong forecasts average 0.07 to 0.09 units, and the cost takes it.

### A model-filtered trend rule

The `bracket` study keeps direction simple and asks the model a narrower question. The rule takes the side of the 60-minute change when the 240-minute change agrees. Its trade is a bracket with a stop of 1 and a target of 2. A model forecasts that trade's result, and the policy takes the trade only when the forecast exceeds its cost. The declared screen is on every decision: the policy's mean net result is more than two standard errors above zero.

Per decision, test years 2015 to 2022, decisions every 15 minutes:

| Horizon | Entry | Cost | Rule, every trade, net | Policy trades (share of rule) | Policy net (se) | Policy net (ticks) | Declared screen |
| --- | --- | --- | ---: | ---: | ---: | ---: | --- |
| 60 min | close | base | −0.151 | 31,959 (4.6%) | +0.019 (0.009) | 2.0 | passed |
| 60 min | next open | base | −0.149 | 31,926 (4.6%) | +0.022 (0.009) | 2.0 | passed |
| 60 min | next open | spread | −0.156 | 28,430 (4.1%) | +0.026 (0.010) | 2.3 | passed |
| 240 min | close | base | −0.076 | 80,018 (11.5%) | +0.030 (0.009) | 5.1 | passed |
| 240 min | next open | base | −0.075 | 81,521 (11.7%) | +0.030 (0.009) | 4.7 | passed |
| 240 min | next open | spread | −0.079 | 77,527 (11.1%) | +0.029 (0.009) | 4.7 | passed |

The rule alone has no edge: its gross result is −0.003 to −0.007 and it loses its cost. The policy passes in all six runs, by 2.0 to 2.6 standard errors at 60 minutes and by about 3 at 240. The six runs share their data and are not six confirmations. The model's probability of reaching the target beats the prevalence baseline on the Brier score in every test year (0.044 to 0.049 against 0.047 to 0.053 at 60 minutes).

Those decisions overlap, so the study also replays the policy's trades as a ledger: one contract, one position per product, and a new decision is taken only after the previous trade of that product has ended. The ledger has no pass mark of its own. Its drawdown is on daily totals.

| Horizon | Entry | Cost | Trades | Net | Per trade (se) | Largest daily drawdown | Losing years |
| --- | --- | --- | ---: | ---: | ---: | ---: | --- |
| 60 min | close | base | 14,224 | $189,967 | $13.36 (6.84) | $60,258 | 2019, 2022 |
| 60 min | next open | base | 14,051 | $177,654 | $12.64 (6.45) | $63,207 | none |
| 60 min | next open | spread | 12,690 | $170,573 | $13.44 (6.87) | $70,521 | none |
| 240 min | close | base | 15,066 | $173,899 | $11.54 (9.59) | $109,307 | 2016, 2018, 2020, 2022 |
| 240 min | next open | base | 15,320 | $236,213 | $15.42 (9.59) | $87,161 | 2016, 2018, 2020 |
| 240 min | next open | spread | 14,675 | $209,899 | $14.30 (9.62) | $96,896 | 2016, 2018, 2020 |

As non-overlapping trades the result is weaker. The 60-minute ledger earns about $13 a trade, two standard errors from zero. The 240-minute ledger is 1.2 to 1.6 standard errors from zero, and 2021 supplies two thirds or more of its total.

By product, in the 60-minute run with the close entry and base cost:

| Product | Ledger trades | Net | Per trade | Per decision (se) | Note |
| --- | ---: | ---: | ---: | ---: | --- |
| NQ | 7,496 | $143,607 | $19.16 | +0.028 (0.010) | $99,652 of it in 2020 and 2021 |
| 6E | 896 | $40,720 | $45.45 | +0.075 (0.038) | $51,485 in 2015 and a loss in the other seven years together |
| GC | 1,618 | $17,657 | $10.91 | +0.021 (0.024) | inside its noise |
| ES | 2,215 | $8,711 | $3.93 | +0.007 (0.022) | inside its noise |
| ZN | 49 | $651 | $13.28 | +0.004 (0.126) | too few trades to read |
| CL | 1,950 | −$21,379 | −$10.96 | −0.030 (0.022) | loses in all three 60-minute runs |

- **The result is NQ.** NQ is the only product more than two standard errors above zero per decision in every run: 2.7 to 3.3 at 60 minutes and 3.7 to 3.9 at 240. Its ledger earns $118,474 to $169,105 across the six runs. Without NQ the 60-minute ledger nets $46,360, and less than nothing once 6E's 2015 is also set aside.
- **6E is one year.** An earlier run of this study placed nearly all of 6E's 2015 profit on January 15, 2015, the day of the Swiss franc shock. The ledger does not store days, so this run was not re-checked.
- **Dollars concentrate in volatile years.** 2020 and 2021 supply $121,490 of the $189,967. A unit is worth more dollars when volatility is high, so some of that is arithmetic. In volatility units the pooled policy is positive in five or six of the eight test years in each 60-minute run.
- **The selection is fragile.** Before the review, the same 60-minute study with the close entry and base cost earned $18.26 a trade on 14,080 trades, with $42,412 from ES. That run differed in how one input, `from_open`, was measured and in a detail of the training cut. The policy trades about one rule decision in twenty, and a small change in the model moved which ones.

### What this supports

1. Volatility can be forecast well beyond the time of day. This is the firmest result, and it can size brackets and positions whatever the direction signal.
2. At horizons under an hour the visible relation is reversal, and it is small against base costs. No policy was tested there.
3. Events change the size of moves. Direction after them is a lead in two places (after CPI in ES and NQ, after the FOMC statement in GC and 6E), untested as a rule.
4. One lead was worth more work: the model-filtered trend rule in NQ. It then failed the robustness check below, so it is not a candidate. It was never a finding. Six bracket runs and four direction runs were read on the same data, the pooled ledger is two standard errors from zero, the other five products add nothing reliable, and nothing here models a fill.

The robustness check below was the next step, on development data, before anything could be frozen.

### Robustness check of the NQ rule

`uv run research study robustness ES NQ CL GC ZN 6E` applies marks that were written down before any of its runs were read.

**Subject.** NQ's 60-minute bracket policy, entered at the next open, at base cost, with stops filled at the gap. That stop fill is harsher than in the results above.

**Changes that should not matter.** Each of the fifteen decision offsets inside the quarter hour, so every run trains and tests on different minutes. Two fits: one on the six products ES, NQ, CL, GC, ZN and 6E, and one on NQ alone. Both use the 66 panel inputs all six panels hold (`--inputs-of`), pinned in the code by a digest of their names and none of them measured on another product. As in every bracket fit, the model also gets the product and the rule's side. The two fits therefore differ only in the rows they train on. Every run must cover the whole development period and the test years 2015 to 2022.

**Marks.** For each fit, all four must hold:

1. Over the fifteen offsets together, the policy's mean net result per decision is more than two standard errors above zero, resampling whole clearing dates. A standard error of zero does not pass.
2. At least twelve of the fifteen offsets have a positive mean net result.
3. At least twelve of the fifteen one-position ledgers earn a positive amount a trade.
4. In volatility units, at least six of the eight test years are positive, and the mean stays positive without the year that contributes most. A year without a decision is not positive.

In the code, a standard error below a billionth of the mean counts as zero: it is the rounding left when every date returns the same. The check passes when both fits pass. Reported beside it without a mark: the 240-minute horizon and stops filled at their level (both fitted on NQ alone), model seeds 7, 11, 23, 37 and 51 fitted on NQ alone at offset zero, how often a stop's minute opened beyond the stop, and the other five products of the pooled fit.

A pass would not undo the choice of NQ from six products on the same data. It would say the result is not an accident of the sampled minutes, of one fit or of one year. A failure ends this lead before it costs a certification or a confirmation read.

**Result (December 4, 2026): the check fails.** The six-product fit holds all four marks. The fit on NQ alone holds the two offset marks and fails the other two: its mean is 1.5 standard errors above zero, and five of the eight years are positive where six were needed. Both fits had to pass. The summary is `robustness-50313b7f4ed8`, scored from 64 stored bracket runs. It names each run's summary folder and the SHA-256 of that file. Those digests are part of its ID, so runs stored again under the same IDs make a new verdict.

| Fit | Decisions | Mean net (se) | Offsets above zero | Ledgers above zero | Years above zero | Without 2021, the best year | Ledger a trade | Marks |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Six products | 280,785 | +0.034 (0.008) | 15 of 15 | 14 of 15 | 7 of 8 | +0.029 | $11.77 | all four hold |
| NQ alone | 461,534 | +0.009 (0.006) | 15 of 15 | 12 of 15 | 5 of 8 | +0.004 | $4.84 | 1 and 4 fail |

Decisions and ledger trades are counted over the fifteen offsets together. The offsets sample overlapping trades of one rule, so their dollars do not add up to an account.

| NQ's mean net result by test year | 2015 | 2016 | 2017 | 2018 | 2019 | 2020 | 2021 | 2022 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Six products | +0.051 | +0.055 | −0.002 | +0.070 | +0.041 | +0.032 | +0.054 | +0.007 |
| NQ alone | −0.027 | −0.017 | +0.012 | +0.010 | +0.008 | +0.024 | +0.035 | −0.001 |

- **What failed.** Trained on NQ's own rows with the same 66 inputs, the model takes more of the rule's trades (29,372 to 32,722 decisions an offset, against 17,713 to 20,877) and earns about a quarter as much on each. It loses in 2015 and 2016, the two years with the least training history, and is flat in 2022.
- **What held.** The sampled minute does not matter to the sign: all 30 runs are positive per decision. In the six-product fit NQ ranges from +0.028 to +0.042 across offsets, is positive in seven years and keeps +0.029 without 2021. That result is not an accident of one offset or one year. It does depend on training with the other five products' rows, and the check cannot say why. Those rows may teach a better filter. Or the six-product fit may be the one configuration, of those read on this data, that happened to favor NQ.
- **The ledger moves with the sampled minute.** One position at a time earned from −$4.42 to $24.60 a trade across the fifteen offsets of the six-product fit, and from −$3.11 to $10.62 for NQ alone. A single ledger, as in the tables above, is one draw from that range.
- **Seeds (not marked).** On NQ alone at offset zero, five seeds give +0.005 to +0.014 per decision and $3.22 to $8.27 a trade. The model's random state moves the result by as much as the result itself.
- **Stops at the gap (not marked).** Between 0.4% and 0.9% of stops opened beyond their level, which cost 0.005 units a stop (each run's mean over all its stops, averaged over the thirty runs). With stops at their level NQ alone gives +0.010 (0.006), six years positive. At one-minute bars the gap fill changes little, and it is still a last trade and not a fill.
- **240 minutes, NQ alone (not marked).** +0.028 (0.009) over 679,970 decisions, fifteen offsets and fourteen ledgers positive, six years positive, +0.022 without 2021, $14.68 a ledger trade. This horizon was a diagnostic and was not the subject. It carries no pass.
- **The other five products (not marked).** In the six-product fit none is two standard errors above zero: ES +0.023 (0.016), GC +0.027 (0.018), 6E +0.038 (0.029), CL −0.004 (0.016), and ZN has 963 decisions.

**What follows.** The NQ rule is not frozen, nothing is certified, and no signal or outcome from the confirmation period was read. Any return to this rule, such as the six-product model as its own subject or the 240-minute horizon, is a new subject. It needs its own declaration before it is read, and it would be one more read of the same development data.

## What exploration cannot show

- **No fills.** A decision is priced at the minute close or at the next minute's first price, both last trades and not quotes. A target is assumed to fill at its level, and so is a stop unless the run uses `--stops gap`. The base cost is a fixed charge. The spread cost assumes the 2026 ratio of spread to volatility held in earlier years, which was not measured.
- **Overlapping decisions.** Decisions are sampled every few minutes and their horizons overlap. The date resampling accounts for the dependence inside a date, and a per-decision mean is not a portfolio return. A 240-minute label can end on the next clearing date, which single-date resampling does not cover. The bracket ledger takes one position per product at a time. It is still one contract with no margin, sizing or portfolio limit.
- **Eligibility set in hindsight.** A decision whose horizon reaches a roll or an unknown minute has no outcome and is left out of the studies and the ledger. Whole days and segments are marked unknown from data availability. A live rule needs its own answer for both.
- **One model, no tuning and no calibration.** The models use one configuration. Probabilities are not calibrated on earlier folds.
- **Simplified inputs.** RSI and range structure here are computed on scheduled minutes of the front contract. They approximate, and do not reproduce, the engine's same-phase windows and close-confirmed pivots.
- **Development period only, with one logged exception.** No signal, label or outcome from the confirmation period or the holdout has been read. The `spreads` study read quotes from nine confirmation-period days, and the `spread` cost uses its ratios. The base-cost runs depend on the development period alone.
