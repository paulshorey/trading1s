# Status — November 30, 2026

**Step 1, source data.** Fifteen GLBX.MDP3 parent jobs are organized by product and requested date. Their compressed DBN payloads total 14,524,688,452 bytes. All 45 manifest entries passed size and SHA-256 checks after installation. The first record decoded from every payload. The public CLI and local UI inventory these jobs. The CLI can audit a single outright on a UTC date.

**Coverage.** Requests span June 6, 2010 through November 29, 2026 inclusive. The earliest observed RTY record is July 9, 2017 and the earliest 6L record is June 14, 2010. Each dataset condition file lists 5,177 available dates and 36 degraded dates. Neither the requested span nor those counts establish individual contract coverage.

**Structural scan.** Streaming all 15 parent files through August 30, 2026 UTC inclusive checked 1,550,341,145 native rows, including spreads. Every row had publisher ID 1. The scan found zero timestamp reversals, off-second timestamps, duplicate instrument-seconds within a job, undefined prices, invalid OHLC bounds or zero-volume rows. Contract coverage and roll selection still need their own validation.

**Pilot.** GCQ0 on June 7, 2010 UTC yielded 19,490 observed one-second records and volume of 136,784. This checks the archive reader. Session completeness, rolls, replay parity, forecast skill and after-cost performance still require bar-native validation.

**Next deliverable.** Partition one development month of GC by dated contract, validate it against sequential reads, and compare scheduled base rows and three timeframes under bulk and incremental replay. See the [working plan](plan.md). The inherited [experiments](results.md) describe a different data source and feature set.
