# Research charts

Reusable React components, independent of application state and storage.

`TimeChart` is a canvas chart with stacked panes on a trading-time axis (`TradingAxis`): scheduled spans sit side by side and closures take no room. A pane holds layers of candles, lines, stepped levels, bars, strip rows, bands, boxes, segments, markers and horizontal lines, and the chart draws vertical lines across every pane. It owns panning, zooming, range selection, pane resizing, the crosshair and hit-testing, and reports the view and the bucket under the cursor. It has no dependency besides React.

`PriceChart` and `LineChart` wrap Lightweight Charts for a single window of candles or one series. `chartConfig` provides their UTC formatting. Retain TradingView attribution and the library's NOTICE.

Keep trading calculations in Python.
