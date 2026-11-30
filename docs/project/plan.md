# The working plan

Rewritten November 28, 2026, after a review of the plan of November 27 (many products on
one year). This is the list of work in order. Each step is written so that it can be given
to an agent on its own: what it is for, what to read, what to do, when it is done, and what
it must not do. The [roadmap](roadmap.md) holds the goal, the decisions in force, and how a
result is judged; [status](status.md) says where the work stands today;
[results](results.md) records what each experiment found.

**Status of this page:** the direction is confirmed (Paul, November 28: bars are valid
data, and only Paul downloads). The periods, the gates, and the other
[open decisions](#open-decisions) are still proposed; steps marked _needs Paul_ wait.
This plan is research. Trading with money is a separate decision of Paul's and nothing
here authorizes it.

## What the review found

Checked on November 28, 2026. The scripts and their output are in
`~/tmp_trading/plan-review/`.

1. **Sixteen years of bars are quoted at no cost.** Databento's cost endpoint, asked with
   this account's key, quotes $0.00 for one-second, one-minute, hourly, and daily bars of
   every CME product from June 6, 2010 to today. For 24 products that is 24 GB of
   one-minute bars and 131 GB of one-second bars before compression. Contract definitions
   and daily statistics (settlements, open interest), for futures and for options on them,
   are quoted at $0 as well. Ticks are not: the fifteen years before the free window are
   $2,377 of MBP-1 for ES alone and $23,367 for 24 products; trades are $1,935 and $11,486.
   A quote is not a bill: step 0.1 confirms it with one small download.
2. **The free year of ticks is a moving window.** Today it starts on November 27, 2025. ES
   from November 8 to 27, 2025, free when it was downloaded, is now quoted at $23.45. A
   date not fetched ages out. For a product not yet here, every day waited is a day fewer
   of ticks from before the holdout, the months a candidate is replayed on: nine months
   today, none by September 2027 ([open decision 9](#open-decisions)).
3. **More products on the same dates add little evidence.** By the
   [table below](#what-the-products-are-worth-as-evidence), the seven products downloaded
   count as about two independent markets, against a little over one for GC and SI. The
   interval on the model's skill, ±0.075 today, would narrow to about ±0.06 with all seven
   and perhaps ±0.045 with twelve products of four kinds. The same two metals over the
   years of bars give about 2,500 test dates in place of 86, and about ±0.015. (Arithmetic
   from the square root of the number of independent dates, not a measurement.)
4. **The model has far more inputs than outcomes.** It reads 1,590 inputs. A bracket trade
   lasts a median of 3.6 hours, so a product gives a handful of independent outcomes a
   date: a few hundred in the four test months, for both metals together. No method learns
   a small effect from that, whatever the inputs.
5. **Nothing found so far needs ticks at the horizon traded.** At the bracket, no kind of
   input showed skill. Flow and the book showed some one to five minutes ahead and nothing
   after ([horizon map](results.md#is-anything-predictable-and-does-a-policy-earn-the-first-run)).
   About 1,140 of the 1,590 inputs need only price, volume, and the clock: the windows,
   the indicators, the swings and structure of price and of RSI. Flow, the book, and the
   swings of CVD need ticks.

So the question the project turns on (does the state of several timeframes say where price
goes over the next hours?) can be asked on sixteen years of many products, in several
kinds of year, for nothing. One year of ticks stays what it is good for: costs, fills, and
the timing of an entry, where a single day holds thousands of independent outcomes.

## The strategy in six lines

1. **Ask each question where its evidence is.** Direction over hours and days: on the
   years of bars. The timing of an entry, the spread, and fills: on the year of ticks.
   This is the project's own split, the slower timeframe for direction and the faster one
   for the entry, applied to the data.
2. **Rules with a known cause come first.** Before the model, a handful of published
   rules, each with a reason to exist, are measured after costs. A paper supplies a
   hypothesis, not a result: each rule has to earn here, under these hours, orders, and
   exits. One that does is the bar the model must clear; staying flat is too low a bar if
   a twenty-line rule earns.
3. **The decision model is trained on the long history**, with a few dozen inputs first
   and every input after. If it has no skill there, it has none, and it becomes what the
   evidence supports: a filter on the rules and a timer of entries.
4. **Hold out time.** Everything is chosen on bars to the end of 2022: the markets, the
   horizons, the rules, the costs assumed. The frozen list is confirmed once on 2023 to
   August 2026, replayed in the engine against the real books of the tick months, and
   then meets the holdout from September 1, 2026, which can reject it.
5. **The market is chosen on the free bars.** A [screen](#phase-2-which-markets-and-rules-with-a-known-cause)
   of every product says how much cost each market can bear at each horizon. Money is
   spent only at [gate 4](#the-gates), on the markets that passed.
6. **Trading is a separate decision.** Paper trading checks that live signals and orders
   match the replay. A candidate that passes every gate is put to Paul; it is not traded
   because it passed.

## What each kind of data is for

| Data                                                  | Span                              | Cost                 | What it answers                                                                                                                     |
| ----------------------------------------------------- | --------------------------------- | -------------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| One-minute and one-second bars                        | June 2010 to today, every product | $0 quoted            | Direction over hours and days: windows, indicators, swings and structure of price and RSI, the bracket label, every rule of Phase 2 |
| MBP-1 ticks                                           | The last twelve months, moving    | $0 inside the window | The spread, fills, flow, the book, CVD, the timing of an entry; replays against real books                                          |
| Definitions and daily statistics, futures and options | June 2010 to today                | $0 quoted            | Rolls, settlements, open interest; later, where option positions sit                                                                |

## What the products are worth as evidence

Five-minute returns during US hours on eight days across the year (measured November 27,
2026; a small sample, enough to rank):

|     |   ES |   NQ |   YM |  RTY |   GC |   SI |   PL |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| ES  | 1.00 | 0.94 | 0.83 | 0.83 | 0.49 | 0.45 | 0.45 |
| NQ  |      | 1.00 | 0.66 | 0.76 | 0.47 | 0.42 | 0.44 |
| YM  |      |      | 1.00 | 0.78 | 0.41 | 0.36 | 0.36 |
| RTY |      |      |      | 1.00 | 0.42 | 0.38 | 0.39 |
| GC  |      |      |      |      | 1.00 | 0.82 | 0.74 |
| SI  |      |      |      |      |      | 1.00 | 0.78 |

The number of independent markets among `n` products is `n²` over the sum of the whole
table: 1.6 for these seven by their correlations, 2.2 by the squares (which is nearer how
the errors of two forecasts move together), against 1.1 and 1.2 for GC and SI. Trade dates
stay the unit of evidence: every interval resamples whole dates, all products together.

## Steps

Machine time is on this Mac (10 cores, 64 GB, 2.2 TB free).

### Phase 0: this week

**0.1 Download the bars: a pilot, then the minutes.** _Paul only_
([decision 45](roadmap.md#decisions)).

- _For:_ everything in Phases 1 to 3. This is the one step that holds the rest up.
- _Do:_ all jobs are dataset `GLBX.MDP3`, parent symbology, DBN with zstd, as the tick
  jobs were. Quotes of November 28 are in `~/tmp_trading/plan-review/quote-2026-11-28.txt`.
  1. **The pilot:** `ohlcv-1m` and `definition` for `GC.FUT`, March 2026 (quoted $0; under
     0.03 GB). GC, because its minute rows from the ticks are already stored and checked;
     ES is on disk but not ingested. Confirm the usage page shows $0.
  2. **Wait for the pilot check** (step 1.1): the bars against our own minute rows.
  3. **The minutes:** `ohlcv-1m`, `definition`, and `statistics` for the 24 products (ES,
     NQ, YM, RTY, GC, SI, HG, PL, CL, NG, RB, HO, ZN, ZB, ZF, ZT, 6E, 6J, 6B, 6A, 6C, ZC,
     ZS, ZW, each as `ROOT.FUT`), June 6, 2010 to today, split by month. Quoted $0 for
     24, 48, and 41 GB before compression. Ask for the quote again on the day.
- _Not now:_ one-second bars (131 GB). They are asked for when the spec of step 3.1 or 3.2
  names them.
- _Done when:_ each job's folder is under `data/databento/<schema>/`, kept as delivered.
- If a job is refused for its size, split it by year.

**0.2 Ticks.** _Paul only._

- _Do:_ about once a month, the new days of the seven products already downloaded, with
  the settings they were made with: they then hold more than a year. Whether to fetch
  other products now is [open decision 9](#open-decisions).
- _Do not:_ ingest anything. Downloading holdout dates is not reading them.

**0.3 Measure what the yardstick can detect.**

- _For:_ thirteen runs have found nothing, and nothing has shown that the method would
  find a real effect. A measuring stick is tested on a known length first.
- _Read:_ [yardstick-spec.md](yardstick-spec.md), `yardstick.py`, `synthetic.py`.
- _Do:_ add to the latest dataset one made-up input whose rank correlation with the label
  is set by construction, at 0.02, 0.05, and 0.10, sharing its noise within a trade date as
  real inputs do. Run the yardstick on each (`--no-horizons`).
- _Done when:_ results.md says the smallest planted effect whose interval excludes zero,
  and whether the calibration slope rises for it.
- _Do not:_ change the yardstick. This measures it.

**0.4 The dated-clock run did not finish.** Run 15 stopped after 95 minutes with `window
shape cannot be larger than input array shape`, after the one-minute comparison was fitted
and before the coarse trees were (`~/tmp_trading/clock109.Y8F3pL/yardstick-current.log`).
Runs 14 and 15 have no result in `research.run`, and no process is running.

- _Do:_ rerun with the traceback kept, fix the cause, rerun, and record
  the result as [clock-spec.md](clock-spec.md) says. Expected: no detectable gain on two
  metals with the same hours.
- _Do not:_ let it hold anything else up.

### Phase 1: a path for bars

**1.1 Check the files, the pilot first.** The audit named in the earlier plan, for both
kinds of file.

- _The pilot check, before the 24 products are fetched:_ on GC, March 2026, Databento's
  minute bars against the stored `bar_1m` rows. A bar exists only for a minute with a
  trade, so each is placed on its scheduled slot and the empty slots are counted. Checked:
  the outright contract chosen each day against the stored front contract, the sessions
  covered, and open, high, low, close, and volume, minute by minute. Any difference is
  explained or the bulk request waits.
- _Do:_ one command, `research audit PRODUCT`. For ticks: full decode, record types,
  receive order, event-time inversions, tick size against the product table, trades
  outside the calendar, crossed books, Databento's flags, the most traded contract by day.
  For bars: the same tick size and calendar checks, and for the months that have both,
  each one-second bar against the bar built from the ticks.
- _Done when:_ a report per product is under `~/tmp_trading/`, and every difference is
  fixed or listed.

**1.2 Bars into the engine.** _After 0.1._

- _For:_ one definition of every window, indicator, and swing, on bars as on ticks.
- _Read:_ `pipeline.py`, `stage_bar_1s.py`, `stage_step_pivot.py`, `source.py`. Only
  `bar_1s` and the swing stages read the market records; every other stage reads rows.
- _Do:_ a source that turns each one-second bar into the engine's input: up to four prints
  (open, high, low, close, the high and low ordered by the bar's direction), with the size
  shared among them, no side, and no book. Features that need a side or a book are absent,
  and the list of them is written down. The spread that floors the ATR and the swing
  threshold comes from step 1.3. Decision rows go to dataset files, as the yardstick's do,
  not into PostgreSQL: sixteen years of every second do not fit, and nothing reads them.
  Start with the slow timeframe from one-minute bars, which is enough for the bracket
  label and the first rules.
- _Done when:_ on one month of GC, the price-only features computed from Databento's bars
  equal those computed from the ticks, exactly for the windows and within a stated
  tolerance for the swings; the time for one product-year is measured and written here.
- _Do not:_ change a stage. A stage edit makes stored rows stale.

**1.3 Costs for years without a book.**

- _Do:_ from the tick months before the holdout (to August 31, 2026), each product's
  spread in ticks by hour of the day and by volatility, and the share of marketable orders
  that paid more than one tick. For earlier years a trade pays that spread, and twice it
  under stress, with today's commission. A product with no ticks here has no measured
  spread: its cost is an assumption, marked as one, and shown at one, two, and three ticks.
- _Done when:_ the table is in [engine.md](engine.md), frozen before any rule is run, and
  a replay of those months priced by the table agrees with the same replay priced by the
  real books, within a stated margin.
- _Do not:_ read a tick from September 1, 2026 on.

**1.4 Freeze how a long-history result is judged.** _Needs Paul_
([open decision 3](#open-decisions)). Before any result is read.

- _Do:_ write the spec. Proposed: _found_ on June 2010 to December 2022, walked forward by
  year; _confirmed_ on January 2023 to August 2026; _holdout_ from September 1, 2026.
  Every choice is made on the _found_ period alone: which products go on (the screen),
  which horizons, which variants of a rule, which costs are assumed. Choosing a product
  with the later years in view would let those years pick the list, even if no rule were
  tuned on them. The list is then frozen and its candidates are read on the _confirmed_
  period together, once, every look counted. GC and SI from January to August 2026 are
  reported apart: thirteen model runs have read those months. The holdout stays out of
  the screen, the cost table, and every replay made while a candidate can still change.
  Intervals from resampled trade dates, all products of a date together (whole weeks for
  positions held across days). Reported pooled, by kind, by product, by side, and by third
  of the period. A result found among `k` variants is reported with `k`.
- _Done when:_ the spec is merged and `periods.py` enforces it for the bars path.

### Phase 2: which markets, and rules with a known cause

**2.0 The screen: how much cost each market can bear.** _After 0.1 and 1.4; needs only
the one-minute bars, of 2010 to 2022._ This answers "which contracts, or at least which
market" before anything is spent.

- _Do:_ for each of the 24 products and each year to 2022: the typical move over 5, 15,
  60, and 240 minutes and over a day, in ticks; the round trip assumed (spread and
  commission, at mini and at micro size), with "measured" or "assumed" beside it
  (step 1.3); the move over that cost; the share of the day with trading; how much of the
  day's range is one direction; and the correlation of its returns with every other
  product's. The ranking is made three times, with a spread of one, two, and three ticks
  where it is assumed.
- _Done when:_ this page holds the table and the shortlist, one or two products from each
  kind of market, with the products that leave it under a wider spread named. The list is
  frozen here; the rules and the model run on it.
- _Do not:_ read a bar after December 2022, choose a market from one year of it, or rank
  an unmeasured market above a measured one on an assumed spread alone.

**The rules.** One short spec each, frozen before its run, then measured on the _found_
period after the costs of step 1.3. They need one-minute bars only, and one bet lasts
minutes to days, so a run takes minutes, not hours. _After 1.2 (slow timeframe), 1.3, 1.4._

| Rule                                           | Why it might exist                                                                           | Source                                                                                                                                                                            |
| ---------------------------------------------- | -------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| The last half hour follows the rest of the day | Option dealers and leveraged funds hedge in the direction of the day's move before the close | Gao, Han, Li, Zhou (2018); [Baltussen, Da, Lammers, Martens (2021)](https://www3.nd.edu/~zda/intramom.pdf): over 60 futures, 1974 to 2020                                         |
| Leaving the usual range for the time of day    | A move beyond it marks an imbalance that tends to last to the close                          | [Zarattini, Aziz, Barbon (2024)](https://ideas.repec.org/p/chf/rpseri/rp2497.html): SPY, 2007 to 2024, a net Sharpe ratio of 1.33 reported; an independent replication found 0.49 |
| The trend of the last months continues         | Slow reaction to news; hedgers pay for protection                                            | Moskowitz, Ooi, Pedersen (2012). Held for days, so it is measured in the swing mode ([decision 40](roadmap.md#decisions))                                                         |
| The drift between the close and the next open  | Dealers work off overnight what they took at the close                                       | Boyarchenko, Larsen, Whelan (2023)                                                                                                                                                |
| Before and after scheduled news                | Uncertainty is resolved at the release                                                       | Lucca and Moench (2015); the release table of [decision 15](roadmap.md#decisions)                                                                                                 |

- _Done when:_ results.md holds each rule's net result by product, by side, and by third
  of the period, at base and doubled costs, with the count of variants tried and its
  break-even: the round trip a trade could pay, in ticks, before the rule earns nothing.
  That number is what the replay against real books (step 4.2) has to beat.
- _Do not:_ tune a rule's numbers on the _confirmed_ period, or add a rule without a cause
  written down first. Published effects fade: for stock anomalies, by more than half after
  publication (McLean and Pontiff, 2016).
- If all five fail, work on these five stops. The central signal, other inputs, and the
  decision model stay open questions (Phase 3).

### Phase 3: the central signal and the model, on the long history

**3.1 The rule itself.** _After 1.2 with one-second bars._ Both timeframes "reversed and
now continuing" opens a bracket trade in that direction; the mirror sells
([goal](../../AGENTS.md#goal)). Entering at a swing candidate lost about a spread on 87
dates; this asks it on about 4,000.

- _Done when:_ results.md holds the net result as in Phase 2, and the same with the gate
  of [decision 38](roadmap.md#decisions) alone.

**3.2 The decision model at the bracket horizon.**

- _Do:_ the yardstick's label and measures, on one row every fifteen minutes (neighbours
  share almost all of their label). First with a few dozen inputs chosen beforehand: each
  timeframe's trend and structure codes, `progress`, the session's move, the time, and the
  state of volatility. Then with every price-only input.
- _Done when:_ results.md holds the pooled skill with its interval (expected width about
  ±0.01), by kind, by product, by side, and by third of the period, and the policy beside
  the best rule of Phase 2 on the same dates.

**3.3 Do flow and the book add to it?** On the tick year only: the model of 3.2 with and
without the inputs that need ticks, by `yardstick.paired_difference`. The comparison codes
of price, RSI, and CVD ([decision 41](roadmap.md#decisions)) are judged the same way, the
RSI half on the long history.

**3.4 The model as a filter.** If 3.2 shows no skill: the model no longer chooses a
direction. It reads the same inputs and decides whether a rule's trade is taken and how
large, trained on that rule's own trades. How much a market will move is far easier to
forecast than which way, and the rules above earn on the days that move.

### Phase 4: what only ticks can answer

**4.1 The entry.** _Any time; needs no earlier phase._ Given a decision to be long within
the next few minutes, when and how to enter: cross now, rest at the bid, or wait.

- _Do:_ the book between trades (`book_1s`, step 1 of the process) and the flow inputs,
  judged by the price paid against crossing at once, in ticks a trade, with its interval.
  A day holds thousands of independent entries, so one year of two products is enough.
- _Done when:_ results.md holds the ticks saved under the base and the strict fill rule.

**4.2 Replay what passed, against real books.** Each candidate of Phases 2 and 3, in the
engine, on the tick months before the holdout, at base and stressed execution. Ingest the
products it trades first (step 1.1, then `research ingest`). Storing one-second values
only where they are read ([decision 25](roadmap.md#decisions)) is done when a third
product is ingested, not before.

### Phase 5: one portfolio, on paper

**5.1 One portfolio** across products and rules: one daily limit, risk as a share of the
account ([decision 36](roadmap.md#decisions)), sized so that each trade risks the same.

**5.2 Paper trading.** _May start when a candidate passes [gate 1](#the-gates)._ The live
MBP-1 feed into the same engine; each day replayed as a backtest to confirm identical
signals and orders. It tests the machinery, not the candidate.

**5.3 A broker adapter and one micro contract.** Not part of this plan's authority: built
and switched on only when Paul decides, after [gate 3](#the-gates).

## The gates

Written before the results exist. _Needs Paul_ ([open decision 4](#open-decisions)).

1. **A rule passes** when, on the _found_ period, its net result a trade date is above
   zero with its interval at base and at doubled costs, is positive in each third of the
   period, and does not come from one kind of market or one side; and then, read once, it
   is above zero with its interval on the _confirmed_ period.
2. **The model passes** when its skill at the bracket is above zero with its interval on
   the _found_ period's test years and on the _confirmed_ period, and its policy is not
   worse than the best passing rule on the same dates. If the interval includes zero at a
   width near ±0.01, forecasting direction hours ahead from the state of price is retired,
   and the model becomes the filter of step 3.4 and the entry of step 4.1.
3. **A candidate may be put to Paul for live trading** when all of these hold. Passing is
   permission to ask, not to trade.
   - It is positive in the engine against real books under stressed execution, on the
     tick months before the holdout.
   - **The holdout does not reject it.** The holdout is read once, when it holds at least
     60 trade dates on which the candidate traded, and not before: with fewer, there is
     too little to tell, and the candidate waits on paper. It _advances_ when its net
     result a trade date is above zero under stressed execution and the _confirmed_
     period's result lies inside the holdout's 95% interval. Anything else _rejects_ it:
     it is not traded, and it is not adjusted on the holdout. A changed rule is a new
     candidate and needs holdout months it has not seen.
   - Paper trading has reproduced its replay, signal for signal and order for order, for a
     month.
   - If it would trade a micro, the stressed replay has been run on that micro's own book.
4. **Ticks are bought** only if step 3.3 shows that flow or CVD adds skill at the horizon
   traded: then trades, not MBP-1, for the products traded.

## What waits from the plan of November 27

| Step then                                   | Now                                  | Why                                                           |
| ------------------------------------------- | ------------------------------------ | ------------------------------------------------------------- |
| A1, the audit command                       | Step 1.1                             | Kept, for bars as well                                        |
| A2, which product trains on which timeframe | Waits                                | Answered from bars, by product and year, when 3.2 needs it    |
| A3, one-second values stored sparsely       | With the third ingested product      | Nothing in Phases 0 to 3 writes to PostgreSQL                 |
| A4, three fits on one year                  | Replaced by 1.4                      | The kinds of market are still reported apart                  |
| B1 and C2, ingesting ten more products      | Waits for the screen and a candidate | About 2 TB at today's density, for a quarter off the interval |
| B3, between minute ends                     | Waits                                | It refines a forecast that is zero                            |
| D1, the book between trades                 | Step 4.1                             | Judged where it can matter                                    |
| D2, the comparison codes                    | Step 3.3                             | Judged on sixteen years, not 86 dates                         |
| D3, one portfolio                           | Step 5.1                             |                                                               |
| Buying five more years                      | [Gate 4](#the-gates)                 | Bars are free; ticks only if they are shown to matter         |

## Order and what can run together

```text
0.1 (Paul) ─┬─ 2.0, the screen (after 1.4)
            ├─ 1.1 ─┐
0.3, 0.4    │       ├─ 1.2 ─┬─ the rules ─ gate 1 ─┬─ 4.2 ─ 5.1 ─ gate 3 ─ Paul
            └─ 1.3 ─┤       └─ 3.1, 3.2 ─ gate 2 ──┘
              1.4 ──┘                     └─ 3.3, 3.4
4.1 any time on the stored GC and SI;  5.2 from gate 1;  0.2 monthly
```

Model runs and ingests are still one at a time.

## What to expect

Most of what is tested will fail; that is the usual outcome and the reason for the gates.
A good outcome is not one model with large skill. It is two to four rules or filtered
rules that each earn a little after costs, for reasons that are understood, on products
that do not move together, in one portfolio. That is a judgment, not a measurement.

## Open decisions

For Paul. Each has a recommendation.

1. **Bars as a second kind of market data.** Decided November 28: yes
   ([decision 44](roadmap.md#decisions)).
2. **The downloads.** Decided November 28: only Paul downloads
   ([decision 45](roadmap.md#decisions)).
3. **The periods:** found on 2010 to 2022, confirmed on 2023 to August 2026, holdout from
   September 2026. GC and SI from January to August 2026 have been read thirteen times, by
   a model that found nothing. Recommended as written.
4. **The gates,** above all what the holdout must show
   ([gate 3](#the-gates)): at least 60 traded dates before it is read; above zero under
   stress and consistent with the confirmed period to advance; anything else rejects.
   Recommended as written; the numbers are yours to set.
5. **May a rule that passes every gate be traded before the model exists?** Research on
   the rules does not depend on the answer, and nothing is traded until you say so.
   Recommended: decide when a candidate reaches gate 3, with its numbers in front of you.
6. **Positions held across days, measured from the start** on bars, where it costs
   nothing; intraday stays the default for anything live
   ([decisions 14 and 40](roadmap.md#decisions)). Recommended: yes. The cost of a trade
   against its move falls as the trade lengthens.
7. **The live contract.** Recommended: micros, judged on their own books
   ([gate 3](#the-gates)).
8. **The steps that wait** (the table above). Recommended as written.
9. **Fetch ticks for products not yet here, now?** A date not fetched ages out, and a
   candidate is replayed on ticks from before the holdout: for a product fetched today
   that is November 29, 2025 to August 2026, and a day less for every day waited. All are
   quoted $0. Recommended: one product of each kind not yet here, and two micros: CL
   (348 GB before compression), 6E (28), ZN (41), MES (182), MGC (66); about 150 GB on
   disk. MNQ (460) only if NQ reaches the shortlist. The other choice is to wait for the
   screen and accept a shorter replay for whatever it names.
