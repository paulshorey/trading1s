# Research loop: explore on the panel, certify survivors

This guide covers the exploration path of the [plan's research loop](plan.md#4-research-loop): the minute-level research panel and the studies that read it. Exploration ranks ideas in minutes. It uses no fills and is not evidence of an executable edge. A candidate that passes its declared screen is then rebuilt through the verified engine (Steps 1 to 3 of the plan) and read once on the confirmation period.

## The research panel

`uv run research panel ES NQ CL GC ZN 6E` builds one panel per product for the development period and stores it under `data/research/panel/PRODUCT-PERIOD-ID/`. A build takes about seven minutes and 2.4 GB per product. Each column is one `.npy` file, so a study loads only what it reads. `manifest.json` records the calendar edition, the source file hashes, the code digest, the rolls and every column with its unit.

How a panel is made:

1. **One pass over the parent archive.** For each clearing date the front contract is chosen before that date's bars are read, from the previous date's volume. A contract may lead until its cutoff from `reference_source.lead_cutoff`, and the front never moves back to an earlier delivery.
2. **Minute bars from seconds.** The front's one-second bars become UTC minutes with open, high, low, close and volume, plus the number of seconds that traded, the volume of seconds that closed up and down, and the squared one-second changes. The up and down split is a proxy for signed flow. It is not the aggressor side.
3. **The scheduled grid.** Bars are laid on every scheduled minute from the [reference calendar](reference-calendar.md). A scheduled minute without a trade carries the last close with zero volume. A minute is unknown when no front is chosen, the vendor marks its UTC day degraded, or its whole segment has no print for the product.
4. **One continuous series.** Each roll's price gap, measured at the previous date's closes, is removed so that multi-day changes are comparable. No feature window or label crosses an unknown gap.

Sessions, clearing dates, expiries, ticks and event times all come from the reference calendar. A panel is built inside one research period: `--period confirmation` needs `--purpose` and appends a line to `data/research/confirmation-reads.jsonl`, and holdout dates are refused.

### Checked against the verified engine

The GC 2021 panel was compared with the certified GC benchmark. The five rolls fall on the same dates. The front contract agrees on all 249 dates where both choose one. The front's volume per clearing date equals the certified table on 250 of 251 dates, and the other date is the one with degraded vendor coverage, whose minutes the panel leaves unknown.

### Inputs

Each panel holds 74 to 76 inputs, depending on which events apply to the product. All are divided by a volatility scale, a range or a count, or are elapsed time.

| Family | Inputs | Unit |
| --- | --- | --- |
| Volatility | `vol_ticks` (one-minute scale, about one session's half-life), `vol_ratio` (last hour against it) | ticks, log ratio |
| Momentum | `mom_5`, `mom_15`, `mom_60`, `mom_240`, `mom_1380` over scheduled minutes. `mom_d1`, `mom_d5`, `mom_d20` since earlier clearing dates' closes | volatility units |
| Levels | `prev_high`, `prev_low` (distance from the previous date's extremes), `from_open` | daily volatility units |
| Oscillator | `rsi_1`, `rsi_15`, `rsi_60` (same-phase Wilder RSI) and each one's change over its last step | index, RSI points |
| Range structure | `range_pos_*` and `range_width_*` over 60, 240 and 1380 minutes. `high_step_*`, `low_step_*`: the window's high and low against the window before | ratio, volatility units |
| One-second detail | `flow_5`, `flow_15`, `flow_60` (up-second against down-second volume), `activity_5` (share of seconds that traded), `second_vol_5` | ratio, log ratio |
| Volume | `rel_volume_15` against the same clock minutes over the previous 20 dates | log ratio |
| Clock | `clock_sin`, `clock_cos` (Chicago time of day), `weekday`, and the four own-session distances | ratio, seconds |
| Events | Seconds since and until each of ten named events that apply, and the nearest of six categories (macro release, central bank, settlement, energy report, contract expiry, first notice) | seconds |
| Related products | `peer_*_mom_5`, `_15`, `_60`: two related products' recent moves at the same UTC minute | volatility units |

`vol_ticks` is the volatility scale divided by the tick. It is the one input that depends on the tick size, and the cost studies need it.

Every input is causal: its value at a minute reads bars completed by that minute's end. Tests change later bars and check that earlier values do not move, and multiply sizes by a constant and check that nothing changes.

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

A label is missing when its horizon crosses a roll or an unknown minute. `next_open` is the next minute's first price against the decision close.

## Studies

`uv run research study NAME PRODUCT...` runs one study on the latest development panels and writes `data/research/studies/NAME-ID/summary.json`. Each summary carries the screen that was declared before the results were read, the options and a digest of the study code.

| Study | Question |
| --- | --- |
| `cost` | How large is the round-trip cost against a typical move, by product, year and hour? |
| `spreads` | What quoted spread does the MBP-1 archive of the source project show (`--archive`), and how does it compare with the cost assumption? |
| `screen` | Which inputs rank forward movement and forward volatility, consistently across eras and products? |
| `events` | How large is the move around each event type, which way, and does the first reaction continue? |
| `volatility` | How much of forward volatility does a model explain, beyond the time of day? |
| `direction` | Does a model's forecast of the forward move rank outcomes, and do its strongest forecasts cover their cost? |
| `bracket` | Does a model pick the trend rule's better trades, after costs? |

Options: `--horizon` (model studies, default 60), `--entry close` or `next_open`, and `--cost base` or `spread`.

- **Entry.** `close` prices a decision at its own minute close. `next_open` moves the entry to the next minute's first price. The bracket's stop and target stay anchored on the decision close.
- **Cost.** `base` charges one adverse tick and $2.50 a side. `spread` charges each side the larger of one tick and the product's 2026 ratio of quoted spread to volatility times the minute's volatility, so it is never below the base.

Intervals resample whole clearing dates, with every product together, because minutes that share a date are not independent. The model studies walk forward by year: each test year from 2015 to 2022 is forecast by a model trained on all earlier years, with the last two clearing dates of the training span removed. They use one gradient-boosting configuration that was not tuned.

## Results on the development period

All numbers are from the final runs on the committed study code, for ES, NQ, CL, GC, ZN and 6E. The same studies were also run while the code was being written, so these are not first looks. Units are the decision's volatility over the horizon unless dollars or ticks are named.

### Cost against a typical move

Round-trip base cost divided by the typical move over each horizon. Medians over Chicago hours 08 to 14, all development years.

| Product | One-minute volatility (ticks) | Cost (ticks) | 5 min | 15 min | 60 min | 240 min | 1,380 min |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| ZN | 0.83 | 2.32 | 1.26 | 0.72 | 0.36 | 0.18 | 0.08 |
| ES | 1.73 | 2.40 | 0.62 | 0.36 | 0.18 | 0.09 | 0.04 |
| 6E | 2.95 | 2.80 | 0.41 | 0.24 | 0.12 | 0.06 | 0.03 |
| CL | 3.43 | 2.50 | 0.33 | 0.19 | 0.09 | 0.05 | 0.02 |
| NQ | 4.16 | 3.00 | 0.32 | 0.19 | 0.09 | 0.05 | 0.02 |
| GC | 3.54 | 2.50 | 0.32 | 0.18 | 0.09 | 0.05 | 0.02 |

A five-minute forecast has to be right by a third to more than a whole typical move just to pay for the trade. At 60 minutes the hurdle is a tenth to a third. The earlier fixed-rule experiments traded far inside the range where cost dominates.

**Spreads.** Nine sampled days from December 2025 to August 2026 in the MBP-1 archive gave median quoted spreads of 1.03 ticks for ES, 1.25 for 6E, 1.58 for CL, 2.54 for NQ and 3.97 for GC. The archive has no ZN. One adverse tick a side matches a two-tick spread, so the base cost covers ES, 6E and CL and understates NQ and GC at 2026 volatility. These days lie in the confirmation period. The read was limited to quotes, has two lines in the confirmation log, and looked at no signal or outcome.

### Volatility is predictable

The `volatility` study forecasts the log of the next 60 minutes' realized volatility against the current scale, every 15 minutes, from 67 inputs.

| Forecast | Out-of-sample R², mean of 8 test years | Range |
| --- | ---: | ---: |
| Mean for the product and Chicago quarter hour (clock baseline) | 0.49 | 0.38 to 0.55 |
| Model without event and session inputs | 0.56 | 0.52 to 0.61 |
| Model with every input | 0.70 | 0.65 to 0.74 |

The full model removes 42% of the squared error the clock baseline leaves. The event and session inputs account for about two thirds of the model's gain over that baseline.

### Events move volatility, not direction

Mean absolute move in the first five minutes after each event, where an ordinary five minutes averages 0.80.

| Event | ES | NQ | CL | GC | ZN | 6E |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Employment report | 5.4 | 5.0 | 2.8 | 8.6 | 10.4 | 6.3 |
| FOMC statement | 5.0 | 4.7 | 2.1 | 6.0 | 5.5 | 5.6 |
| CPI | 3.5 | 3.6 | 1.5 | 4.5 | 5.1 | 4.3 |
| ISM manufacturing | 2.8 | 2.8 | 1.9 | 2.9 | 3.7 | 2.5 |
| Retail sales | 1.7 | 1.7 | 1.3 | 3.4 | 4.3 | 2.9 |
| GDP | 1.7 | 1.6 | 1.3 | 3.0 | 2.7 | 2.0 |
| Jobless claims | 1.5 | 1.5 | 1.2 | 2.4 | 2.2 | 1.9 |
| EIA petroleum | | | 3.9 | | | |
| NYSE open | 1.8 | 2.4 | 1.4 | 1.3 | 0.9 | 0.9 |
| NYSE close | 1.0 | 1.1 | 0.4 | 0.5 | 0.6 | 0.4 |
| London open | 0.9 | 0.9 | 0.9 | 0.9 | 0.8 | 1.1 |

The mean signed move is within about two standard errors of zero for every scheduled release. The largest exceptions are about a tenth of a unit (NQ and ES after the NYSE close, NQ after the London open), well under the five-minute cost.

The study also asks whether the first five minutes' move continues. Across 61 event and product pairs and two later windows (122 comparisons), the leads are:

- After CPI, ES and NQ continue from minute 5 to 30: correlation 0.31 and 0.32 (standard error 0.08, 149 releases).
- After the FOMC statement, GC and 6E continue from minute 5 to 30 (0.30 and 0.34, standard error 0.10, 102 statements), and ZN from minute 30 to 120 (0.30).
- 6E reverses after the NYSE close (−0.21, standard error 0.02, 3,084 days). The moves there are half an ordinary one, so this is probably bid-ask bounce in a quiet hour.

These are leads to test on their own with a declared screen. Nothing was traded on them.

### Recent moves reverse

The `screen` study ranked 66 inputs shared by all six products against forward movement and forward volatility at four horizons: 528 pairs.

- **Volatility:** 134 pairs pass. The strongest for the next 60 minutes are one-second volatility over the last five minutes (0.68), the 60-minute range width (0.62), the last hour's volatility against the scale (0.61), the share of seconds that traded (0.60) and the time until the next settlement (−0.58).
- **Direction, priced at the close:** 87 pairs pass and 86 of them are negative. Recent momentum, RSI, position in the range and one-second flow all point against the next move. The strongest is one-minute RSI against the next five minutes (−0.067), and ZN is twice the others (−0.13).
- **Direction, priced at the next open:** 80 pairs still pass, 79 of them negative. The strongest falls to −0.041 and ZN falls to −0.046, in line with the other products. About 40% of the close-priced relation, and most of ZN's excess, was the last trade bouncing between bid and ask.

So at these horizons the measurable relation is reversal. No input passes with a trend-following sign. A correlation of 0.03 to 0.04 at five and fifteen minutes is far too small to pay the costs in the table above.

### Direction forecasts do not cover their cost

The `direction` study forecasts the forward move from every input and then trades the tenth of test decisions with the largest forecast.

| Horizon | Entry | Out-of-sample rank correlation (se) | Strongest tenth, net of base cost (se) | Declared screen |
| --- | --- | ---: | ---: | --- |
| 60 min | close | 0.046 (0.002) | −0.056 (0.009) | failed |
| 60 min | next open | 0.041 (0.002) | −0.041 (0.009) | failed |
| 240 min | close | 0.039 (0.004) | +0.017 (0.016) | failed |
| 240 min | next open | 0.035 (0.004) | +0.011 (0.017) | failed |

The forecast is real and stable: the correlation is positive in every test year. Before costs the strongest tenth averages about 0.08 units in each run, and the cost takes it.

### A model-filtered trend rule

The `bracket` study keeps direction simple and asks the model a narrower question. The rule takes the side of the 60-minute change when the 240-minute change agrees. Its trade is a bracket with a stop of 1 and a target of 2. A model forecasts that trade's result, and the policy takes the trade only when the forecast exceeds its cost. The declared screen: the policy's mean net result is more than two standard errors above zero.

Per decision, test years 2015 to 2022, decisions every 15 minutes:

| Horizon | Entry | Cost | Rule, every trade, net | Policy trades (share of rule) | Policy net (se) | Policy net (ticks) |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| 60 min | close | base | −0.151 | 32,053 (4.6%) | +0.025 (0.009) | 2.5 |
| 60 min | next open | base | −0.149 | 33,245 (4.8%) | +0.033 (0.009) | 3.1 |
| 60 min | next open | spread | −0.156 | 29,594 (4.2%) | +0.036 (0.009) | 3.1 |
| 240 min | close | base | −0.076 | 80,185 (11.5%) | +0.026 (0.009) | 4.6 |
| 240 min | next open | base | −0.075 | 81,521 (11.7%) | +0.029 (0.009) | 4.2 |
| 240 min | next open | spread | −0.079 | 77,521 (11.1%) | +0.028 (0.010) | 4.2 |

The rule alone has no edge: its gross result is −0.003 to −0.007 and it loses its cost. The policy passes the declared screen in all six runs. Entering at the next open does not hurt it, which fits the reversal above: a trend entry made one price later is made slightly better.

Those decisions overlap, so the study also replays the policy's trades as a ledger: one contract, one position per product, and a new decision is taken only after the previous trade of that product has ended.

| Horizon | Entry | Cost | Trades | Net | Per trade (se) | Largest drawdown | Losing years |
| --- | --- | --- | ---: | ---: | ---: | ---: | --- |
| 60 min | close | base | 14,080 | $257,161 | $18.26 (6.70) | $58,224 | none |
| 60 min | next open | base | 14,562 | $281,203 | $19.31 (6.49) | $73,677 | 2016 |
| 60 min | next open | spread | 13,156 | $257,727 | $19.59 (6.85) | $68,347 | 2016, 2022 |
| 240 min | close | base | 14,984 | $61,390 | $4.10 (9.96) | $125,746 | 2016, 2017, 2018, 2020, 2022 |
| 240 min | next open | base | 15,230 | $189,063 | $12.41 (9.17) | $115,645 | 2016, 2017, 2018, 2020, 2022 |
| 240 min | next open | spread | 14,521 | $199,353 | $13.73 (10.03) | $112,588 | 2016, 2017, 2018, 2020, 2022 |

**The 240-minute result does not hold.** As non-overlapping trades it is within one and a half standard errors of zero and loses in five of eight years. 2021 alone supplies nearly all of its total, or more.

**The 60-minute result holds as a ledger, with heavy concentration.** In the next-open, spread-cost run:

| Product | Trades | Net | Per trade | Note |
| --- | ---: | ---: | ---: | --- |
| NQ | 7,391 | $150,011 | $20.30 | $125,380 of it in 2020 and 2021 |
| ES | 2,279 | $58,072 | $25.48 | $54,671 of it in 2020 and 2021 |
| 6E | 499 | $39,462 | $79.08 | $43,155 in 2015, from the day of the Swiss franc shock; a loss in the other seven years together |
| GC | 1,412 | $28,687 | $20.32 | $27,191 of it in 2020 and 2021 |
| ZN | 42 | $1,780 | $42.37 | too few trades to read |
| CL | 1,533 | −$20,285 | −$13.23 | loses in all three 60-minute runs |

- Per decision, NQ (+0.036, se 0.010) and 6E (+0.143, se 0.059) are more than two standard errors above zero, and 6E's result is that one day. ES and GC are positive and inside their noise.
- 2020 and 2021 supply $210,179 of the $257,727. With the close entry and base cost they supply about half and every year is positive, so the spread across years depends on the variant.
- The model's probability of reaching the target beats the prevalence baseline on the Brier score in every test year (0.044 to 0.049 against 0.047 to 0.053).

### What this supports

1. Volatility can be forecast, and the calendar is a large part of it. This is the firmest result and it can size brackets and positions whatever the direction signal.
2. Horizons under an hour are closed to these inputs at base costs. The visible relation there is reversal and it is smaller than the cost.
3. Events change the size of moves. Direction after them is a lead in two places (after CPI in ES and NQ, after the FOMC statement in GC and 6E), untested as a rule.
4. One candidate is worth certifying: the model-filtered trend rule at 60 minutes in NQ, with ES beside it. It is a candidate, not a finding. Six bracket variants and four direction variants were read, the profit sits in two high-volatility years, and nothing here models a fill. Certification must show whether the result survives second-by-second replay, quoted spreads in 2020 and 2021, and the confirmation period.

## What exploration cannot show

- **No fills.** A decision is priced at the minute close or at the next minute's first price, both last trades and not quotes. A stop or target is assumed to fill at its level. The base cost is a fixed charge. The spread cost assumes the 2026 ratio of spread to volatility held in earlier years, which was not measured.
- **Overlapping decisions.** Decisions are sampled every few minutes and their horizons overlap. The date resampling accounts for the dependence, and a per-decision mean is not a portfolio return. The bracket ledger takes one position per product at a time. It is still one contract with no margin, sizing or portfolio limit.
- **One model, no tuning and no calibration.** The models use one configuration. Probabilities are not calibrated on earlier folds.
- **Simplified inputs.** RSI and range structure here are computed on scheduled minutes of the front contract. They approximate, and do not reproduce, the engine's same-phase windows and close-confirmed pivots.
- **Development period only.** Nothing here has read the confirmation period or the holdout.
