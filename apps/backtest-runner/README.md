# Research runner

The public `research` command supports `catalog [--verify]`, `audit-day PRODUCT CONTRACT YYYY-MM-DD` and `serve`, plus the GC [session benchmark](../../docs/project/gc-calendar-benchmark.md), [decision and indicator views](../../docs/project/decision-view.md), and the [dated session and resumable feature commands](../../docs/project/delivery-features.md). See the [archive guide](../../data/README.md) for examples and the [conversion plan](../../docs/project/plan.md) for session ingestion, model training and policy replay. The legacy daily tick reader and execution modules remain covered by regression tests during conversion.

Use the [historical activity audit](../../docs/project/contract-continuity.md#auditing-historical-session-boundaries-from-bars) to inspect observed trading seconds and compare holiday and break boundaries with a dated calendar.

Run the [GC 2021 price, RSI and volume simulator](../../docs/project/gc-bar-simulator.md) with `uv run research simulate-gc-2021 data/research/gc-simulations`.
