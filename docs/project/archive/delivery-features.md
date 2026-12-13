# Native delivery features and bounded rollout

> Archived three-frame feature archive and bounded benchmarks. See the [one-second decision guide](../one-second-decisions.md) for the current workflow.

The feature archive computes Step 2 indicators and Step 3 structure on each outright, including contracts that never become the front. Each day records the separate front decision, its evidence, and a checkpoint for each continuing delivery. The model-facing reader returns a scheduled-second clock and 40 ordered, normalized columns. The source, schema, units, calendar, code and cost assumption are fingerprinted. Execution costs are unmodeled.

## Reproduce a bounded run

From the checkout containing the local archive, run the RTY launch fixture with:

```sh
uv run research session-edition docs/project/editions/rty-launch.json data/research/dated-sessions-v5
uv run research feature-view data/research/delivery-features-rty \
  data/research/dated-sessions-v5/RTY-2017-07-10_2017-07-11
```

The CLI returns the content-addressed dataset manifest. Load a date with `backtest_runner.feature_archive.dataset_day(Path(manifest), "2017-07-11")`. Pass `decisions=Path(decision_directory)` when pairing with a standalone decision/horizon view. The reader checks the source, selected delivery and both decision and horizon file hashes. Standalone views initialize the selector on their first date. An appended feature run can carry an incumbent into that date, so a standalone decision or label can be incompatible. A future multi-shard label builder must consume the sealed selection for the whole run.

To resume, repeat `feature-view OUTPUT SOURCE [SOURCE ...]` with all sources in chronological order, starting at the original first date. Use `--through YYYY-MM-DD` to stop after a session. The writer checks previous seals and daily file hashes, restores the last needed checkpoint and publishes complete days atomically. A continuation edition declares its predecessor's trade date and close. Its raw scan must find no observations in the intervening closure, and its first ordinal must follow the previous last ordinal. If a sealed file is damaged, restore a copy matching its recorded digest or rebuild from the original sources in a clean output directory. Use a new output directory after changing an input source or any builder module listed in the manifest. The hash covers each listed module's full contents.

## What each column measures

