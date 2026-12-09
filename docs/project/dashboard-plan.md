# Dashboard plan: see every input, signal and rule

> Archived dashboard design for the minute panel and earlier signal explorer. See the [one-second decision guide](one-second-decisions.md) for the current workflow.

Paul asked on December 4, 2026 for a dashboard that shows every input, trend signal and rule, so that he can decide what to change and what to try, and for each rule to have a switch so that combinations can be compared. This plan advances Step 6 of the [conversion plan](plan.md#6-storage-ui-and-retirement) and item 4 of the [research loop](plan.md#4-research-loop). Steps 1 through 5 and step 6's panel pivots are built: the [inventory page and panel explorer](../../apps/research-web/README.md#panel-explorer) with find-where and study traces, and step 5's [rule registry and `combine` study](rules.md) (built and not run). Step 6's certified rollout is not. The [inventory](inventory.md) lists what there is to show.

## What the signal explorer already does

The [signal explorer](../../apps/research-web/README.md#historical-signal-explorer) is one full-window chart on a trading-time axis, over every sealed delivery-feature session it finds: GC 2021 in full and the short fixtures. At display buckets from one second to one trade date it draws the following. Candles and volume aggregate the whole bucket; inputs, levels and clocks are sampled at the bucket's last decision second; pivots and events keep their own times. A wide view hides a timeframe's price or RSI pivots when that series has too many and shows their count:

- candles, volume, confirmed price and RSI pivots with their HH, HL, LH and LL classes, and the confirmed levels;
- RSI for each of the three timeframes;
- a strip of colored rows per timeframe for price trend, RSI trend, their agreement, volume-confirmed direction, consolidation, breach and invalidation, plus one eligibility row, so the three timeframes can be compared (structure, breach, invalidation and eligibility exist for GC 2021 only);
- an **Inputs** panel with every delivery feature, clock and structure column at the cursor;
- calendar events, and the trades of a published simulator run, as chart layers.

So the chart library (`lib/research-charts`, `TimeChart`) can serve as the dashboard's chart. Adding a pane or a strip row for a column the server already returns is a few lines in `apps/research-web/src/signals/panes.ts`.

What the signal explorer cannot do. The panel explorer and inventory page of steps 1 and 2 now answer the first two rows:

| Limit | Consequence |
| --- | --- |
| It reads only the engine's sealed datasets | One product-year and a few fixture dates. None of the panel's 95 to 97 inputs, six products or 12.5 years |
| The column catalog holds names and units | No description, no test result and no state beside an input |
| It draws simulator ledgers only | No model forecast and no decision of a panel rule can be seen |
| Every chart has a time axis | No distribution, no table of outcomes by condition, by year or by product |
| No search | No way to ask where a combination of signals occurred |

## Steps

Each step is one PR and is useful without the next. Calculations stay in Python and the browser only draws.

### 1. Inventory page

**Built** at `/inventory/?archive=1`. Panel inputs carry their screen results and open in the panel explorer. Rules and models come from a hand-kept record in `backtest_runner/inventory.py` until step 5 gives them a registry. Engine inputs and signals are listed without a link to the signal explorer. The tables in [inventory.md](inventory.md) remain as the written record with its readings. The plan was:

`GET /api/inventory` assembles one read-only list from the panel manifests, the engine's declared features and pinned study summaries. The page shows, for every input, signal, rule and model: name, kind, layer, unit, description, the products and dates it covers, its screen results (direction and volatility at four horizons, by era and by product) and its state. A row opens the chart where the explorer already draws that item; other links and the rules of step 5 are added as their sources land. The tables in [inventory.md](inventory.md) then shrink to a pointer.

### 2. The research panel in the chart

**Built** at `/panel/?archive=1` with routes under `/api/panel/`. The server declares each input's display form, a flag or a sign is a strip row, and the ladders show the panel pivots of step 6. An event clock is still a line and not drawn beside its events. The plan was:

Add the panel as a second source of the window route: ES, NQ, CL, GC, ZN and 6E from 2010 to 2022 at one minute and coarser. Columns are memory-mapped files, so a window is cheap to serve.

- Any input chosen in the inventory becomes a pane. A unit alone does not fix the form (`clock_sin`, `range_pos_60` and `weekday` are all ratios), so each series gets declared display metadata: an index from 0 to 100 gets RSI guides, volatility units get a line around zero, a flag or a sign becomes a strip row, and an event clock is drawn as its own series beside the event lines, which show only when events happened.
- **Timeframe ladders.** One strip pane stacks the sign of each lookback: momentum over 5, 15, 60, 240 and 1,380 minutes and 1, 5 and 20 dates, RSI above or below 50 at 1, 15 and 60 minutes, and position in the 60-, 240- and 1,380-minute range. This is the cross-section of timeframes at each minute, for six products. The signs are computed by the server from stored inputs.
- Labels are outcomes known only afterwards. They are drawn in a separate group marked as hindsight and never beside the inputs by default.
- Prices are each contract's own, with rolls marked, as now.

### 3. Find where

**Built**, in the panel explorer as described in its [guide](../../apps/research-web/README.md#panel-explorer): a condition of up to eight clauses joined by "and", match shading, next and previous stretch, and an outcome card logged as a look. It conditions on panel inputs only, including the pivot signs; conditions on GC 2021 engine signals wait for the signal explorer. A browser test drives it against a fake panel. The plan was:

A condition builder over inputs and signals, for example "60- and 240-minute momentum up and 15-minute RSI below 40", or on GC 2021 "fast and middle price trend up, slow down".

- The chart shades every matching span and keys jump to the next and previous one.
- A card beside it reports the matches and their distinct dates, and what followed: the mean move and the share that rose at 5, 15, 60 and 240 minutes with standard errors that resample whole dates, the forward volatility, the round-trip cost on the same scale, and the same by year and by product. These are tables and small bars in HTML, so the chart library needs no new chart type.
- **Every look at outcomes is a trial.** The server appends each condition whose outcomes were shown to `data/research/looks.jsonl` and the card shows the running count. The route serves development dates only, as the explorer does.
- **Playground and check years.** By default the card reads 2010 to 2018. The years 2019 to 2022 are shown by a separate action, logged as one check of that condition, with labels purged at the split. A condition tuned by hand on the first span then has years it was not tuned on, without touching the confirmation period. Those years already informed the stored screens and models, so a check there is a development comparison, not an independent one.

### 4. Rules and models on the chart

**Built**, in `study_traces.py`, `studies.py` and the [panel explorer](../../apps/research-web/README.md#panel-explorer) (`Study` sheet, `S` key). `bracket` and `volatility` study runs publish versioned, atomic per-decision traces (`trace.json` + immutable `trace-v1-*` per-product `.npz` generation) beside `summary.json`, tied to `study_id` and `summary_sha256`. `studies._keep` publishes summaries atomically and archives every published summary (including overwritten bytes) by SHA-256 under `data/research/studies/evidence/<sha256>.json`, with `studies.evidence_by_digest` and `studies.verify_verdict` verifying all 64 recorded digests of a robustness verdict unchanged. On `/panel/`, `GET /api/panel/studies` lists verified traced runs matching the product's current panel and `GET /api/panel/trace` serves out-of-sample scorable rule decisions (those whose horizon stays within one contract and known coverage: hollow triangles declined, solid traded, stop/target boxes), forecast vs realized panes for bracket and volatility runs, and the one-position ledger equity pane. A browser test (`panel-study.mjs`) drives the flow in Chromium and a regression test verifies the 64-run failed verdict across an interrupted and retried trace rewrite. The plan was:

A study run stores a trace beside its summary: for each decision, the row, the rule's side, the model's forecast, the cost, whether the policy took the trade, and the result with its exit row.

- Markers show the rule's decisions, hollow where the model declined and solid where the policy traded, with the stop and target drawn as the simulator's trades are now.
- The bracket forecast and the volatility forecast are panes, each beside what happened. Only out-of-sample forecasts are drawn: a test year's values come from the model trained on earlier years.
- The one-position ledger gets the equity pane.

Storing a trace changes `studies.py`, which changes the identity of every study that hashes it, including screens and bracket runs. The 64 runs behind the [robustness verdict](research-loop.md#robustness-check-of-the-nq-rule) stay on disk as its evidence, named with their digests, and its failed state stands; a new lookup would not find them. A stored summary can also be rewritten in place under the same study ID, so step 4 must keep published evidence retrievable by its recorded digests. Traces get their own version tied to a run and its summary digest, and a run refitted to get a trace is shown as that new run. Step 4 adds a test that publishes a failure, interrupts a trace, retries it, and then reads all 64 original summaries against their digests with the failed verdict unchanged.

### 5. Rule registry and combinations

**Built, not run.** The registry is `rules.py`, read by the inventory page, and the `combine` study searches its sixteen switched-on side rules (696 combinations, 1,256 with votes) on the walk-forward test years 2015 to 2022, against a noise band of sides flipped on whole dates. Paul chose those rules and years on December 4, 2026, and asked for the study to be documented and left unrun. The model filter on combinations and a display of a run's counts and band on the inventory page are not built. The [rules guide](rules.md) explains the registry, its switches and how to run a comparison. The plan was:

One module names every rule with its inputs, its side, its filters, its exit, its layer and a state of `on` or `off`. The existing rules become entries: the trend rule, the model filter, the simulator's price, RSI and volume switches, the structure vetoes and the continuous switches. The failed NQ rule is an entry that is `off`.

A `combine` study evaluates named combinations within one layer on identical declared eligible rows: all of several filters, a vote of several sides, each with and without a model filter. Every combination ever run is stored and counted. The dashboard lists them with the count and with a noise band: the distribution, over many draws, of the best result that the same search over rules with shuffled sides would have produced, with shuffles that keep whole dates together. A combination is a lead only when it clears a declared quantile of that band and its own declared screen, and it still needs a robustness check before it is frozen. Missing evidence, a failed check and a new declared subject stay distinct, so a retry can finish an incomplete check without reopening a completed failure.

### 6. Three timeframes beyond GC 2021

The engine's per-second structure is published in full for GC 2021 only. Two routes extend it:

- **Certified rollout** of the delivery features, one product-period at a time, under the [rollout gates](plan.md#before-expanding-to-the-full-archive). Slow by design.
- **Exploration-grade pivots in the panel.** **Built**, as described in the [research guide](research-loop.md#pivot-structure) and drawn in the panel explorer. Close-confirmed pivots of price and RSI on minute-based frames such as 15 minutes, one hour and four hours, giving a price trend, an RSI trend, their agreement and a breach flag per frame for six products and 12.5 years. A GC rebuild took 78 seconds and 4.4 GB of memory. The one-hour frame steps by one minute, as the engine's slow frame does. The engine's fast and middle frames step by seconds and are not reproduced.

The second route comes first. It puts the project's central idea, pivot structure across timeframes, through the screen and the models for the first time, and the ladders of step 2 then show real structure states.

## Order

Steps 1 and 2 came first and are built: they add no research risk and make everything that exists visible. Step 6's panel pivots followed, then step 3, step 5 and step 4.

## Decisions

In December 2026 Paul accepted the recommended answers to the two open questions:

1. Step 3 reads 2010 to 2018 as play years and 2019 to 2022 only as a separate, logged check.
2. Minute frames are enough to judge an idea for now, so the certified per-second rollout beyond GC waits for a candidate.
