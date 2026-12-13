# GC pivot distance and RSI change

> Archived GC development experiment using the three-frame feature archive. See the [one-second decision guide](../one-second-decisions.md) for the current workflow.

## Frozen comparison

Use all GC trade dates in 2020 and 2022 as separate development replications around the previously examined 2021 benchmark. Cold-start each year, with no initial position or prior volume, and require new price pivots and indicator history within that year. Warm each delivery independently before front selection. Rank standard even-month GC deliveries using completed prior-session volume, retain the existing seven-calendar-day pre-delivery exclusion and require dated mapping, notice and expiry evidence. Take scheduled segments and tick regimes from a pinned reference calendar edition. Vendor coverage is a retrospective screen.

On observed completed minute closes, require usable windows and finite fast and slow same-phase ATR returns, directional middle price structure, middle signed distance to its supporting pivot (ATR), and middle same-phase RSI change (points). Use that one eligibility mask in every setting, including the control. The baseline signal is the middle price trend when both returns have its sign. The distance switch requires at least one ATR of clearance. The momentum switch requires strictly positive RSI change times the trade direction. Test neither switch, each alone, and both, with no threshold fitting. Zero RSI change fails the momentum switch. The same eligible minute can produce a different order or no order for each variant.

The primary policy endpoint is the change in net US dollars per common eligible minute against the control, including zero-trade dates. Also compare the conditional contribution of each switch with the other already enabled. Use the existing one-contract GC execution engine, a 300-second time exit, one-second latency, ten-tick stop, twenty-tick target, one adverse tick and $2.50 per side. Repeat with doubled slippage and fees. The time exit uses the first observed bar at or after the deadline. Open positions can span a closure. Pending orders cancel at the trade-date boundary. On a front change, an open position exits on its old delivery’s next observed bar. Report net per trade, gross, trade count, drawdown, sides and open end positions. Descriptive paired 95% intervals resample the same whole trade dates within each year, with 10,000 replicates and seed 2020. Pool by summing numerators and denominators across years. Consider a switch promising only if it improves on its matching control in both years with positive lower bounds at base cost and positive point differences under doubled costs. An adoptable policy also needs positive net performance.

Separately evaluate the continuous values on baseline signals whose native closes at the origin and exactly 300 scheduled seconds later are observed, with known intervening coverage, the same trade date and instrument. Measure Spearman correlation of each raw directional feature with direction times the close change in ticks, by year and side. Both correlations use identical labeled rows. Record the decision timestamps independently of the label mask. This diagnostic has no assumed fills. No forecast fitting, confirmation years or September 2026 holdout enter this comparison.

For a continuous ablation on those labeled baseline signals, rank the expected strength of a move using the weaker of the two absolute baseline ATR returns. Compress each contribution with `x / (scale + abs(x))`. The baseline and signed pivot clearance use a scale of one ATR; signed RSI change uses ten RSI points. Add only the enabled contributions to the baseline score. Report each of the four scores' Spearman correlations against signed five-minute movement on the very same labeled signals, including ties. These unfit scores express strength, not probabilities. Retain the raw feature diagnostics and use policy net as the primary endpoint.

## Running another comparison

From a checkout with the local GC parent archive, prepare both years and then run the switch grid. The preparation verifies the native source, partitions, calendar ordinals, front choices, windows and outcome masks. Each year is independent. Reuse the existing prepared source and decisions directories for subsequent comparisons.

```sh
root=data/research/gc-continuous
uv run research prepare-gc-year 2020 "$root"
uv run research prepare-gc-year 2022 "$root"
uv run research compare-gc-continuous "$root" "$root/runs" --years 2020 2022
```

Both switches accept `on`, `off` and `both`. The default is `--distance both --rsi-change both`. For example, `--distance off --rsi-change on` runs RSI change alone. Paired contrasts require both settings of the pair in the same run. To verify the optimized replay, first publish the default grid, then repeat the same command with `--every-second`. Confirm that both commands print the same run directory. The second run verifies every file in that directory byte for byte. A complete GC development year must be within 2011–2022, have one verified tick regime, dated mappings and evidence for the seven standard candidate deliveries. Future confirmation or holdout periods require a separate approved protocol.

