# Reading OHLCV-1s

Start with the [archive layout and commands](../../data/README.md). The public catalog describes one multi-year payload per job. Dates in the manifest filename describe the requested range. Each OHLCV record represents one instrument and one UTC second.

The diagnostic reader selects the instrument ID from the outright symbol's mapping valid on the UTC day, keeps all four fixed-point DBN prices and the reported volume, and checks increasing, second-aligned timestamps and OHLC relationships. The CLI reports the day's dataset condition alongside observed rows and volume. It does not certify completeness of a trading session.

Build verified native shards with [`uv run research reference-sessions`](archive/calendar-engine.md#source-partitions-step-1), then publish decisions with [`uv run research seconds`](one-second-decisions.md#build-and-inspect). The source shards preserve dated symbols, raw prices, coverage and the reference edition. The publisher resolves scheduled seconds and calculates features using each delivery’s own history.
