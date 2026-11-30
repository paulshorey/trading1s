# Status — November 30, 2026

**Step 1, source data.** Fifteen GLBX.MDP3 parent jobs are organized by product and requested date. Their compressed DBN payloads total 14,524,688,452 bytes. All 45 manifest entries passed size and SHA-256 checks after installation. The first record decoded from every payload. The public CLI and local UI inventory these jobs. The CLI can audit a single outright on a UTC date.

**Coverage.** Requests span June 6, 2010 through November 29, 2026 inclusive. The earliest observed RTY record is July 9, 2017 and the earliest 6L record is June 14, 2010. Each dataset condition file lists 5,177 available dates and 36 degraded dates. Neither the requested span nor those counts establish individual contract coverage.

**Structural scan.** Streaming all 15 parent files through August 30, 2026 UTC inclusive checked 1,550,341,145 native rows, including spreads. Every row had publisher ID 1. The scan found zero timestamp reversals, off-second timestamps, duplicate instrument-seconds within a job, undefined prices, invalid OHLC bounds or zero-volume rows. Contract coverage and roll selection still need their own validation.

**Pilot.** GCQ0 on June 7, 2010 UTC yielded 19,490 observed one-second records and volume of 136,784. This checks the archive reader. The later month pilot below covers window parity. Historical session completeness, roll eligibility, forecast skill and after-cost performance still require validation.

**November 2021 GC pilot complete.** The session builder published 201 observed contract-session partitions across 14 outrights and 21 venue trade dates. All 686,745 outright rows (4,116,500 contracts of volume) matched the native UTC-day reader field for field. Another 100,495 parent rows were non-outrights. All 17,266,500 fast, 1,726,650 middle and 287,775 slow emissions matched independent second-by-second replay, including quality and warm-up. All pilot UTC conditions were available. Both Thanksgiving segments belong to the November 26 trade date. GCZ1 still led that date (146,594 versus 134,479 for GCG2). GCG2 took the lead on November 29. A selector based on completed session volume could first use that lead on November 30, subject to expiry and delivery eligibility. No orders were simulated.

**Next deliverable.** Establish the historical session calendar, dated listings and eligibility/roll table before product-year scaling. July 2010 GC fails the inherited calendar. The [continuity guide](contract-continuity.md) describes the discrepancy, handling of RTY, verification command and roll design.
