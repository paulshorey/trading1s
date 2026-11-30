# Status

Updated November 28, 2026. Read [AGENTS.md](../../AGENTS.md) first: the goal, the six-step
process, and the rules. This page says where the work stands, what is next, and how to work
here. Rewrite it at the end of each session; it is not a history.

| To know                                                  | Read                                                                                                         |
| -------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| The plan, the decisions in force, how a result is judged | [roadmap.md](roadmap.md)                                                                                     |
| What every experiment found                              | [results.md](results.md)                                                                                     |
| What was built and when                                  | [build-log.md](build-log.md)                                                                                 |
| The data files and how they become stored rows           | [ingestion.md](ingestion.md)                                                                                 |
| Stages, tiers, units, warm-up                            | [feature-pipeline.md](feature-pipeline.md)                                                                   |
| Swings and structure                                     | [pivot-structure-design.md](pivot-structure-design.md), [series-structure-spec.md](series-structure-spec.md) |
| The engine, timing, simulated orders                     | [engine.md](engine.md)                                                                                       |
| The decision model                                       | [yardstick-spec.md](yardstick-spec.md)                                                                       |

## Where the work stands

**Every step of the process has code that runs end to end.** Base rows, windows and
indicators on three timeframes, rule-based swings of price, RSI, and CVD, an engine that
takes a decision every second, and a first decision model fitted walk-forward and replayed
in that engine ([state of each step](roadmap.md#the-process-and-where-it-stands)).

**No edge has been found.** The model has no skill over the hours a trade lasts, and its
calibrated forecast is flat, so it opens no position. It finds a small predictability one
minute ahead. The swings of RSI and of CVD added nothing detectable
([results](results.md)). Staying flat is the rule to beat.

**The evidence is thin.** One year of two products that move together gives 86 test dates;
a difference between two forecasts is known to about ±0.05 of rank correlation. Paul's
decision of November 27: no more years are bought; the model is trained on many products
over the free year, and the clock becomes an input
([decisions 13, 42, 43](roadmap.md#decisions)).

## Next

The [working plan](plan.md) lists the steps in order, each written to be handed to an
agent. It was rewritten on November 28 after a review. Paul confirmed its direction the
same day: bars are valid data, and only Paul downloads
([decisions 44 and 45](roadmap.md#decisions)). Its periods and gates are still proposed
([open decisions](plan.md#open-decisions)).

- **First:** Paul downloads a pilot month of GC minute bars, an agent checks it against
  the stored rows, then Paul downloads the minutes of 24 products
  ([step 0.1](plan.md#phase-0-this-week)). The screen
  ([step 2.0](plan.md#phase-2-which-markets-and-rules-with-a-known-cause)) then says, from
  2010 to 2022 alone, how much cost each market can bear, before anything is bought.
- **Research only.** Trading with money is a separate decision of Paul's; the holdout can
  reject a candidate ([gate 3](plan.md#the-gates)).
- **Bars from 2010 are quoted at no cost, and the free year of ticks is a moving window**
  ([what the review found](plan.md#what-the-review-found)). The plan asks the slow
  question, direction over hours, on sixteen years of bars, and keeps the year of ticks
  for costs, fills, and the entry.
- **Nothing is running.** The model with and without the dated market clocks (run 15)
  stopped with an error after 95 minutes and has no result
  ([step 0.4](plan.md#phase-0-this-week)).
- **A tick date not fetched ages out** of the free window. Whether to fetch more products
  now, to keep their months from before the holdout, is
  [open decision 9](plan.md#open-decisions).

## Open questions for Paul

The decisions that shape the plan are listed in it, each with a recommendation
([open decisions](plan.md#open-decisions)). Older questions still open:

1. **Session quality.** A flagged session is ineligible for entries (decision 23); whether
   its rows also stay out of indicator history is open.
2. **The live contract** (full-size or micro), which sets the cost model. Until it is
   chosen, results are reported at both.
3. **The largest loss from a peak** that would make a policy unacceptable. The daily limit
   is a percentage (decision 36); a drawdown limit is not set.

## Open items

Smaller than a build-order item, or waiting for one.

- **The current pullback over the frozen threshold** as its own feature beside `progress`
  (the deepest pullback). It needs the swing stages rebuilt; do it with the comparison codes.
- **The horizon map with all 1,458 features** was not rerun: it takes over two hours. Run
  `uv run research yardstick GC SI` from a terminal.
- **The sliding-clock control:** the same policy deciding at minute ends and at every
  second, with the first policy that is not flat.
- **The candidate summary assumes market entries** (`service.backtest`); it is not a
  passive strategy's execution. Use the limit path, or label the summary.
- **Floor the daily ATR at the spread** (`day_range_ratio`, `day_high_dist`,
  `day_low_dist` in `vol_*`). No row is affected today; make it with the next rebuild.
- **Runs and trades in PostgreSQL:** backtest runs are still `data/runs/*.json`; the UI
  reads those.
- **A data audit command:** the checks made by hand on new files (decode, record types,
  receive order, tick sizes, crossed books, flags) as one command, before more products.
- **Contract definitions** are not downloaded (free; the job needs the account owner).
- **Backtests recompute their warm-up** from the files instead of reading stored rows:
  about a third of a year-long run.
- **Return the database's dead space:** 375 GB on disk after rebuilds; `VACUUM FULL` one
  partition at a time.
- **CI:** the GitHub Actions warn about Node 20.
- **Later:** paper sessions on the live feed, restart from checkpoints, a broker adapter.

## How to work here

- **Decisions.** Paul decides fundamental choices and wants them explained in plain words
  first. Derived technical details are decided and reported, not asked.
- **Paul's view of price data:** windows, not candles. The high and low path matters; open,
  close, and wick shapes are not signals.
- **Experiments.** Write the question, the rows, the baseline, and the rule for success into
  a spec before the run. Record every variant in [results.md](results.md), successful or
  not, with the number of independent trade dates it rests on.
- **Stored rows equal live rows.** A backtest warms each contract for the stored lead and
  computes exactly the stored rows. `research verify` checks whole-session against
  second-by-second.
- **A stage's source files are its identity.** Editing a file in a stage's `MODULES`, even
  a comment, makes that stage and every stage reading it stale, and stale stages need a
  rebuild. Run `uv run research ingest plan GC SI` before merging such an edit.
- **A variant's name never changes meaning.** A changed definition gets a new name; the old
  one is retired.
- **The database** is local and can be rebuilt from the files. Apply migrations and run
  ingest without asking; ask before dropping tables or deleting rows
  ([rules](../../AGENTS.md#local-database-agents-may-write-to-it)).
- **Real-data checks in a worktree** need the primary checkout's ignored `data/` folder.
- **Never print full process command lines on this Mac:** some carry secrets.

## Run it

```sh
pnpm deps:install && pnpm dev            # UI http://127.0.0.1:4400
uv run research catalog --verify         # DBN files against their checksums
uv run research db migrate               # schema migrations
uv run research ingest plan GC SI        # what would be stored; then: run GC SI, status
uv run research backtest apps/backtest-runner/examples/gc.json
uv run research verify apps/backtest-runner/examples/gc-day.json
uv run research yardstick GC SI          # dataset, walk-forward fit, report (about an hour)
pnpm lint && pnpm test:fast && pnpm build   # pnpm test runs the slow tests too
```

Ingestion, its failures, and adding files: [ingestion.md](ingestion.md).

## This machine

- **Data:** one year of MBP-1 in `data/databento/mbp-1/`, 185 GB, gitignored: GC and SI
  (2025-11-09 to 2026-11-05, 27 GB, stored), and ES, NQ, YM, RTY, and PL (downloaded, not
  stored).
- **Database:** PostgreSQL 18 (Homebrew), database `trading`, 375 GB; migrations to `0017`;
  `ingest plan GC SI` reports every contract `current`.
- **Baseline:** `~/tmp_trading/fingerprint-series.txt` has 1,020 lines. A rebuild by the
  same code must reproduce it.
- **Model runs:** `research.run`; the latest finished yardstick run is 13 (14 and 15 did
  not finish). Models and each row's
  forecasts are in `data/models/yardstick/run-<n>/`.
- **Services:** UI on 4400 and API on 4401 under `~/git/local-dev`.
- `DATABENTO_API_KEY` is exported by `~/.secrets.sh`; the code does not use it yet.

## Setting up another machine

Nothing in the database is copied: every row is rebuilt from the files.

1. **Copy** the repository folders under `~/git`, `data/databento/` (keep each job folder
   unchanged), the shared agent configuration, and the baseline at
   `~/tmp_trading/fingerprint-series.txt`.
2. **Install** PostgreSQL 18, uv, and pnpm; `pnpm deps:install`; apply the bulk-load server
   settings ([storage](../../lib/db-research/README.md#local-setup)).
3. **Build:**

   ```sh
   psql -d postgres -c "CREATE ROLE trading LOGIN CREATEDB"
   psql -d postgres -c "CREATE DATABASE trading OWNER trading"
   uv run research catalog --verify
   uv run research db migrate
   uv run research db register
   mkdir -p "$HOME/tmp_trading"
   trading_ingest_output=$(mktemp -d "$HOME/tmp_trading/ingest.XXXXXX") &&
     caffeinate -i uv run research ingest run GC SI 2> "$trading_ingest_output/ingest.log"
   uv run research ingest plan GC SI     # every contract `current`
   ```

4. **Compare with the baseline** in the same shell as the ingest command.

   ```sh
   scripts/db-fingerprint.sh > "${trading_ingest_output:?Run step 3 in this shell}/fingerprint.txt" &&
     diff "$HOME/tmp_trading/fingerprint-series.txt" "$trading_ingest_output/fingerprint.txt"
   ```

   Row counts and integer columns must match. If a float column differs, find out by how
   much before going on.

5. **Check:** `pnpm lint && pnpm test && pnpm build` and `research verify`.
