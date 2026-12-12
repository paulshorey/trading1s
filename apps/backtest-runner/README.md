# Research runner

The `research` command inventories the parent archive, builds verified per-delivery source shards and publishes a one-second decision dataset. The explorer and strategy commands use the same product and clearing-date partitions.

- Use `uv run research catalog --verify` and `uv run research audit-day` to check the [vendor archive](../../data/README.md).
- Use `uv run research reference-sessions` and the [historical activity audit](../../docs/project/contract-continuity.md#auditing-historical-session-boundaries-from-bars) to build and check dated source shards.
- Use `uv run research seconds` to publish decision rows, then `uv run research serve` for the local API. The [build and inspection guide](../../docs/project/one-second-decisions.md#build-and-inspect) has commands and query examples.
- Run `second-study`, `second-fit` and `second-replay` through `uv run research` with a [frozen strategy specification](../../docs/project/one-second-decisions.md#freeze-a-strategy).

Use the [GC source benchmark](../../docs/project/archive/gc-calendar-benchmark.md), [archived delivery features](../../docs/project/archive/delivery-features.md) and [minute-panel study recipes](../../docs/project/research-loop.md) to reproduce earlier results.
