# Research runner

The `research` command inventories the parent archive, builds verified per-delivery source shards and publishes a one-second decision dataset. The explorer and strategy commands use the same product and clearing-date partitions.

- Use `research catalog --verify` and `research audit-day` to check the [vendor archive](../../data/README.md).
- Use `research reference-sessions` and the [historical activity audit](../../docs/project/contract-continuity.md#auditing-historical-session-boundaries-from-bars) to build and check dated source shards.
- Use `research seconds` to publish decision rows, then `research serve` for the local API. The [build and inspection guide](../../docs/project/one-second-decisions.md#build-and-inspect) has commands and query examples.
- Use `research second-study`, `second-fit` and `second-replay` with a [frozen strategy specification](../../docs/project/one-second-decisions.md#freeze-a-strategy).

Use the [GC source benchmark](../../docs/project/gc-calendar-benchmark.md), [archived delivery features](../../docs/project/delivery-features.md) and [minute-panel study recipes](../../docs/project/research-loop.md) to reproduce earlier results.
