# Research web

Run `pnpm dev` at the workspace root. The local UI on port 4400 lists downloaded OHLCV-1s jobs from the runner API on port 8001. Requested intervals use UTC and an exclusive end. Dataset condition counts come from the vendor sidecars. The CLI's contract audit measures actual records for a given outright and date.

Run setup and the trade inspector return after bar-native execution and model provenance pass the [conversion gates](../../docs/project/plan.md).

## Historical signal explorer

Open [Signal explorer](http://localhost:4400/signals/) or follow its link in the catalog. This separate client entry advances conversion Step 6. Select a product, trade date and outright. The default opens the latest published GC session and its selected front when available. Sessions without a front allow inspection of an individual delivery.

Drag a time interval, scroll over a plot or use the range buttons. The API selects the finest native cadence with up to 1,600 emissions in the viewport. The 1h@1m overview allows up to 3,200 emissions so both segments of a grouped holiday session fit. At 10m@10s and 1m@1s the finer RSI panes appear alongside the slower ones. The previous range remains visible while a new request runs. RSI and structure use the last completed emission at each displayed decision time. All plots share the UTC axis and cursor. Unknown and warm-up values appear as gaps.

Price is expressed in ticks from the first coverage-known observed session close. The close can carry through known no-trade seconds in a segment. The hover readout distinguishes observed and carried prices. Price pivots and trend use the selected resolution. Each RSI pane uses its own confirmed structure. Trend follows the latest high and low classes. Marker levels are the detector's extreme levels, displayed at confirmation time.

The runner discovers sealed development editions under `data/research/delivery-features-*` and their matching native partitions under `gc-history-v4/GC-2021` or `dated-sessions-v5`. When editions overlap, the current builder's seal takes precedence. Other days remain available when their feature layout is compatible and their seal is unambiguous. Restart the API after publishing new editions. See the [feature build commands](../../docs/project/delivery-features.md). The server checks the seal, daily manifest and requested files, and reads at most one delivery and trade date per window. Compressed daily NPZ members are decoded on the server.

- `GET /api/signals/catalog` lists published products and trade dates.
- `GET /api/signals/session?product=GC&day=2021-11-23` lists the session bounds, outrights and front.
- `GET /api/signals/window?product=GC&day=2021-11-23&symbol=GCZ1&start=1637703601&end=1637704801` returns a half-open interval of UTC epoch seconds. Each point contains decision time, value, trend and age in seconds. Pivots contain confirmation time, extreme time, side and extreme level.

The archive's [range selector](../../archive/apps/view-next/lib/market-data/candles.ts) and [historical candle endpoint](../../archive/apps/view-next/app/api/v1/market-data/candles/route.ts) provide the original resolution-selection pattern.