Each timeframe publishes Wilder RSI and the same-phase close change in one-tick-floored ATR units. Four structure columns classify each confirmed price and RSI high or low against its preceding same-side pivot as lower (−1), equal (0), or higher (+1). Undetermined classes are missing. A confirmation first becomes visible at the completed bar that confirms it. The delivery file retains extreme and confirmation times, frozen thresholds and raw ATR for audit. [Pivot definition](decision-view.md#close-confirmed-pivots)

| Per-frame feature | Definition |
| --- | --- |
| Consolidating | The last confirmed high is lower and the last confirmed low is higher. Both classes must be known. |
| Pivot scale ratio | Frozen one-tick-floored price reversal threshold at the more recent confirmed side divided by that at the opposite side. Above one indicates expansion between those confirmations. |
| High and low agreement | Price class multiplied by the corresponding RSI class. Positive means agreement, negative means divergence, and zero includes a flat class. |
| Relative volume | Current 60-step window volume divided by the previous completed session's window volume at the same scheduled offset on this delivery. A missing, degraded, zero or unavailable denominator yields a missing feature. |
| Volume-confirmed direction | +1 for higher highs and higher lows with relative volume above one, −1 for lower highs and lower lows under that same condition, and zero for other known combinations. |

The original sealed fixture had four shared clocks. Its clocks measure elapsed seconds since the segment opened, seconds until a published segment close, and seconds before or after a scheduled FOMC statement. The two FOMC clocks are available only on 2021 trade dates. Within that year, each side uses the nearest statement on the published schedule in that direction and is missing when the schedule has no such event. The countdown to a segment close requires a dated calendar edition, so the legacy GC v4 close countdown is missing. Price and volume columns are missing on an abstention, while published clocks remain available. The archive keeps coverage, observed-print flags and warm-up separate. [Federal Reserve meeting schedule announcement](https://www.federalreserve.gov/newsevents/pressreleases/monetary20200702a.htm) · [Statement release time](https://www.federalreserve.gov/newsevents/pressreleases/monetary20130313a.htm) New feature days read the reference edition for these four clocks. The [calendar engine](calendar-engine.md) publishes all applicable event clocks independently.

## Bounded source and cost measurements

Each source build checked the parent and its manifest, reconciled the native outright rows in a second source pass, and compared scheduled windows with incremental replay. Times are elapsed seconds on the developer machine with other checks running. Size includes compressed features, daily checkpoints, clocks and manifests.

| Fixture | Sessions | Delivery partitions | Native outright rows | Source build | Feature build | Feature bytes | Feature peak RSS |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| CL, April 20, 2020 | 1 | 35 | 125,215 | 42.61 s | 12.87 s | 23,581,441 | 449 MiB |
| RTY, July 10–11, 2017 | 2 | 10 | 2,736 | 4.23 s | 5.70 s | 5,830,054 | 347 MiB |
| ZN, November 5 and 8, 2021 | 2 | 4 | 26,293 | 7.32 s | 4.65 s | 5,946,038 | 305 MiB |
| GC, January 3, 2022 continuation | 1 | 12 | 23,937 | 18.80 s | 10.04 s¹ | 8,171,043² | 389 MiB |

¹ Includes rereading and verifying the 252-day prefix. ² January 3 files only.

On the same 82,800 scheduled CL seconds, CLM0 had 60,904 prints and a 2,450,667-byte delivery file. CLJ2 had one print and a 389,402-byte file. Three-frame calculation alone took 0.45 and 0.69 seconds respectively, source verification took 3.25 and 4.69 seconds, and peak process RSS was 254 and 248 MiB. These runs exclude checkpoint serialization from the per-delivery calculation timer. Group dates when planning a backfill, because starting a fresh native scan seeks through the compressed parent from its beginning.

## Admitting more dates

The four [dated editions](../editions) are fixtures. The RTY launch bulletin documents the quarterly contracts, tick and intraday halt. RTY starts its ordinal clock at the launch and first selected RTYU7 on July 11 using 2,558 contracts from its completed launch session. The CL fixture includes CLK0 from −40.32 to 17.85. The ZN fixture covers the Friday/Monday UTC hour shift. Both CL and ZN publish outright features and abstain from front selection where delivery eligibility has yet to be established. Their ordinals start at a local fixture origin. The January GC continuation uses December 31 as its predecessor and admits only GCG2 under the benchmark's seven-day pre-delivery buffer. The `listed` field here records the conservative start of verified eligibility. The dated clearing notice cross-checks the buffer retrospectively. [GC benchmark and holiday evidence](gc-calendar-benchmark.md) · [RTY launch bulletin](https://www.cmegroup.com/notices/electronic-trading/2017/04/eminirussell2000-20170410.pdf)

All 15 parent products have audited outright date bounds in the catalog through August 30, 2026. For additional history, assemble dated tick and multiplier regimes, raw-symbol-to-delivery identities including aliases, listing and delivery/expiry cutoffs, holiday and early-close trade-date assignments, and a continuous scheduled ordinal. DBN mappings identify the instrument by date. Editions require explicit delivery months because a one-digit year can recur and a raw symbol can change for the same instrument ID. An unexpected symbol, alias transition, contradictory listing, off-calendar observation or tick-regime transition stops publication for review. Missing historical release schedules stay unknown.

One suitable input for contract terms is a dated CME futures product reference file. Its contract month, Globex alias, tick, multiplier, first/last trade, first notice and first intent fields can be checked against the DBN mapping and the edition. Holiday hours still need separate calendar evidence. On December 1, 2026, the public CSV directory listing contained 67 distinct file dates, all after the development period. Requesting the dated NYMEX file for April 17, 2020 returned “The file does not exist.” An existing historical reference archive or dated exchange records are needed to cover the earlier years. [CME futures reference file layout](https://www.cmegroup.com/clearing/files/cme-group-product-reference-file-futures.pdf) · [CME Reference Data](https://www.cmegroup.com/market-data/browse-data/catalog/reference-data.html)

Publish and verify product/date batches as their reference evidence becomes available. The current edition builder accepts development dates from June 2010 through December 2022. Confirmation and the reserved September 2026 holdout require their own authorized partitions and split controls before model selection. Coverage checks and feature parity establish data integrity before Step 4 predictive tests. [Evaluation periods](../roadmap.md#how-results-are-judged)

## GC restart regression

Use the published GC benchmark as the first source. From the workspace root, these commands stop after the last session before the November roll, resume through December 31, then attach the first 2022 trade date. The final command builds the control in a separate directory.

```sh
uv run research session-edition docs/project/editions/gc-year-boundary.json data/research/dated-sessions-v5
gc_2021=data/research/gc-history-v4/GC-2021
gc_jan=data/research/dated-sessions-v5/GC-2022-01-03_2022-01-03
gc_out=data/research/delivery-features-v1
uv run research feature-view "$gc_out" "$gc_2021" --through 2021-11-23
uv run research feature-view "$gc_out" "$gc_2021" --through 2021-12-31
uv run research feature-view "$gc_out" "$gc_2021" "$gc_jan"
uv run research feature-view data/research/gc-restart-control "$gc_2021" "$gc_jan"
```

Compare the final dataset manifest names and their contents. Each lists the expected SHA-256 of every daily manifest, which in turn lists every delivery, clock and checkpoint file hash. Intermediate prefix seals remain available in the restart destination.

The December 1 verification at implementation commit `2a99319` produced the same final dataset digest, `a2db7aec7d4e0481bf969e157b2f0890ce4e3fb5e60ce412e473fd2ada0cf38b`, in both runs. All 253 day manifests and 2,928 NPZ files matched across paths. The uninterrupted run took 472.07 seconds, peaked at 597 MiB RSS, and wrote 2,034,708,372 bytes. GC switched from GCZ1 to GCG2 on November 24 and retained GCG2 on January 3. The restart preserved both the selector and per-delivery state.

The independent disk check matched all fields in the 2,410 previously published GC 2021 pivot files, compared as-of raw ATR on all 21,098,700 selected decision seconds and compared RSI and normalized changes under the coverage mask. All 61 defined relative-volume comparisons on GCG2 across the three frames matched separately summed native windows on the November roll. A separate one-second replay across the two November 26 holiday segments matched batch features, pivot records and exported state on all three frames.
