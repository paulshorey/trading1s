# trading1s

Futures trend-following research using Databento OHLCV-1s. The local archive holds 15 parent products requested from June 2010 through November 2026. Each second can contain bars for several distinct instruments. The research unit is a dated outright contract.

The first working stage inventories the archive and reads an individual contract's native bars. The planned model will estimate direction over minutes with longer-horizon outcomes for comparison. Price and RSI swing structure, volume participation and event timing are candidate inputs. The [GC 2021 structure benchmark](docs/project/structure-training.md) publishes verified per-second inputs to PostgreSQL and compares fixed portfolio policies.

## Run locally

Install Node 20+, pnpm 10.28.1 and uv. From the repository root:

```sh
pnpm deps:install
uv run research catalog --verify
uv run research audit-day GC GCQ0 2010-06-07
pnpm dev
```

`pnpm dev` (or `npm run dev`) starts only the web app on port 4400 and its read-only API on port 8001; Ctrl-C stops both. `pnpm start` builds the web bundle and serves it on the same ports beside the API. `dev:web` and `dev:api` start one of the two (`api` runs the API directly, as before). None of these builds datasets, runs a simulation or runs tests. Open the [historical signal explorer](http://localhost:4400/signals/), a full-window chart of price, RSI, confirmed structure, model inputs, calendar events and simulated trades across the three timeframes and the published history. Its [guide](apps/research-web/README.md#historical-signal-explorer) describes what is drawn, the sealed editions it reads and its API. The catalog and contract audit read files directly. No database setup is needed for either command. The test suite uses PostgreSQL 18.

Read the [archive layout](data/README.md), [current status](docs/project/status.md), [roadmap](docs/project/roadmap.md) and [ordered migration plan](docs/project/plan.md). The copied execution engine, migrations, models' training code and historical experiment reports are migration references. The public runner exposes only the available bar workflows.
