# Research web

Run `pnpm dev` or `npm run dev` at the workspace root to start this app and the API it reads; `pnpm start` serves a production build. The terminal prints the chart's address. The catalog page at `/` lists downloaded OHLCV-1s jobs from the runner API on port 8001. Requested intervals use UTC and an exclusive end. Dataset condition counts come from the vendor sidecars. The CLI's contract audit measures actual records for a given outright and date.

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

To run a second checkout beside the first, set other ports for both servers, for example `RESEARCH_WEB_PORT=4410 RESEARCH_API_PORT=8011 pnpm dev`.
