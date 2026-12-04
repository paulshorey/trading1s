# Futures direction research

The project asks whether the recent structure of price and RSI, volume participation and calendar context across three timeframes improve forecasts of direction. A second experiment asks whether those forecasts support a profitable trend-following policy after explicit costs. Both questions stay open.

## Data and decision time

Use Databento GLBX.MDP3 OHLCV-1s for 6B, 6E, 6J, 6L, 6S, CL, ES, GC, NG, NQ, PL, RTY, SI, YM and ZN. Keep exact prices and quantities through ingestion, resolve the outright by dated mapping, and keep its history separate across rolls. Databento groups trades by receive time, timestamps bars at the start of their interval and emits a record for an interval containing a trade. A completed second becomes usable at its end plus assumed delivery latency. [Databento schema](https://databento.com/docs/schemas/ohlcv)

## The process and where it stands

| Stage | Output | State in this repository |
| --- | --- | --- |
| 1. Source | Job provenance, contract bars, scheduled base rows and quality | Range catalog and native UTC-day contract reader work. GC 2021 partitions, historical regular-close corrections, six holiday groupings and a bounded prior-volume front table. Extend reference data before enabling other years or products. |
| 2. Windows | 1m@1s, 10m@10s and 1h@1m | Reuse the inherited ordinal and phase rules. The GC 2021 decision view joins all three latest completed windows each second, replays each selected date and records separate horizon exclusions. |
| 3. Indicators | RSI, ATR, EMA, stochastic, trailing relative volume, time to known events | The GC 2021 indicator view joins same-phase Wilder RSI and ATR from each delivery. Its normalized close change uses a one-tick floor. The delivery feature archive adds previous-session relative volume and dated clocks. |
| 4. Structure | Confirmed price pivots, HH/HL/LH/LL, trend, consolidation and volatility change | Native close-confirmed price and RSI pivots record same-side structure and distinct extreme/confirmation times. The delivery archive derives consolidation and the ratio of frozen reversal scales. |
| 5. Agreement | RSI structure versus price, volume on advances/pullbacks, agreement across timeframes | The native feature allowlist includes same-side RSI agreement and volume-confirmed direction. The [GC structure dataset](structure-training.md) exposes all nine price/RSI timeframe pairings and separate breach and invalidation fields. Predictive ablations remain for Step 4 of the conversion plan. |
| 6. Model and policy | Calibrated direction probabilities each second and one portfolio after costs | The [first bar-based execution simulator](gc-bar-simulator.md) compares four fixed policies on GC 2021. The [structure comparison](structure-training.md#gc-2021-results) tested nine RSI and breach policies and a separate all-frame price and RSI comparison. Volatility, direction and bracket-outcome models run as exploration studies on the [research panel](research-loop.md), with one lead named in NQ that failed its robustness check, and nothing certified. |

See the [continuity and roll design](contract-continuity.md), [GC benchmark](gc-calendar-benchmark.md) and [decision view](decision-view.md) for dated eligibility, contract changes and the remaining calendar gates.

## How research proceeds

The fixed-rule experiments on GC 2020–2022 lost about $25 to $32 a trade after base costs under every filter, and between about $0.50 and $6.60 a trade before costs ([GC 2021 results](structure-training.md#gc-2021-results), [GC 2020 and 2022 results](continuous-comparison.md#gc-development-results)). Fewer trades lowered modeled costs and accounted for most of the reduction in total losses. Gross results varied by filter, and every setting still lost money before and after costs. Base costs are 2.5 GC ticks a round trip. At 15 minutes the price-control signal averaged +1.43 ticks in its favour; all-RSI confirmation averaged +3.72 ticks on 418 signals but did not meet its prespecified improvement criterion ([15-minute diagnostic](structure-training.md#forward-direction-at-15-minutes)). So the work now looks for where a forecast can exceed its cost before simulating any more rules. The [first exploration results](research-loop.md#results-on-the-development-period) follow the four principles below.

1. **Explore, then certify.** Hypotheses are screened on a minute-level research panel that rebuilds in minutes and makes no claim of engine parity. Only a candidate that passes its declared screen is rebuilt through the verified engine, replayed second by second and audited. The two paths are separate code and separate documents, and an exploration result is never reported as a tradable result.
2. **Forecast before policy.** Measure what each input says about forward movement, by horizon, product and era, before choosing entries and exits. Costs are expressed against volatility for each product, era and time of day, so a horizon is only pursued where the hurdle is feasible.
3. **Predict volatility as well as direction.** The size of the next move is far more predictable than its sign. A volatility forecast sizes stops, targets and positions even where direction stays unpredictable, and the calendar is expected to explain much of it.
4. **A model filters a rule.** A simple trend rule chooses the side. A model estimates whether that trade's volatility-scaled bracket succeeds, and the policy trades only when the expected payoff exceeds cost by a declared margin.

## How results are judged

Predeclare horizon, target, eligible rows, comparison, cost and success criterion. Fit preprocessing, calibration and model on earlier data. Purge overlapping label horizons at split boundaries. Resample whole dates with products together and use week blocks for multi-session outcomes. Report pooled and by product, side and era. Count all variants, including negative results.

The development period is June 7, 2010 through December 31, 2022. The confirmation period is January 1, 2023 through August 31, 2026 and is read once per frozen candidate. Trade dates from September 1, 2026 are the holdout. Paul approved this split on December 2, 2026. `backtest_runner.periods` defines it, validates a research dataset's date range against one period and provides the confirmation-read log. The research panel calls them; the certification workflow that will is planned. GC and SI in 2026 were previously inspected. Download verification can cover the full archive. Forecast and policy evaluation use authorized periods only.

Measure probability quality on identical eligible decisions with Brier score, log loss, calibration and prevalence baselines. Judge a policy separately with one chronological portfolio, costs, drawdown, turnover and exposure. Freeze the signal before comparing stop management or execution. A directional forecast alone establishes no executable edge.
