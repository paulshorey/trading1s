# Research web

Run `pnpm dev` or `npm run dev` at the workspace root to start this app and the API it reads; `pnpm start` serves a production build. The terminal prints the address of each page: the signal explorer, the [panel explorer](#panel-explorer) and the [inventory](#inventory). The catalog page at `/` lists downloaded OHLCV-1s jobs from the runner API on port 8001. Requested intervals use UTC and an exclusive end. Dataset condition counts come from the vendor sidecars. The CLI's contract audit measures actual records for a given outright and date.

Run setup and the trade inspector return after bar-native execution and model provenance pass the [conversion gates](../../docs/project/plan.md).

## Historical signal explorer

Open [Signal explorer](http://localhost:4400/signals/) or follow its link in the catalog. This separate client entry advances conversion Step 6. The chart fills the window. Controls, layer switches, the trade ledger, session details and help open as panels over it, and the address keeps the product, contract, range and selected run.

**Moving around.** Drag to pan, scroll to zoom at the cursor and hold Shift while dragging to zoom to a range. The range buttons, the trade-date field and the keyboard (listed under **?**) jump between sessions and trades. The time axis counts scheduled trading seconds, so closures take no room and one view can span any number of trade dates, including the whole published history. `Front` follows each session's selected front contract and marks every roll. Prices are each contract's own, with no back-adjustment. A named outright shows that delivery alone. A session without a selected front offers its outrights.

**What is drawn.** Candles aggregate native one-second bars into display buckets of 1 s to one trade date. A bucket without a print stays empty. Every other series is sampled at the bucket's final decision second with the decision view's as-of join, so each value is the one a model would have seen then. The buckets are a display of the archive and are never a model input. `Auto` picks the finest bucket that fits the window. A fixed bucket falls back to a coarser one when the loaded range would exceed 6,000 buckets.

- Price pane: confirmed pivots at their extreme with a dotted lead to the confirming close, the most recently confirmed high and low as stepped levels, trend shading for one timeframe with an amber latch for an invalidated trend, grey bands for unknown vendor coverage, session opens, rolls and reference-calendar events.
- RSI for each timeframe with its own pivots and levels, volume, and optional panes for close change, relative volume, pivot scale ratio, support distance, RSI change and raw ATR.
- Strip rows for the discrete inputs of each timeframe: price and RSI trend, their agreement, volume-confirmed direction, consolidation, opposing breach, latched invalidation and the eligibility flag.
- **Inputs** follows the cursor with every delivery feature, clock and decision-structure column at that second. Click a bar to pin one.
- **Trades** draws a published simulator ledger, on an outright only that outright's trades: the signal second, assumed entry and exit, stop and target boxes and the portfolio's cumulative net P&L. A row jumps to its trade.

Pivots and events are thinned when a range holds more than the window can show. The Layers panel says what was hidden. Decision structure and eligibility appear where a sealed structure dataset covers the session's front (GC 2021).

The runner discovers sealed development editions under `data/research/delivery-features-*`, their native partitions under `gc-history-v4/GC-2021` or `dated-sessions-v5`, structure datasets under `gc-structure`, and simulator runs holding a `summary.json` and `trades.jsonl`. When editions overlap, the current builder's seal takes precedence. Only trade dates before 2023 are served. Restart the API after publishing new editions or runs. See the [feature build commands](../../docs/project/delivery-features.md). Each file is checked against its sealed digest when first read and again if it changes on disk. The server keeps minute tables for recent sessions in memory and reads each front session once in the background, so the first whole-year view can take several seconds.

All ranges are UTC seconds. `symbol` is an outright or `front`.

- `GET /api/signals/catalog` lists published products and trade dates.
- `GET /api/signals/timeline?product=GC` lists every session's scheduled segments, outrights and front, with the feature, structure and clock columns and their units.
- `GET /api/signals/session?product=GC&day=2021-11-24` gives the front decision, each candidate's evidence and the session's own volumes.
- `GET /api/signals/window?product=GC&symbol=front&start=1637708400&end=1637791200&step=300` returns buckets whose final decision second lies in `(start, end]`, after both are widened to the bucket grid, as columns: OHLCV, coverage quality, clocks, each timeframe's features, trends, confirmed levels and emission age, decision structure where published, and pivot confirmations (or only their count beyond 1,500).
- `GET /api/signals/events?product=GC&start=…&end=…&limit=200` lists calendar occurrences before 2023, rarest event types first, and counts the types left out.
- `GET /api/signals/runs?product=GC` lists simulator runs with their portfolios and assumptions. A run that reaches 2023 reports totals and a span for its earlier trades only, and a run wholly after 2022 is not listed.
- `GET /api/signals/trades?run=…&variant=price` returns one portfolio's closed trades as columns.

## Panel explorer

Open [Panel explorer](http://localhost:4400/panel/). It draws the [research panel](../../docs/project/research-loop.md#the-research-panel) on the same chart: the front contract of ES, NQ, CL, GC, ZN and 6E at one minute and coarser, from June 2010 to December 2022 in one view. It advances step 2 of the dashboard plan. Like the panel itself, it is a view of exploration data without fills.

- **Inputs** (`I`) chooses up to 24 of the panel's 95 to 97 inputs. A sign (−1, 0 or +1) or a 0/1 flag, such as a pivot trend or a breach, is a colored row in a **Signals** strip; any other input is its own pane, drawn by the display form the server declares for it. A value is the one known at the bucket's last minute, which is the value a study reads there. As in the panel, which minutes count as unknown is decided in hindsight for a whole degraded day or silent segment. The address keeps the product, range, chosen inputs and outcomes.
- **Timeframe ladders** stack the sign of each lookback as colored rows: momentum over 5 minutes to 20 dates, RSI above or below 50 at 1, 15 and 60 minutes, the half of the 60-, 240- and 1,380-minute range the close is in, the trend of the 15-minute, one-hour and four-hour price pivots and RSI pivots, and whether a window's high and low both stepped up or down. Green is up, red is down and grey is neither. The server computes the signs from stored inputs.
- **Price pivots** (chosen under Inputs: none, 15 minutes, one hour or four hours, one hour by default) are drawn on price as in the signal explorer: a triangle at the extreme close, labelled HH, HL, LH or LL when no more than 120 are drawn, a dotted lead to the minute whose close confirmed it and a hollow circle there. The chart shows what was known at its right edge: a pivot confirmed after the last visible minute is not drawn. Above 600 in the loaded range, which reaches past the view, the page asks again for the settled view alone, and above 600 there only their count is shown. These are the panel's [pivots](../../docs/project/research-loop.md#pivot-structure), not the engine's.
- **Outcomes** are labels: what happened after the decision. They are listed apart, requested by name and drawn in amber, because nothing known at the decision time includes them.
- Candles use printed minutes only. Below a day, a bucket never joins two segments, so a closure cannot hide inside a candle. A day bucket is one whole clearing date and joins every segment that date holds. A bucket with no known minute has no volume, and a bucket that holds an unknown minute shows the volume of its known minutes. Prices are each contract's own, with rolls marked when the range holds sixteen or fewer.

The server reads the latest development panel of each product under `data/research/panel`, the panel a study would read, and refuses one whose manifest or any stored row leaves the development period. It uses memory-mapped columns, so a twelve-year daily view takes a few seconds the first time and a fraction of one after.

- `GET /api/panel/catalog` lists the products with a development panel.
- `GET /api/panel/timeline?product=NQ` lists every clearing date's scheduled segments, the inputs with unit, description, family and display form, the frames with stored pivots, the labels with their units, the rolls and the ladders. Its `revision` changes when the panel is rebuilt.
- `GET /api/panel/window?product=NQ&start=…&end=…&step=300&columns=mom_60,rsi_15&labels=fwd_60` returns buckets whose last minute ends in `(start, end]`, after both are widened to the bucket grid: OHLCV, coverage quality, the named inputs and labels, and the ladder signs. A day step widens the range to the clearing dates it touches and returns the bounds of what it read. Each answer carries the `revision` it was read from, and the page reloads the timeline when that differs from its own. The page sends its `revision`, and a rebuilt panel answers with the new one and no buckets.
- `GET /api/panel/pivots?product=NQ&frame=60&start=…&end=…&limit=400&revision=…` returns the price pivots of one frame known at `end`, those whose extreme ends after `start` and whose confirmation ends by `end`, as `[confirmed, extreme, side, price, class]`, or only their count above the limit (at most 600).
- `GET /api/panel/events?product=NQ&start=…&end=…&limit=200` lists calendar occurrences as the signal route does.

## Inventory

Open [Inventory](http://localhost:4400/inventory/). One page lists every panel input with its unit, description and, where a matching one is stored, its screen result, every rule tried with its result and state, the models, the engine's inputs and signals, and the labels. It advances step 1 of the dashboard plan. An input's name opens it in the panel explorer.

A screen cell is the rank correlation of the input with the move or the volatility over the next 5, 15, 60 and 240 minutes. An outlined cell passed the screen that was declared before it was read. The screen reads the inputs that all six panels share, so an input that only some products have has no cell. The page shows only a `screen` summary stored by the current code on the current panels of the six research products, and none until all six have a panel: after a panel or study change, run `uv run research study screen ES NQ CL GC ZN 6E --entry next_open` again (about half an hour).

`GET /api/inventory` returns the whole list. Panel names, units and descriptions come from the panel manifests, and engine names from `strategy_core`. The rules and models are a hand-kept record in `backtest_runner/inventory.py`, with the same results as the [written inventory](../../docs/project/inventory.md): add a rule to both, with the guide its result comes from, in the PR that tries it.

To run a second checkout beside the first, set other ports for both servers, for example `RESEARCH_WEB_PORT=4410 RESEARCH_API_PORT=8011 pnpm dev`.
