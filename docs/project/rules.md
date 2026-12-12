# Rules, switches and the combine study

> Archived minute-panel rule registry and study recipes. See the [one-second decision guide](one-second-decisions.md) for the current workflow.

This guide covers step 5 of the [dashboard plan](archive/dashboard-plan.md#5-rule-registry-and-combinations). The registry and the `combine` study are built and tested on synthetic panels. **The study has not been run on the research panels.** Paul asked on December 4, 2026 for it to be documented and left ready, so no combination has a result yet.

## The registry

`apps/backtest-runner/src/backtest_runner/rules.py` lists every rule the project has tried or will search. The [inventory page](../../apps/research-web/README.md#inventory) and `GET /api/inventory` read it, so a change there shows on the page.

Each entry has:

| Field | Meaning |
| --- | --- |
| `id` | Stable name, used in combination names such as `all:mom_60+mom_240` |
| `layer` | `panel` for the research panel (six products, 2010 to 2022, no fills) or `engine` for the per-second engine replay (GC, assumed fills) |
| `kind` | `side` chooses long, short or none; `filter` removes trades of another rule; `policy` is a rule with a model filter |
| `switch` | `on`: the `combine` study searches it. `off`: it is listed and never run |
| `state` | What the research found: `candidate` (no result yet), `base` (feeds another rule), `passed` (met its declared screen), `unconfirmed` (passed a screen, then failed its robustness check), `lost` or `failed` (closed) |
| `inputs`, `form`, `centre` | For a panel side rule: the panel inputs it reads and how they give a side, below |
| `definition`, `results`, `guide`, `sample`, `note` | What the inventory page shows |

`rules.check` enforces these whenever the registry is read, by the study and by the inventory:

- each id is unique, and each switch and state is one of those above;
- only an open panel side rule with declared inputs can be `on`;
- a closed rule (`lost`, `failed`, `unconfirmed`) and every engine rule stay `off`.

The engine rules' own switches still live in their modules (`bar_simulator.VARIANTS`, `structure_policy.VARIANTS`, `continuous_policy.Switches`). The registry records them and their results. It does not run them.

### Side rules

Sixteen panel side rules are `on`, in the families Paul chose:

- momentum: 15 minutes, 1 hour, 4 hours and 23 hours;
- RSI against 50: 15 minutes and 1 hour;
- price pivot trend: 15 minutes, 1 hour and 4 hours;
- RSI pivot trend: 15 minutes, 1 hour and 4 hours;
- the half of the 4-hour range the close is in;
- the 1-hour and 4-hour structure steps;
- the mean 1-hour momentum of the product's peers.

`uv run research study combine ES --list` prints them with their inputs. The product argument is required by the command and not read.

A rule's side at a decision is +1, −1, 0, or missing when its required inputs are unknown. The `form` decides how its inputs give the side:

- `sign` takes the sign of one input less `centre`, such as `rsi_15` against 50.
- `agree` is +1 when every input is above `centre`, −1 when every input is below, and 0 otherwise. The structure steps use it: both the high and the low stepped up.
- `mean` averages the matching inputs that are known at that minute and takes the sign (missing only when none are known). `peer_*_mom_60` matches each peer's 60-minute momentum, so a product with fewer peers, or a minute when one peer is closed, still has a side.

### Managing rules

- **Switch a rule on or off:** set its `switch` in `rules.py`. The next `combine` run searches the new set. Its study ID changes, because `rules.py` is part of the run's identity, so earlier summaries stay as they were.
- **Search a hand-picked set for one run:** pass `--rules mom_60 pivot_60 ...`. The set must be switched-on rules: a rule that is off is refused until its switch is turned on. The order given does not matter, because rules are kept in registry order, so `all:mom_60+mom_240` has one name.
- **Add a side rule:** add a `side(...)` entry to `SIDES` with its inputs, form and definition. Check it with `--list`, and add a test if it uses a new form. Update [inventory.md](inventory.md) in the same PR.
- **Record a result or close a rule:** give the entry its outcome, for example

  ```python
  side(
      "pivot_60",
      "1-hour price pivot trend",
      "pivot",
      ["pivot_trend_60"],
      switch="off",
      state="failed",
      results=[["60 minutes", 0, "illustrative: mean (se) per trade"]],
      definition="Side of the one-hour frame's confirmed price pivot trend.",
  )
  ```

  A closed rule must be `off`, and `rules.check` refuses it otherwise. Retrying a closed rule needs a new declared subject, which is a new entry with a new id.
- **Record a lead:** a combination that becomes a lead is not switched on as a new rule. It goes to a declared robustness check, as below.

## The combine study

`backtest_runner/combine.py`. The declaration is in its docstring and stored with every summary. In short:

**Search.** Every switched-on rule alone, then every all-agree group of two and of three. Sixteen rules make 16 + 120 + 560 = 696 combinations. With `--votes`, every majority of three is added, for 1,256. An all-agree combination takes a side only where every rule agrees. A vote takes the side at least two of three choose.

**Rows and outcome.** Decisions are every 15 scheduled minutes in the walk-forward test years 2015 to 2022, the years of the `bracket` study, as Paul chose. Each side is exited by that study's bracket:

- stop 1 and target 2 in volatility units;
- held up to 60 minutes;
- entered at the next minute's open;
- less the round-trip base cost in the same units.

Each row's bracket is computed once for a long and once for a short. Every combination is then scored on the same eligible rows: those where every rule of the search is defined and both brackets have an outcome. Rules need no training, so the years before 2015 are not read. A product with no eligible row is reported under `excluded` with the rules it lacks, and `eligible` gives each product's rows for every declared test year (0 when empty). A panel whose manifest bounds do not span the full first through last test year, or that is missing any declared test year, is refused rather than scored for fewer dates than declared.

**Score.** The t statistic of a combination's mean net result per trade, with whole clearing dates as clusters, because decisions on one date overlap.

**Noise band.** The whole search is repeated (`draws`, 1,000 by default, at least 100) with every rule's side flipped on each date independently with probability one half, so about half the dates are flipped in each repetition. The same dates are flipped for every rule and product. A flipped long is scored as the short bracket's actual result, which need not be the negative of the long's. Each rule's frequency, the rules' correlations and the cost are kept, and only direction is made meaningless. The band is the distribution of each repetition's *best* score. Its threshold is the declared quantile, 0.95: the best score a search this large reaches by chance in one run of twenty.

**Too little evidence.** A run in which no combination has a score, or in which any repetition has none, stops with an error and stores nothing. It never records a negative screen or changes a rule's state.

**Lead.** A combination whose score clears the threshold *and* whose mean net result is more than two date-resampled standard errors above zero (with at least two trading dates and measurable date-to-date variance). In a `combine` summary, `leads` means only "cleared this exploration run's screen and noise band": any prior robustness verdict still governs promotion, and rerunning the search with the same ingredients enabled does not suppress a previously failed generated combination. A lead is not a result. It needs:

1. a robustness check declared before its runs are read, like the [NQ rule's](research-loop.md#robustness-check-of-the-nq-rule);
2. the model filter as its own declared run;
3. then the freeze and certification of [plan item 7](plan.md).

**Counting.** Every run appends its attempted and finitely scored combination names to `data/research/combinations.jsonl` and publishes its summary atomically under the same ledger lock, so an interrupted run is an attempt on record without corrupting any earlier summary, and overlapping runs never move published counts backward. Both the ledger return and the stored summary's `count` field report `runs`, `attempted` (combinations tried across all runs, including unscored combinations that never traded), `scored` (combinations with a finite score across all runs, or `null` if an older ledger entry omitted `scored`), `distinct` (different combinations ever tried) and `unreadable` (lines cut short by an interrupted append, each counted as a run of unknown combinations). Set any lead against those counts: the band covers one run's search, not every search made by hand afterwards.

**Not built.** The inventory page lists the rules and their switches but does not yet show a run's counts or band; read them from the summary. The model filter on combinations is not built either. Reusing `bracket_model` would mean generalizing its fixed trend side inside `studies.py`, and that file is part of every stored study's identity. That change is a deliberate decision for the PR that makes it. It would also run one walk-forward model per combination, which is slow at 696 combinations.

### Running a comparison

```sh
# What a run would search, without reading any panel or outcome.
uv run research study combine ES --list
uv run research study combine ES --list --votes
uv run research study combine ES --list --rules mom_60 mom_240 pivot_60

# The declared run on the six research products, stored under data/research/studies.
uv run research study combine ES NQ CL GC ZN 6E
# Options: --horizon 15|60|240, --rules ..., --votes, --draws N
```

A run reads the latest development panels, as the other studies do. Its runtime on the six panels has not been measured. Run it in the background with its output in a file under `~/tmp_trading/`.

Its summary is `data/research/studies/combine-<id>/summary.json`:

- `table` holds every combination, best score first, with trades, mean net result and score.
- `band` holds the threshold and the best-score quantiles.
- `detail` holds, for the best ten and for every combination that clears the band, the mean with its standard error by product and by every declared test year (`null` when a subgroup has no trades), and whether it passed its own screen.
- `leads` holds the combinations that cleared both.
- `count` holds the cumulative ledger counts at the time the summary was published.

The trend rule is `all:mom_60+mom_240` in the table. Its row is comparable with the `bracket` study's rule result at the same horizon and entry with level stops, but not equal to it, because the search scores only rows where every one of its rules is defined.

Results are exploration without fills. Report them per decision, with the counts above, and never as a tradable result.
