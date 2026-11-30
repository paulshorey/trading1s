# Reading OHLCV-1s

Start with the [archive layout and commands](../../data/README.md). The public catalog describes one multi-year payload per job. Dates in the manifest filename describe the requested range. Each OHLCV record represents one instrument and one UTC second.

The diagnostic reader selects the instrument ID from the outright symbol's mapping valid on the UTC day, keeps all four fixed-point DBN prices and the reported volume, and checks increasing, second-aligned timestamps and OHLC relationships. The CLI reports the day's dataset condition alongside observed rows and volume. It does not certify completeness of a trading session.

The next ingest implementation will split parent files in a single streaming pass, preserve raw symbols, and build scheduled per-contract rows only after calendar and quality checks. Partition acceptance criteria and storage changes are in the [working plan](plan.md).
