# GC historical calendar and 2021 benchmark

## Reproduce the runs

From the primary checkout, run:

```sh
uv run research session-pilot 2010-07 data/research/gc-history-v3
uv run research session-pilot 2021 data/research/gc-history-v3
```

Each command verifies the source manifest, selects dated outright rows from the parent archive, reconciles the resulting partitions against a second UTC-day source pass, and compares exact OHLCV and quality at every emission against incremental replay. The annual invocation carries windows across month boundaries for each delivery. A missing entire contract-session restarts its warm-up. Re-running against an existing destination checks the manifest and partition digests. Keep earlier calendar versions at their original paths: changed scheduled intervals can change fixed-origin ordinals, even for later years.

## Calendar evidence

COMEX changed its regular close from 16:15 to 16:00 Chicago time effective trade date September 21, 2015. The native GC path now applies the earlier close before that date when the calendar library supplies a regular 16:00 close. For July 2010, the CME Independence Day schedule also specifies a 15:15 close on July 2, a 12:15 halt on July 5, and a resumed segment ending July 6. Both latter segments belong to July 6. The pipeline preserves the closure while assigning volume to the combined date. The inherited tick workflows retain their previous calendar contract. Other historical early closes still need effective-dated review. [COMEX filing 15-387](https://www.cmegroup.com/market-regulation/files/15-387.pdf) · [CME 2010 Globex holiday schedule, Independence Day, COMEX section](https://www.futures101.ru/wp-content/uploads/2010/01/cmegroup.pdf#page=19)

## Dated eligibility

The annual output includes `front-selection.json` and its digest in the manifest. One row per benchmark session records the decision-open timestamp, preceding source date, candidate raw symbols and delivery months, prior volumes, dated opening instrument IDs, exclusions, and the selected delivery or reason for abstaining. A positive previous-session observation supplies evidence that the outright was already listed. Exact exchange listing inception still requires instrument definitions. DBN mappings are dated historical reference data; vendor condition labels are offline data-quality controls.

This bounded experiment ranks the six standard even-month 2021 deliveries plus February 2022. Other observed contracts remain in partitions and are labeled outside the verified set. The selection policy excludes a delivery starting seven calendar days before its delivery month. This is a deliberately conservative research assumption. The exchange's monthly first-intent, first-notice and last-trade dates independently check that buffer for every included delivery. Later-published notices serve as retrospective evidence. Their dates do not trigger a decision. Links to each clearing advisory accompany the delivery table. [Example CME delivery advisory](https://www.cmegroup.com/notices/clearing/2021/11/Chadv21-426.pdf)

Ties favor the last selected contract, then the nearer delivery. Selection never moves to an earlier delivery, even after an abstention. The first date abstains; a missing prior-volume observation, absent mapping, unverified reporting date or degraded prior UTC coverage can also prevent selection. The table models a selection before the session opens. Separate delivery histories supply the prices and indicators. A switch never creates a synthetic cross-contract return. The benchmark simulates no positions, orders or fills.

November Thanksgiving uses the exchange-confirmed combined trade date. The physical intervals around MLK Day, Presidents Day, Memorial Day, Independence Day and Labor Day in 2021 carry provisional reporting-date labels. Their two affected segments and decisions relying on their volume are ineligible. The benchmark measures build cost across these intervals while preserving that qualification. Certifying those labels, further maturities and historical holidays is required before full-history portfolio evaluation.
