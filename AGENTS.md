# Trading1s research

Read [status](docs/project/status.md), the [roadmap](docs/project/roadmap.md) and the [ordered conversion plan](docs/project/plan.md). Name the step a task advances. Only Paul submits Databento downloads.

## Goal

Estimate futures direction from completed OHLCV-1s bars, price and RSI pivot structure, volume participation and calendar context. Test individual inputs and policy switches on the long history. Keep decisions, labels, simulation and data access separate.

## Source and feature rules

Keep the 15 parent products separate and resolve the outright by date. Use the manifest and embedded DBN metadata. Validate records and coverage before derived features or models. Preserve absent/degraded data, instrument identity, timestamps and source provenance. Never infer the aggressor, trade sequence, order book or a fill from an OHLC bar.

Compute bars at 1m@1s, 10m@10s and 1h@1m. A window covers 60 scheduled step rows ending at ordinal o. Phase is o modulo 60, the previous same-phase candle ends at o−60 and the previous step is o−1. Carry state across closures within one contract. Use only completed, available bars at each decision time. Test single-second and batch equivalence, early closes and roll boundaries.

Declare normalized model inputs with strategy_core.features.Unit. Test invariance to price and size scaling. Track tick-size floors and denominator behavior explicitly. Keep raw prices in data and execution. Measure RSI structure in its own units. Confirm pivots causally and keep confirmation time distinct from extreme time.

Each calendar event type reaches the model as the time since its previous occurrence and the time until its next scheduled one, with no tracking of when a schedule became public. An unscheduled event never supplies a countdown.

## Reference calendar

Take every session boundary, event time, contract expiry and tick size from the [reference calendar](docs/project/reference-calendar.md). Do not hard-code market hours or holiday lists, and do not add a fixed UTC offset: resolve local times through their zone.

- Read it with `strategy_core.reference_calendar` (`segments`, `occurrences`, `distances`, `category_distances`, `session_distances`, `contracts`) or the `market.calendar_*` tables in the `trading1s` database, choosing one edition per query. The guide has worked examples for Python, the CLI and SQL.
- The CSV files in `lib/strategy-core/src/strategy_core/reference/` are the source of truth. The database is a copy: never edit its rows.
- To change a time, edit the CSV or its script in `scripts/calendar/`, name the document in `sources.csv`, run `uv run research calendar check` and the calendar tests, and after the merge run `uv run research calendar load` from the primary checkout.
- A trade date is a clearing date and can hold several segments. A scheduled segment is not proof of bars.
- Only `scheduled` occurrences may feed a countdown. Record the edition with any dataset built from the calendar: `rc.edition()` from Python, or the one `edition` value used in every query from SQL.

## Research and storage

Follow the [evaluation rules](docs/project/roadmap.md#how-results-are-judged). The September 2026 holdout is reserved. Keep dated splits, purging, feature availability and provenance enforceable in code. Historical MBP results belong to the source project. Archived modules and migrations are references for conversion, and the active bar CLI exposes supported operations.

Keep calculations in Python in lib/strategy-core, file access and CLI/API in apps/backtest-runner, presentation in apps/research-web and reusable charts in lib/research-charts. Use @/ for same-app frontend imports and relative imports inside libraries. Database changes use new numbered files in lib/db-research/migrations. Target trading1s through TRADING1S_DATABASE_URL. Ask before destructive database operations. Keep credentials, raw data, generated sets and model artifacts out of git.

For native SQL training features and RSI policy experiments, use the [structure guide](docs/project/structure-training.md). Pin the dataset ID and preserve the separate current breach and persistent invalidation fields.

## Workspace

Use a new branch in a task worktree for every change. Open a ready PR with the context, checks and remaining work. Report errors and relevant evidence with private data redacted.

## Working conventions

Use pnpm for JavaScript and uv for Python (3.13, `.python-version`); install both at
the workspace root with `pnpm deps:install`. Run Python tools with `uv run`, for
example `uv run research audit-day GC GCQ0 2010-06-07`. Do not install dependencies inside build,
test, dev, or start scripts (they use `uv run --no-sync`).

For code changes, run `pnpm lint`, `pnpm test`, and `pnpm build`. For documentation
changes, check accuracy and links; they need no test run. Keep documentation short, avoid duplicated
instructions, and distinguish implemented behavior from planned capabilities.

Keep temporary Trading logs, redirected command output, fingerprints, and review notes in
`~/tmp_trading/`. Create it with `mkdir -p "$HOME/tmp_trading"` before redirecting output.
Use a distinct name or subdirectory for each run so concurrent work does not overwrite evidence.
For artifacts moved from the home directory, older notes may still show the original `~/` paths.

**The PR check on GitHub is deliberately small**: lint, `pnpm test:fast` (every test not
marked `slow`, with one short whole-session against second-by-second replay), and the
build. The slow tests, which replay long sessions second by second and rebuild a test
database, run on the developer's machine, which is faster and holds the market data. So
before a PR that changes Python code is marked ready, the agent responsible for it runs
`pnpm test` (everything) on that machine, and when the engine, a stage, or execution changed
verify bulk and incremental replay against the same source fixture. The public bar replay
command returns when the new engine boundary passes the gates in the working plan.
Write on the PR the commit tested, the counts passed and skipped, and why anything was
skipped; a later push needs the run again unless it changed only documentation. A PR that
changes only documentation or comments needs neither. Mark a new test `@pytest.mark.slow`
when it takes more than about ten seconds. To run the whole suite on GitHub, select
`full` under the workflow's **Run workflow** option.

The two Python test suites take about 25 minutes each: run them in the background with
their output in a file, and never piped through `tail`, which shows nothing until the end.
Do not edit Python source while a Python test suite or research job is running. Workers
can import the code again and research runs can check their starting source hash.
Documentation can be edited meanwhile.