Pin the printed run directory. Its `summary.json` records calendar, source, decision view, code and dependency hashes, switch settings, execution costs, portfolio metrics and paired intervals. `decisions-YEAR.npy` contains one common row per eligible minute with timestamp, instrument, both return inputs, price direction and the two raw continuous features. The separate `labels-YEAR.npy` contains aligned five-minute close changes in ticks before applying the signal direction, with NaN for exclusions. The chronological `daily.json` gives the delivery and common-row count for each trade date, signal counts and realized net cents by cost and setting. A trade spanning dates contributes its realized profit or loss to its exit date. The ledger retains the modeled order, entry and exit. Compare per-year decision file hashes to verify identical eligible rows across standalone runs, and label hashes to verify identical targets. Changing the calendar, input, costs or rules creates a new experiment identity.

## GC development results

The published grid for this comparison is `data/research/gc-continuous/runs/9101e28b515a9366e0d4fec056b583a65fd2d8993745e66969a6a927f3fac0d3/`.

The year builds reconciled 10,592,162 native outright rows in 2020 and 7,723,034 in 2022. Each year had five forward rolls. Eight of 253 trade dates in 2020 and three of 251 in 2022 abstained at selection. Both years abstained on their first date; the other abstentions followed incomplete prior-session coverage. The four settings received exactly 91,666 eligible observed minute closes in 2020 and 68,151 in 2022.

| Year | Switches | Base trades | Gross USD | Net USD | Net USD per trade | Doubled-cost net USD |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 2020 | Off | 18,517 | −29,620 | −492,545 | −26.60 | −964,120 |
| 2020 | Distance | 15,515 | −30,570 | −418,445 | −26.97 | −815,410 |
| 2020 | RSI change | 13,557 | −23,990 | −362,915 | −26.77 | −701,780 |
| 2020 | Both | 12,217 | −25,620 | −331,045 | −27.10 | −637,920 |
| 2022 | Off | 14,027 | −28,690 | −379,365 | −27.05 | −738,780 |
| 2022 | Distance | 11,897 | −33,740 | −331,165 | −27.84 | −635,900 |
| 2022 | RSI change | 10,351 | −30,800 | −289,575 | −27.98 | −558,380 |
| 2022 | Both | 9,438 | −35,600 | −271,550 | −28.77 | −514,870 |

All five comparisons passed the prespecified relative criterion for net dollars per common minute. With both switches on, pooled net improved by $1.69 per common minute (paired 95% date-bootstrap interval $1.55–$1.82). Adding distance with RSI already enabled improved net by $0.31 per common minute ($0.24–$0.38). Adding RSI with distance already enabled improved net by $0.92 ($0.81–$1.03). Together the switches removed 10,889 trades and saved $272,225 in modeled fees and slippage. In that comparison, gross P&L improved by $4,000 in 2020 and fell by $6,910 in 2022, yielding a $269,315 pooled net improvement after the cost savings. The pooled control lost $26.79 per trade and both switches lost $27.83. Every setting lost gross and after costs in both years. The pooled long and short base net results were −$446,820 and −$425,090 for the control, and −$308,205 and −$294,390 for both switches. Closed-trade drawdown fell from $872,000 to $602,755 as the trade count fell. All portfolios finished flat. In 2022 each base variant had one ambiguous bracket exit (target-first adds $300) and one position interrupted by unknown coverage.

The control carried 20 trades across trade dates in 2020 and 18 in 2022. After observing this, we repeated the paired resampling by whole ISO trading weeks within each year. All five base-cost comparisons retained positive lower bounds in both years. The pooled weekly 95% interval for enabling both switches was $1.55–$1.82 per common minute. The summary measures elapsed time between entry and exit bar starts, including closures.

| Year | Labeled baseline signals | Control score ρ | Add distance ρ | Add RSI change ρ | Add both ρ |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2020 | 17,077 | 0.0063 | −0.0009 | 0.0210 | 0.0151 |
| 2022 | 10,134 | 0.0068 | −0.0008 | 0.0068 | 0.0024 |
| Pooled | 27,211 | 0.0066 | −0.0007 | 0.0158 | 0.0105 |

For RSI alone added to the baseline score, pooled ρ was 0.0314 on longs and 0.0010 on shorts. Raw pivot clearance had slightly negative correlation in both years (−0.0162 and −0.0105). The RSI score improved ranking in 2020 and was essentially unchanged in 2022. Treat both switches as research settings. The study supports reduced turnover; it supplies little evidence of improved direction ranking and no profitable configuration.

The full-year every-second portfolio replay reproduced the published grid byte for byte. Running RSI change alone reproduced the grid’s decision files, label files, RSI-change score correlations, and all 48,078 RSI-only base and doubled-cost trades. The January 2021 overlap matched all five decision inputs on 25,919 eligible minutes in the existing benchmark.
