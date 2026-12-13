# Selected-contract decisions for GC 2021

> Archived GC three-frame decision view and sidecars. See the [one-second decision guide](../one-second-decisions.md) for the current workflow.

From the primary checkout, run the annual [session benchmark](gc-calendar-benchmark.md) once, then build its decision view.

```sh
uv run research decision-view data/research/gc-history-v4/GC-2021 data/research/decision-views
```

The command verifies the front-selection table, native mapping source and each partition it reads. It compares the joined values, status and source timestamps at every selected second against an incremental replay. It publishes the daily files and manifest together under `GC-2021-decisions/`. Repeating the build verifies the existing manifest and file hashes.

## Reading a decision

Each trade date has a NumPy `.npz` file with one row per completed scheduled-open second. The manifest identifies the date's selected delivery, raw symbol, opening instrument ID and selection reason. A roll marks the first row of the new delivery. The first selection initializes the delivery. An abstention preserves the clock, marks every row ineligible and gives every window GAP status.

| Field | Meaning |
| --- | --- |
| `end_ns`, `slot_ordinal` | UTC nanoseconds at the end of the second and its one-based scheduled ordinal. The benchmark assumes zero delivery latency. |
| `instrument_id`, `observed`, `close` | Dated instrument ID, presence of a native print in the second, and its raw fixed-point close. Read the close only when observed. An unavailable ID is −1. |
| `1m@1s`, `10m@10s`, `1h@1m` | Six integer columns in order of open, high, low, close, volume and status. Status codes are 0 valid, 1 empty, 2 gap and 3 warm-up. Price fields are usable only on valid windows. |
| `<frame>_end_ns` | End of the latest emitted window for that timeframe. Before its first emission, or during an abstention, this is −1. The timestamp can precede a closure. |
| `coverage_known`, `eligible`, `roll` | In order, these indicate a mapped selection with available UTC-day coverage, known coverage with three valid windows, and the first second of a delivery change. |

At a roll, the opening decision reads up to 3,600 preceding scheduled seconds from the incoming delivery's own reconciled partitions. This also recovers the most recent completed slow window before a scheduled closure. A missing preceding partition restarts warm-up. A missing selected partition stops publication until its absence can be classified. Retrospective date-level vendor conditions enter the coverage and window status fields and the front table's prior-coverage veto. Use `coverage_known`, `eligible` and window status to screen research rows and keep them outside model inputs. Real-time outage detection and feed latency still require separate evidence.

## Checking outcome eligibility

Each `.horizons.npy` file aligns with the corresponding decision rows. Columns represent 300, 900, 3,600 and 14,400 scheduled-open seconds ahead. Scheduled time pauses during market closures. `SESSION_CHANGE` refers to exchange trade dates. A halt inside a single holiday trade date can extend elapsed wall time without setting this bit.

| Bit | Meaning |
| ---: | --- |
| 1 | The exact target falls beyond the benchmark. |
| 2 | At least one slot from origin through target lacks a selected delivery. |
| 4 | A delivery change occurs after the origin and at or before the target. |
| 8 | At least one selected slot in the interval lacks known coverage. |
| 16 | The origin, or the target when present, lacks a native print. |
| 32 | The interval crosses a trade date after the origin. |

The manifest's `same_session_observed_pairs` counts rows with a zero mask for each horizon. Intersect that mask with the decision's `eligible` flag to count pairs with three usable input windows. An eligible decision can occur during a quiet second if its windows contain earlier trades. Requiring observed closes at both endpoints selects a more actively traded sample. Any comparison of targets or features must account for that selection. Keep these outcome files outside model inputs.

## Same-phase indicators

Build the version 1 indicator files next to the verified decision view.

```sh
uv run research indicator-view data/research/gc-history-v4/GC-2021 data/research/decision-views/GC-2021-decisions data/research/decision-views
```

Each daily file in `GC-2021-indicators-v1` uses the decision file's row order, selected delivery and per-frame emission timestamps. Each timeframe contains three float64 columns: RSI(14), ATR(14) in quoted price units, and the same-phase close change divided by the larger of raw ATR and one product tick. Only RSI and the normalized change are model inputs. The manifest records their units, column order, floor, period and input manifest hashes. The sidecar's `eligible` requires base eligibility and finite indicators on all three frames.

Each of the 60 phases advances once per non-overlapping window on its delivery, including before selection. ATR seeds from 14 consecutive valid ranges (the first uses high minus low). RSI needs 15 valid closes for 14 changes, with a flat sequence scoring 50. Both then use Wilder smoothing. An empty, degraded or warm-up window clears that phase and publishes missing values. A missing delivery partition clears all its state. Scheduled closures preserve state. At each decision second a slower timeframe retains its latest completed emission, including a missing value until another emission arrives. An abstention publishes missing values while available deliveries continue warming.

## Close-confirmed pivots

```sh
uv run research pivot-view data/research/gc-history-v4/GC-2021 data/research/decision-views
```

Version 1 publishes a file for each **observed outright and trade date**, including deliveries outside the verified front-selection set. The manifest links the native partition manifest and records the selected delivery or abstention for each date. Every timeframe consumes only completed steps. Price observes the last close in a step with a print. A single chronological RSI series takes the mean of the latest 60 phase emissions, rounded individually to millionths of an RSI point. Its own same-phase Wilder ATR(14) uses 60-step ranges of that mean and the preceding same-phase close.

The first strict extreme wins ties. A later close confirms a reversal at or beyond the threshold frozen at the extreme. The threshold uses the previous completed step's ATR floored at one tick for price or 0.25 points for RSI. Invalid windows or unavailable scale clear the affected stream. A scheduled closure carries state and an absent contract-session restarts it. Before freezing a threshold, a Wilder ATR within 14 floating-point spacings of an integer calculation unit snaps to that integer to reduce roundoff around exact reversals. Price uses DBN fixed-point units and RSI uses sums of 60 millionth-point observations internally. These defaults define one engineering baseline.

A daily NPZ holds twelve chronological arrays named `<frame>.<price|rsi>_<high|low>`. Each has an opening snapshot, then changes only at confirmations or resets. To snapshot a side at each decision second, pass its timeline and the decision file's `end_ns` to `strategy_core.native_pivots.asof`. Use the selected contract's file; an abstention has no selected pivot state. Join only within the file's trade date. Opening rows may carry earlier confirmations. When an opening row and an update share a timestamp the update wins.

`extreme_ns` and `confirmed_ns` are completed-step timestamps in UTC nanoseconds. A missing pivot has −1 for both. `level` and `threshold` use fixed-point DBN price units or RSI points. `classification` compares the confirmed level with the preceding same-side level in the segment (+1 higher, −1 lower, 0 equal, 2 unavailable). Thresholds, levels and timestamps are audit fields. Only values already confirmed as of the decision may enter downstream structure features.
