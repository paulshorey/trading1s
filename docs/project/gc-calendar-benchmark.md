# GC historical calendar and 2021 benchmark

## Reproduce the runs

From the primary checkout, run:

```sh
uv run research session-pilot 2010-07 data/research/gc-history-v4
uv run research session-pilot 2021 data/research/gc-history-v4
```

Each command verifies the source manifest, selects dated outright rows from the parent archive, reconciles the resulting partitions against a second UTC-day source pass, and compares exact OHLCV and quality at every emission against incremental replay. The annual invocation carries windows across month boundaries for each delivery. A missing entire contract-session restarts its warm-up. Re-running against an existing destination checks the manifest and partition digests. Keep earlier calendar versions at their original paths: changed scheduled intervals can change fixed-origin ordinals, even for later years.

## Calendar evidence

COMEX changed its regular close from 16:15 to 16:00 Chicago time effective trade date September 21, 2015. The native GC path applies the 16:15 close before that date when the calendar library supplies a regular 16:00 close. The CME Independence Day schedule sets a 15:15 close on July 2, 2010 and a 12:15 halt on July 5. The segments on either side of that halt both belong to July 6. Other historical early closes still need effective-dated review. [COMEX filing 15-387](https://www.cmegroup.com/market-regulation/files/15-387.pdf) · [Archived CME Globex Independence Day 2010 schedule, COMEX section](https://web.archive.org/web/20100602005637id_/http://www.cmegroup.com/tools-information/holiday-calendar/files/2010-4th-of-july.pdf#page=2)

The archived 2010 schedule has SHA-256 `c6a0f8c0b079b85e4500d30d942247bc9aa14d6c70fe3ed73d6d77b21b65ee2c`.

The 2021 CME workbooks assign the Sunday 17:00 opening through the Monday 12:00 halt and the Monday 17:00 reopening through Tuesday close to one Tuesday trade date. The hours come from the COMEX metals product row, in Chicago time. June 1 therefore includes the May 30–31 segment in both the June and annual builds.

| Holiday | Trade date | Archived CME Globex workbook |
| --- | --- | --- |
| Martin Luther King Jr. Day | January 19 | [January 15–19](https://web.archive.org/web/20220917190720id_/https://www.cmegroup.com/tools-information/holiday-calendar/files/2021-mlk-day-holiday-schedule.xls) |
| Presidents Day | February 16 | [February 12–16](https://web.archive.org/web/20210214015315id_/https://www.cmegroup.com/tools-information/holiday-calendar/files/2021-presidents-day-holiday-schedule.xls) |
| Memorial Day | June 1 | [May 28–June 1](https://web.archive.org/web/20220917171238id_/https://www.cmegroup.com/tools-information/holiday-calendar/files/2021-memorial-day-holiday-schedule.xls) |
| Independence Day | July 6 | [July 2–6](https://web.archive.org/web/20261119150220id_/https://www.cmegroup.com/tools-information/holiday-calendar/files/2021-independence-day-holiday-schedule.xls) |
| Labor Day | September 7 | [September 3–7](https://web.archive.org/web/20210903210804id_/https://www.cmegroup.com/tools-information/holiday-calendar/files/2021-labor-day-holiday-schedule.xls) |

The November 2021 Globex schedule also assigns both segments around the Thanksgiving closure to November 26. [CME Thanksgiving schedule](https://www.cmegroup.com/tools-information/holiday-calendar/files/2021-thanksgiving-holiday-schedule.xls)

## Dated eligibility

The annual output includes `front-selection.json` and its digest in the manifest. One row per benchmark session records the decision-open timestamp, preceding source date, candidate raw symbols and delivery months, prior volumes, dated opening instrument IDs, exclusions, and the selected delivery or reason for abstaining. A positive previous-session observation supplies evidence that the outright was already listed. Exact exchange listing inception still requires instrument definitions. DBN mappings are dated historical reference data; vendor condition labels are offline data-quality controls.

This bounded experiment ranks the six standard even-month 2021 deliveries plus February 2022. Other observed contracts remain in partitions and are labeled outside the verified set. The selection policy excludes a delivery starting seven calendar days before its delivery month. This is a deliberately conservative research assumption. The exchange's monthly first-intent, first-notice and last-trade dates independently check that buffer for every included delivery. Later-published notices serve as retrospective evidence. Their dates do not trigger a decision. Links to each clearing advisory accompany the delivery table. [Example CME delivery advisory](https://www.cmegroup.com/notices/clearing/2021/11/Chadv21-426.pdf)

Ties favor the last selected contract, then the nearer delivery. Selection never moves to an earlier delivery, even after an abstention. The first date abstains; a missing prior-volume observation, absent mapping, unverified reporting date or degraded prior UTC coverage can also prevent selection. The table models a selection before the session opens. Separate delivery histories supply the prices and indicators. A switch never creates a synthetic cross-contract return. The benchmark simulates no positions, orders or fills.

Certifying further maturities and historical holidays is required before full-history portfolio evaluation.
