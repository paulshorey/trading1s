# Futures direction research

The project asks whether the recent structure of price and RSI, volume participation and calendar context at one-second decision resolution improve forecasts of direction. A second experiment asks whether those forecasts support a profitable trend-following policy after explicit costs. Both questions stay open.

## Data and decision time

Use Databento GLBX.MDP3 OHLCV-1s for 6B, 6E, 6J, 6L, 6S, CL, ES, GC, NG, NQ, PL, RTY, SI, YM and ZN. Keep exact prices and quantities through ingestion, resolve the outright by dated mapping, and keep its history separate across rolls. Databento groups trades by receive time, timestamps bars at the start of their interval and emits a record for an interval containing a trade. A completed second becomes usable at its end plus assumed delivery latency. [Databento schema](https://databento.com/docs/schemas/ohlcv)

## The process and where it stands

| Stage | Output | State in this repository |
| --- | --- | --- |
| 1. Source | Verified native OHLCV-1s by delivery | The range catalog and reference-backed partition builder preserve observed bars, coverage, scheduled seconds, delivery identity and provenance. |
| 2. Windows | Rolling minute, 15-minute and hour | Each window ends at every completed trading second. The chart exposes rolling minute and hourly candles. |
| 3. Indicators | RSI, ATR, momentum, participation and dated clocks | Delivery-local state produces features with individual readiness rules. Calendar clocks use a pinned edition. |
| 4. Structure | Confirmed price and RSI pivots, trend and consolidation | The inventory includes close-confirmed classifications, support distance, current breach and persistent invalidation. |
| 5. Agreement | Price, RSI, volume and named peer context | Same-side price and RSI agreement, volume-confirmed direction and selected peer momentum are available. Compare candidate inputs on identical eligible rows. |
| 6. Models and policies | Frozen forecasts and chronological replay | The decision store supports rule-study exports, a development ridge baseline and a single-position simulation with assumed bar-open fills and declared tick costs. Calibrated probabilities and portfolio comparison remain planned. |

The [one-second guide](one-second-decisions.md) documents the row, build, rollout, chart and command interfaces.

## How research proceeds

The [project status](status.md) records earlier fixed rules and exploratory studies. No candidate has cleared certification. Future studies use the shared decision dataset.

1. **Explore, then certify.** Screen hypotheses on a frozen sample of one-second decisions. A candidate that passes its declared screen must pass the chronological replay and provenance audit before confirmation. Exploration scores forecasts without executable fills.
2. **Forecast before policy.** Measure what each input says about forward movement, by horizon, product and era, before choosing entries and exits. Costs are expressed against volatility for each product, era and time of day, so a horizon is only pursued where the hurdle is feasible.
3. **Predict volatility as well as direction.** The size of the next move is far more predictable than its sign. A volatility forecast sizes stops, targets and positions even where direction stays unpredictable, and the calendar is expected to explain much of it.
4. **A model filters a rule.** A simple trend rule chooses the side. A model estimates whether that trade's volatility-scaled bracket succeeds, and the policy trades only when the expected payoff exceeds cost by a declared margin.

## How results are judged

Predeclare horizon, target, eligible rows, comparison, cost and success criterion. Fit preprocessing, calibration and model on earlier data. Purge overlapping label horizons at split boundaries. Resample whole dates with products together and use week blocks for multi-session outcomes. Report pooled and by product, side and era. Count all variants, including negative results.

The development period is June 7, 2010 through December 31, 2022. The confirmation period is January 1, 2023 through August 31, 2026 and is read once per frozen candidate. Trade dates from September 1, 2026 are the holdout. Paul approved this split on December 2, 2026. `backtest_runner.periods` defines it, validates a research dataset's date range against one period and provides the confirmation-read log. The current publisher, studies, fitting and replay are limited to development data. The confirmation workflow for a frozen canonical candidate remains planned. GC and SI in 2026 were previously inspected. Download verification can cover the full archive. Forecast and policy evaluation use authorized periods only.

Measure probability quality on identical eligible decisions with Brier score, log loss, calibration and prevalence baselines. Judge a policy separately with one chronological portfolio, costs, drawdown, turnover and exposure. Freeze the signal before comparing stop management or execution. A directional forecast alone establishes no executable edge.
