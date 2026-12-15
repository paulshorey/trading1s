# Inventory: inputs, signals, rules and models

The [one-second decision dataset](one-second-decisions.md) supplies the current explorer, input inventory, rule-study export, model fitting and replay.

The explorer's input list comes from the active feature definitions described in the [strategy core guide](../../lib/strategy-core/README.md). Update this page and the applicable registry in the same PR that adds or retires an input, rule or model.

| Canonical model | Goal and state |
| --- | --- |
| [Standardized ridge](one-second-decisions.md#freeze-a-strategy) | Forecast side-adjusted close-to-close ticks (or clipped bracket probability) from ordered or causally lagged strategy inputs. Supports single-split or expanding-window walk-forward evaluation on development dates against the training-mean baseline. |
| [Regularized HistGBDT](one-second-decisions.md#freeze-a-strategy) | Non-linear `HistGradientBoostingRegressor` (side-adjusted ticks) and `HistGradientBoostingClassifier` (volatility-scaled bracket target-hit probability) over ordered or causally lagged inputs (`--lags`) with single-split or expanding-window walk-forward evaluation (`--walk-forward-days`), reporting Brier score, log loss, calibration bins, prevalence baselines, and expected net ticks after costs. |
| [Volatility-scaled bracket replay](one-second-decisions.md#freeze-a-strategy) | Optional `stop_vol`, `target_vol`, and `breakeven_vol` exits in `second-replay` scaled by `vol_ticks * sqrt(horizon / 60)` (1-tick floor) with conservative adverse resolution on ambiguous bars and exit-reason breakdown in `run.json`. |
| [One-second screens](one-second-decisions.md#freeze-a-strategy) | Development-only `second-screen` (date-resampled Spearman rank correlation across products) and `second-what-followed` (condition outcome cards via `conditions.summary`), logging every outcome read to `data/research/looks.jsonl`. |
| [Sustained moves](one-second-decisions.md#find-sustained-moves) | Development-only `second-opportunities` labels direction after a prompt close breakout and limited retracement. Includes comparison rows and pinned chart links. |

### One-second pivot divergence, recency and delta inputs

Registered in `strategy_core.second_features.inventory()` for each rolling frame `m` in `1, 15, 60`:

| Input | Unit | Measures | Readiness |
| --- | --- | --- | --- |
| `bull_div_low_{m}` | `flag` | `1` when `price_low_class_{m} = -1` and `rsi_low_class_{m} = 1`, `0` when both finite otherwise | Confirmed classified price and RSI lows |
| `hidden_bull_div_low_{m}` | `flag` | `1` when `price_low_class_{m} = 1` and `rsi_low_class_{m} = -1`, `0` when both finite otherwise | Confirmed classified price and RSI lows |
| `bear_div_high_{m}` | `flag` | `1` when `price_high_class_{m} = 1` and `rsi_high_class_{m} = -1`, `0` when both finite otherwise | Confirmed classified price and RSI highs |
| `hidden_bear_div_high_{m}` | `flag` | `1` when `price_high_class_{m} = -1` and `rsi_high_class_{m} = 1`, `0` when both finite otherwise | Confirmed classified price and RSI highs |
| `seconds_since_{price,rsi}_{high,low}_{m}` | `seconds` | Elapsed seconds since the latest confirmed price or RSI pivot high/low | Confirmed pivot on that series and side |
| `rsi_{high,low}_level_{m}` | `index_0_100` | Level of the latest confirmed RSI pivot high or low | Confirmed RSI high or low |
| `rsi_{high,low}_delta_{m}` | `rsi_points` | Latest minus previous confirmed RSI pivot level within the same segment | Two confirmed RSI pivots on that side |
| `price_{high,low}_delta_atr_{m}` | `atr` | Latest minus previous confirmed price pivot level in tick-floored ATRs | Two confirmed price pivots on that side and ready ATR |

## Earlier three-frame and minute-panel research

The following definitions, inputs and results describe the earlier engine and minute panel.

| Term | Meaning here |
| --- | --- |
| Input (metric, indicator) | A number known at the decision time, such as an RSI or a 60-minute change |
| Signal | A discrete state made from inputs, such as a trend of +1, 0 or −1 |
| Label | An outcome measured after the decision. It scores an idea and never enters a model as an input |
| Rule | A fixed condition that chooses a side and an exit |
| Model | A fitted forecast of a label |
| Policy | A rule, optionally filtered by a model, with a cost assumption |

The archived engine and research panel exposed different input sets.

| | Engine layer | Research panel |
| --- | --- | --- |
| Purpose | Certified, replayable features with a fill simulator | Fast exploration with no fills |
| Row | Every scheduled second of each delivery | Every scheduled minute of the front contract |
| Timeframes | `fast` 1m@1s, `middle` 10m@10s, `slow` 1h@1m | Lookbacks of 1 minute to 20 dates |
| Published | GC 2021 (252 dates) and January 3, 2022. CL April 20, 2020, RTY July 10 and 11, 2017, and ZN November 5 and 8, 2021 as fixtures. GC 2020 and 2022 were prepared for the [continuous comparison](archive/continuous-comparison.md), which computes five inputs | ES, NQ, CL, GC, ZN and 6E, June 7, 2010 to December 31, 2022 |
| Drawn in the [signal explorer](../../apps/research-web/README.md#historical-signal-explorer) | Yes | No |
| Guide | [Delivery features](archive/delivery-features.md), [structure](archive/structure-training.md) | [Research loop](research-loop.md) |

The other nine products (6B, 6J, 6L, 6S, NG, PL, RTY, SI, YM) have verified source data and no inputs in either layer, apart from the RTY fixture.

## Engine inputs and signals

Each of the three timeframes publishes these twelve, on each delivery ([definitions](archive/delivery-features.md#what-each-column-measures)):

| Name | Kind | Measures |
| --- | --- | --- |
| `rsi` | input | Same-phase Wilder RSI |
| `ret_atr` | input | Same-phase close change in ATR units |
| `price_high_class`, `price_low_class` | signal | The last confirmed price high or low against the previous one on that side: −1 lower, 0 equal, +1 higher |
| `rsi_high_class`, `rsi_low_class` | signal | The same for RSI pivots |
| `consolidating` | signal | Lower high and higher low |
| `pivot_scale_ratio` | input | Reversal threshold at the newer confirmed side over the older: above one is expansion |
| `high_agreement`, `low_agreement` | signal | Price class times RSI class: positive agrees, negative diverges |
| `relative_volume` | input | Window volume over the previous session's at the same scheduled offset |
| `volume_confirmed_direction` | signal | +1 for higher highs and lows, −1 for lower highs and lows, each only with relative volume above one; 0 when known and not confirmed; missing when either price pivot class or relative volume is unavailable |

Four clocks are shared: `since_segment_open`, `until_segment_close`, `since_fomc`, `until_fomc`. The [reference clocks](archive/calendar-engine.md#decision-clocks-step-3) add seconds since and until every applicable calendar event (`EVENT.since`, `EVENT.until`), each with a flag for an approximate time. The [continuous comparison](archive/continuous-comparison.md) reads five inputs on GC 2020 and 2022: `fast_return` and `slow_return` (the fast and slow `ret_atr`), and the middle frame's `price_trend`, `support_distance` and `rsi_change`.

The decision structure adds eleven per timeframe; its published dataset covers the front delivery of GC 2021 ([definitions](archive/structure-training.md#training-columns)):

| Name | Kind | Measures |
| --- | --- | --- |
| `price_trend`, `rsi_trend` | signal | +1 when the last confirmed high and low are both higher, −1 when both are lower, otherwise 0 |
| `agree_rsi_fast`, `agree_rsi_middle`, `agree_rsi_slow` | signal | This timeframe's price trend against each timeframe's RSI trend |
| `close_above_high`, `close_below_low` | signal | The current close against the last confirmed level |
| `opposing_breach` | signal | The close is beyond the level that supports the trend |
| `trend_invalidated` | signal | A breach has happened and both sides have not yet confirmed again. A new opposite trend starts fresh, and unknown coverage clears it ([rules](archive/structure-training.md#training-columns)) |
| `support_distance_atr` | input | Distance from the close to the supporting level, in ATR |
| `rsi_change_points` | input | RSI now less RSI 60 steps earlier |

Kept for audit and drawn in the explorer, but not model inputs: raw ATR, each pivot's extreme and confirmation time, and the confirmed levels.

**What is known about them.** They have been tested only as fixed rules on GC 2020 to 2022, listed below, in one [15-minute diagnostic](archive/structure-training.md#forward-direction-at-15-minutes), and in the continuous comparison's [five-minute score ranking](archive/continuous-comparison.md#gc-development-results), where no setting's pooled rank correlation reached 0.02. No model has been fitted on them, and they have not been screened across products or years, because they exist in full only for GC 2021, with GC 2020 and 2022 prepared for one comparison.

## Panel inputs

Each panel holds 95 to 97 inputs, 87 of them in all six. The two result columns are rank correlations from the stored `screen` study on the six products together, sampled every five minutes: with the next 60 minutes' move from the next minute's open (`fwd_60`) and with the next 60 minutes' volatility (`lvol_60`). Bold passed the [declared screen](research-loop.md#recent-moves-reverse). A negative direction value means the input points against the next move. Inputs that are not in all six panels were not screened.

| Input | Measures | Unit | Direction, 60 min | Volatility, 60 min | Products |
| --- | --- | --- | ---: | ---: | --- |
| **Volatility** | | | | | |
| `vol_ticks` | One-minute volatility scale in ticks | ratio | +0.002 | **−0.105** | all six |
| `vol_ratio` | log(60-minute volatility / session volatility) | log ratio | +0.010 | **+0.614** | all six |
| **Momentum** | | | | | |
| `mom_5` | Change over 5 scheduled minutes in volatility units | volatility units | **−0.015** | −0.009 | all six |
| `mom_15` | Change over 15 scheduled minutes in volatility units | volatility units | **−0.021** | −0.015 | all six |
| `mom_60` | Change over 60 scheduled minutes in volatility units | volatility units | **−0.028** | −0.030 | all six |
| `mom_240` | Change over 240 scheduled minutes in volatility units | volatility units | **−0.021** | **−0.052** | all six |
| `mom_1380` | Change over 1380 scheduled minutes in volatility units | volatility units | **−0.014** | **−0.055** | all six |
| `mom_d1` | Change since the close 1 clearing dates earlier in daily volatility units | volatility units | **−0.015** | −0.044 | all six |
| `mom_d5` | Change since the close 5 clearing dates earlier in daily volatility units | volatility units | −0.004 | −0.013 | all six |
| `mom_d20` | Change since the close 20 clearing dates earlier in daily volatility units | volatility units | +0.001 | +0.009 | all six |
| **Levels** | | | | | |
| `prev_high` | Distance above the previous clearing date's high in daily volatility units | volatility units | **−0.015** | −0.035 | all six |
| `prev_low` | Distance above the previous clearing date's low in daily volatility units | volatility units | **−0.017** | **−0.058** | all six |
| `from_open` | Change since this clearing date's first known open in daily volatility units | volatility units | **−0.016** | −0.044 | all six |
| **Oscillator** | | | | | |
| `rsi_1` | Same-phase Wilder RSI of 1-minute closes | index 0–100 | **−0.026** | −0.024 | all six |
| `rsi_1_change` | Change of that RSI over its last 1-minute step | RSI points | −0.006 | −0.002 | all six |
| `rsi_15` | Same-phase Wilder RSI of 15-minute closes | index 0–100 | **−0.028** | **−0.068** | all six |
| `rsi_15_change` | Change of that RSI over its last 15-minute step | RSI points | **−0.017** | −0.009 | all six |
| `rsi_60` | Same-phase Wilder RSI of 60-minute closes | index 0–100 | **−0.019** | **−0.068** | all six |
| `rsi_60_change` | Change of that RSI over its last 60-minute step | RSI points | **−0.025** | −0.023 | all six |
| **Range structure** | | | | | |
| `range_pos_60` | Close location in the 60-minute range: 0 at the low, 1 at the high | ratio | **−0.025** | −0.024 | all six |
| `range_width_60` | The 60-minute range in volatility units | volatility units | +0.008 | **+0.619** | all six |
| `high_step_60` | The 60-minute high minus the previous window's, in volatility units | volatility units | **−0.021** | +0.044 | all six |
| `low_step_60` | The 60-minute low minus the previous window's, in volatility units | volatility units | **−0.023** | **−0.106** | all six |
| `range_pos_240` | Close location in the 240-minute range: 0 at the low, 1 at the high | ratio | **−0.025** | −0.049 | all six |
| `range_width_240` | The 240-minute range in volatility units | volatility units | +0.006 | **+0.444** | all six |
| `high_step_240` | The 240-minute high minus the previous window's, in volatility units | volatility units | −0.009 | **+0.157** | all six |
| `low_step_240` | The 240-minute low minus the previous window's, in volatility units | volatility units | **−0.013** | **−0.250** | all six |
| `range_pos_1380` | Close location in the 1380-minute range: 0 at the low, 1 at the high | ratio | **−0.019** | **−0.070** | all six |
| `range_width_1380` | The 1380-minute range in volatility units | volatility units | −0.001 | **+0.105** | all six |
| **Pivot structure** | | | | | |
| `pivot_trend_15` | 15-minute price pivots: +1 higher high and low, -1 lower high and low, 0 mixed | ratio | **−0.016** | −0.038 | all six |
| `rsi_pivot_trend_15` | 15-minute RSI pivots: +1 higher high and low, -1 lower high and low, 0 mixed | ratio | −0.008 | −0.016 | all six |
| `pivot_agree_15` | 15-minute price trend times RSI trend: +1 when they agree, -1 when they oppose | ratio | +0.001 | +0.044 | all six |
| `pivot_leg_15` | 15-minute price leg: +1 rising since a confirmed low, -1 falling since a high | ratio | **−0.018** | −0.022 | all six |
| `pivot_high_15` | Printed close minus the latest confirmed 15-minute pivot high, in that frame's ATR | volatility units | **−0.022** | +0.042 | all six |
| `pivot_low_15` | Printed close minus the latest confirmed 15-minute pivot low, in that frame's ATR | volatility units | **−0.022** | **−0.130** | all six |
| `pivot_breach_15` | 1 when a printed close is beyond the 15-minute level that supports the trend (below the low in an uptrend, above the high in a downtrend) | flag | −0.000 | **+0.059** | all six |
| `pivot_trend_60` | 60-minute price pivots: +1 higher high and low, -1 lower high and low, 0 mixed | ratio | −0.008 | −0.035 | all six |
| `rsi_pivot_trend_60` | 60-minute RSI pivots: +1 higher high and low, -1 lower high and low, 0 mixed | ratio | −0.001 | −0.018 | all six |
| `pivot_agree_60` | 60-minute price trend times RSI trend: +1 when they agree, -1 when they oppose | ratio | −0.001 | −0.011 | all six |
| `pivot_leg_60` | 60-minute price leg: +1 rising since a confirmed low, -1 falling since a high | ratio | **−0.018** | −0.039 | all six |
| `pivot_high_60` | Printed close minus the latest confirmed 60-minute pivot high, in that frame's ATR | volatility units | **−0.018** | −0.032 | all six |
| `pivot_low_60` | Printed close minus the latest confirmed 60-minute pivot low, in that frame's ATR | volatility units | **−0.020** | **−0.104** | all six |
| `pivot_breach_60` | 1 when a printed close is beyond the 60-minute level that supports the trend (below the low in an uptrend, above the high in a downtrend) | flag | +0.001 | +0.019 | all six |
| `pivot_trend_240` | 240-minute price pivots: +1 higher high and low, -1 lower high and low, 0 mixed | ratio | −0.003 | −0.003 | all six |
| `rsi_pivot_trend_240` | 240-minute RSI pivots: +1 higher high and low, -1 lower high and low, 0 mixed | ratio | −0.001 | −0.008 | all six |
| `pivot_agree_240` | 240-minute price trend times RSI trend: +1 when they agree, -1 when they oppose | ratio | −0.002 | +0.004 | all six |
| `pivot_leg_240` | 240-minute price leg: +1 rising since a confirmed low, -1 falling since a high | ratio | **−0.013** | **−0.056** | all six |
| `pivot_high_240` | Printed close minus the latest confirmed 240-minute pivot high, in that frame's ATR | volatility units | **−0.013** | **−0.065** | all six |
| `pivot_low_240` | Printed close minus the latest confirmed 240-minute pivot low, in that frame's ATR | volatility units | **−0.013** | −0.050 | all six |
| `pivot_breach_240` | 1 when a printed close is beyond the 240-minute level that supports the trend (below the low in an uptrend, above the high in a downtrend) | flag | −0.002 | −0.002 | all six |
| **One-second detail** | | | | | |
| `flow_5` | (up-second volume − down-second volume) / both over 5 minutes: a proxy | ratio | **−0.016** | −0.012 | all six |
| `flow_15` | (up-second volume − down-second volume) / both over 15 minutes: a proxy | ratio | **−0.022** | −0.019 | all six |
| `flow_60` | (up-second volume − down-second volume) / both over 60 minutes: a proxy | ratio | **−0.030** | −0.032 | all six |
| `activity_5` | Share of the last 300 seconds that had a trade | ratio | +0.008 | **+0.595** | all six |
| `second_vol_5` | log(one-second realized volatility over 5 minutes / volatility scale) | log ratio | +0.009 | **+0.676** | all six |
| **Volume** | | | | | |
| `rel_volume_15` | log(15-minute volume / the same clock minutes' mean over the previous 20 dates) | log ratio | +0.002 | **+0.207** | all six |
| **Clock and own session** | | | | | |
| `clock_sin` | Sine of the Chicago time of day | ratio | −0.002 | **+0.493** | all six |
| `clock_cos` | Cosine of the Chicago time of day | ratio | −0.009 | **−0.383** | all six |
| `weekday` | Clearing date's weekday, Monday 0 to Friday 1 | ratio | +0.004 | +0.031 | all six |
| `session_open_since_s` | Own session: open since | seconds | +0.009 | **+0.464** | all six |
| `session_open_until_s` | Own session: open until | seconds | −0.004 | **−0.337** | all six |
| `session_close_since_s` | Own session: close since | seconds | +0.004 | **+0.288** | all six |
| `session_close_until_s` | Own session: close until | seconds | −0.007 | **−0.442** | all six |
| **Named events** | | | | | |
| `fomc_statement_since_s` | Seconds since the previous fomc_statement | seconds | +0.001 | +0.011 | all six |
| `fomc_statement_until_s` | Seconds until the next scheduled fomc_statement | seconds | −0.002 | −0.011 | all six |
| `us_employment_since_s` | Seconds since the previous us_employment | seconds | −0.000 | +0.020 | all six |
| `us_employment_until_s` | Seconds until the next scheduled us_employment | seconds | −0.000 | −0.020 | all six |
| `us_cpi_since_s` | Seconds since the previous us_cpi | seconds | −0.000 | −0.013 | all six |
| `us_cpi_until_s` | Seconds until the next scheduled us_cpi | seconds | −0.000 | +0.014 | all six |
| `nyse_open_since_s` | Seconds since the previous nyse_open | seconds | **−0.012** | −0.108 | all six |
| `nyse_open_until_s` | Seconds until the next scheduled nyse_open | seconds | **+0.011** | −0.018 | all six |
| `nyse_close_since_s` | Seconds since the previous nyse_close | seconds | +0.002 | **+0.325** | all six |
| `nyse_close_until_s` | Seconds until the next scheduled nyse_close | seconds | −0.008 | **−0.513** | all six |
| `london_open_since_s` | Seconds since the previous london_open | seconds | −0.000 | **−0.450** | all six |
| `london_open_until_s` | Seconds until the next scheduled london_open | seconds | +0.005 | **+0.430** | all six |
| `london_close_since_s` | Seconds since the previous london_close | seconds | −0.004 | **+0.161** | all six |
| `london_close_until_s` | Seconds until the next scheduled london_close | seconds | +0.003 | **−0.309** | all six |
| `tokyo_open_since_s` | Seconds since the previous tokyo_open | seconds | +0.001 | **+0.202** | all six |
| `tokyo_open_until_s` | Seconds until the next scheduled tokyo_open | seconds | +0.001 | −0.109 | all six |
| `treasury_coupon_auction_since_s` | Seconds since the previous treasury_coupon_auction | seconds | not screened | not screened | ES, NQ, GC, ZN, 6E |
| `treasury_coupon_auction_until_s` | Seconds until the next scheduled treasury_coupon_auction | seconds | not screened | not screened | ES, NQ, GC, ZN, 6E |
| `eia_petroleum_since_s` | Seconds since the previous eia_petroleum | seconds | not screened | not screened | CL |
| `eia_petroleum_until_s` | Seconds until the next scheduled eia_petroleum | seconds | not screened | not screened | CL |
| **Event categories** | | | | | |
| `any_macro_release_since_s` | Seconds since any macro_release | seconds | −0.007 | **−0.124** | all six |
| `any_macro_release_until_s` | Seconds until any scheduled macro_release | seconds | +0.006 | +0.010 | all six |
| `any_central_bank_since_s` | Seconds since any central_bank | seconds | +0.003 | +0.010 | all six |
| `any_central_bank_until_s` | Seconds until any scheduled central_bank | seconds | −0.001 | −0.001 | all six |
| `any_settlement_since_s` | Seconds since any settlement | seconds | +0.001 | **+0.378** | all six |
| `any_settlement_until_s` | Seconds until any scheduled settlement | seconds | −0.006 | **−0.575** | all six |
| `any_contract_expiry_since_s` | Seconds since any contract_expiry | seconds | −0.002 | −0.016 | all six |
| `any_contract_expiry_until_s` | Seconds until any scheduled contract_expiry | seconds | +0.002 | −0.021 | all six |
| `any_energy_report_since_s` | Seconds since any energy_report | seconds | not screened | not screened | CL |
| `any_energy_report_until_s` | Seconds until any scheduled energy_report | seconds | not screened | not screened | CL |
| `any_first_notice_since_s` | Seconds since any first_notice | seconds | not screened | not screened | GC, ZN |
| `any_first_notice_until_s` | Seconds until any scheduled first_notice | seconds | not screened | not screened | GC, ZN |
| **Related products** | | | | | |
| `peer_nq_mom_5` | NQ change over 5 minutes in its own volatility units | volatility units | not screened | not screened | ES |
| `peer_nq_mom_15` | NQ change over 15 minutes in its own volatility units | volatility units | not screened | not screened | ES |
| `peer_nq_mom_60` | NQ change over 60 minutes in its own volatility units | volatility units | not screened | not screened | ES |
| `peer_zn_mom_5` | ZN change over 5 minutes in its own volatility units | volatility units | not screened | not screened | ES, NQ, GC, 6E |
| `peer_zn_mom_15` | ZN change over 15 minutes in its own volatility units | volatility units | not screened | not screened | ES, NQ, GC, 6E |
| `peer_zn_mom_60` | ZN change over 60 minutes in its own volatility units | volatility units | not screened | not screened | ES, NQ, GC, 6E |
| `peer_es_mom_5` | ES change over 5 minutes in its own volatility units | volatility units | not screened | not screened | NQ, CL, ZN |
| `peer_es_mom_15` | ES change over 15 minutes in its own volatility units | volatility units | not screened | not screened | NQ, CL, ZN |
| `peer_es_mom_60` | ES change over 60 minutes in its own volatility units | volatility units | not screened | not screened | NQ, CL, ZN |
| `peer_6e_mom_5` | 6E change over 5 minutes in its own volatility units | volatility units | not screened | not screened | CL, GC |
| `peer_6e_mom_15` | 6E change over 15 minutes in its own volatility units | volatility units | not screened | not screened | CL, GC |
| `peer_6e_mom_60` | 6E change over 60 minutes in its own volatility units | volatility units | not screened | not screened | CL, GC |
| `peer_gc_mom_5` | GC change over 5 minutes in its own volatility units | volatility units | not screened | not screened | ZN, 6E |
| `peer_gc_mom_15` | GC change over 15 minutes in its own volatility units | volatility units | not screened | not screened | ZN, 6E |
| `peer_gc_mom_60` | GC change over 60 minutes in its own volatility units | volatility units | not screened | not screened | ZN, 6E |

Read the table this way:

- **Volatility is forecast by many inputs.** Recent one-second volatility, the 60-minute range, the share of seconds that traded and the clock all pass strongly.
- **Every price, RSI, range and flow input that passes for direction is a reversal.** None passes with a trend-following sign, and the largest is about −0.03 at 60 minutes. The one positive pass, `nyse_open_until_s`, is a clock and says nothing about trend. The same screen at 5 and 15 minutes is in the stored summary.
- **Event clocks carry volatility, not direction.** The [events study](research-loop.md#events-move-volatility-not-direction) measures each event's move directly.

### Labels

Forty labels over 5, 15, 60 and 240 scheduled minutes, in the decision's volatility units, and `next_open`: the forward move (`fwd`), largest rise and fall (`mfe`, `mae`), `range`, forward volatility (`lvol`), the long and short bracket results with a stop of 1 and a target of 2 (`long_hit`, `short_hit`, `long_move`, `short_move`) and `same_date`. [Definitions](research-loop.md#labels).

## Rules

No rule has earned its cost in a test that models fills. Every row below is on development data.

### Engine rules, with assumed fills

One GC contract, an entry on the next observed second, a ten-tick stop, a twenty-tick target and a five-minute time exit, at one adverse tick and $2.50 a side. Each switch is a named variant of its comparison, and variants cannot yet be combined across comparisons.

| Comparison | Variant | Condition added to its control | Trades | Net a trade |
| --- | --- | --- | ---: | ---: |
| [Simulator](archive/gc-bar-simulator.md), GC 2021 | `price` | Control: 1h and 1m close changes share a sign, and the 10m price pivots show a higher high and low (or lower for a short) | 22,603 | −$27.72 |
| | `price_rsi` | The 10m RSI pivots show the same structure | 10,892 | −$27.69 |
| | `price_volume` | 1m relative volume above one | 15,707 | −$27.51 |
| | `price_rsi_volume` | Both | 7,593 | −$27.48 |
| [Calendar](archive/calendar-engine.md#frozen-gc-comparison-step-5), GC 2021 | `price_rsi_volume_calendar` | `price_rsi_volume` with no entry in the last 300 seconds of a segment or within 300 seconds of an FOMC statement, CPI or employment report | 7,555 | −$27.43 |
| [Structure](archive/structure-training.md#gc-2021-results), GC 2021 | `price` | Control: 10m price trend with 1m and 1h close changes of its sign | 13,168 | −$26.83 |
| | `no_breach` | No current breach of the supporting level | 12,962 | −$26.97 |
| | `valid_structure` | Trend not invalidated | 12,409 | −$27.31 |
| | `rsi_fast`, `rsi_middle`, `rsi_slow` | That timeframe's RSI trend agrees | 4,363 / 6,217 / 3,913 | −$25.65 / −$26.77 / −$27.35 |
| | `rsi_all` | All three RSI trends agree | 578 | −$27.25 |
| | `rsi_all_no_breach`, `rsi_all_valid` | `rsi_all` with each veto | 572 / 560 | −$27.03 / −$27.21 |
| | `price_all` | All three price trends agree | 1,976 | −$25.48 |
| | `price_rsi_all` | All three price and RSI trends agree | 231 | −$31.58 |
| [Continuous](archive/continuous-comparison.md#gc-development-results), GC 2020 and 2022 | `control` | The structure control's signal on those years | 18,517 / 14,027 | −$26.60 / −$27.05 |
| | `distance` | At least one ATR from the supporting level | 15,515 / 11,897 | −$26.97 / −$27.84 |
| | `rsi_change` | RSI change in the trade's direction | 13,557 / 10,351 | −$26.77 / −$27.98 |
| | `both` | Both | 12,217 / 9,438 | −$27.10 / −$28.77 |

All of these lost before costs as well. Filters cut the number of trades and left the loss on each one where it was, close to the cost of about $25 a round trip. The exit, five minutes with a ten-tick stop, sits where cost is [a third or more of a typical move](research-loop.md#cost-against-a-typical-move).

### Panel rules, without fills

Decisions every 15 minutes on six products, test years 2015 to 2022, in volatility units after base cost, entered at the next open. A policy's mean is over the decisions it took, which overlap. The one-position ledger holds at most one position per product at a time. These are the `direction`, `bracket` and `robustness` studies.

| Rule | Definition | Result | State |
| --- | --- | --- | --- |
| Strong direction forecast | Take the sign of a model's forecast when its size is at least the 90th percentile of the training forecasts' sizes (10.6% to 11.0% of test decisions) | −0.040 (0.008) at 60 minutes, +0.002 (0.016) at 240 | Failed its screen |
| Trend rule | Side of the 60-minute change when the 240-minute change agrees. Stop 1, target 2, held up to 60 or 240 minutes | −0.149 at 60 minutes, −0.075 at 240 | No edge alone. It is the base of the next rule |
| Model-filtered trend rule, six products | The trend rule, taken only when a model's forecast of that trade exceeds its cost | +0.022 (0.009) at 60 minutes, +0.030 (0.009) at 240. One position at a time: about $13 a trade (se 6 to 7) at 60 minutes | Passed its screen. NQ supplies nearly all of it |
| Model-filtered trend rule, NQ | The same rule read for NQ at 60 minutes with stops filled at the gap, over fifteen decision offsets | Model trained on six products: +0.034 (0.008). Trained on NQ alone: +0.009 (0.006) | [Failed its robustness check](research-loop.md#robustness-check-of-the-nq-rule). Not a candidate. Retrying it needs a new declared subject |

### Side rules waiting for the combine study

Sixteen panel side rules are switched on in the [registry](rules.md#side-rules) for the `combine` study, which has not been run: momentum at 15, 60, 240 and 1,380 minutes; RSI against 50 at 15 and 60 minutes; the price and RSI pivot trends at 15, 60 and 240 minutes; the half of the 240-minute range; the 60- and 240-minute structure steps; and the peers' mean 60-minute momentum. None has a result as a rule yet.

Leads that have not been tested as rules: continuation after CPI in ES and NQ and after the FOMC statement in GC and 6E, and reversal at 5 and 15 minutes, where the cost is highest.

`strategies.BiasPullback` is inherited from the tick-data source project. It needs aggressor volume, which bars do not have, and it is not run on this data.

## Models

One untuned gradient-boosting configuration (`studies.BOOSTING`), fitted walk-forward by year on the panel. Each test year from 2015 to 2022 is forecast by a model trained on the earlier years.

| Model | Forecasts | Out of sample | Use |
| --- | --- | --- | --- |
| `volatility` | Log of the next hour's volatility over the current scale | R² 0.70, against 0.49 for the time of day | The firmest result. Not yet used to size a stop, a target or a position |
| `direction` | The forward move | Rank correlation 0.04 to 0.05, positive in every test year | Too small to cover cost |
| `bracket` | The trend rule's bracket result and its chance of reaching the target | Beats the prevalence baseline on the Brier score in every test year | Filters the trend rule |

Probabilities are not calibrated on earlier folds. No model reads an engine input.

## Gaps

- **The registry does not run engine rules.** [`rules.py`](rules.md) lists every rule with its switch and state, and the `combine` study searches the panel side rules. The engine rules' variants still live in their modules (`bar_simulator.VARIANTS`, `structure_policy.VARIANTS`, `continuous_policy.Switches`), and the model filter is fixed to the trend rule in `studies.bracket_model`.
- **Pivot structure is screened only in its minute-frame copy.** The engine's per-second structure is published in full for GC 2021 only (CL, RTY and ZN have short fixtures). The panel's [pivot inputs](research-loop.md#what-the-pivot-screen-found) on 15-, 60- and 240-minute frames passed the screen only where they measure distance from a level or the latest leg, both pointing against the next move as momentum does. The trend states, the RSI trend, their agreement and the breach flag showed no direction. No model or rule has used them yet.
- **Nothing shows a model's or a panel rule's decisions on a chart.** Study summaries hold totals by date. The signal explorer draws engine inputs and simulator ledgers, and the panel explorer draws panel inputs and labels.
- **Planned inputs not built:** overnight and opening ranges, and weekly momentum beyond 20 dates.
