# OHLCV-1s archive

Store one Databento job per folder under `data/databento/ohlcv-1s/ROOT--FIRST--LAST/` (inclusive UTC dates in folder names). Each of the initial jobs requested one `ROOT.FUT` parent. The metadata and DBN mapping identify the underlying instruments. A parent can include calendar spreads.

The compressed file is named `ROOT--FIRST--LAST.ohlcv-1s.dbn.zst`. The original vendor filename in the same folder is a relative symlink to that payload. Preserve both when copying a job. The archive reader follows only filenames listed in the vendor manifest, so it reads the payload once. New unsplit jobs may also retain their original filenames directly.

- `metadata.json` identifies the job, parent and requested UTC interval, with an exclusive end.
- `manifest.json` records delivered filenames, lengths and SHA-256 digests.
- `condition.json` gives dataset quality by UTC date. All 15 jobs share those dataset conditions. Each product and contract has its own observed coverage.
- `uv run research catalog --verify` verifies the listed files including sidecars. A normal catalog checks sizes. An empty archive produces an empty catalog.
- `uv run research audit-day GC GCQ0 2010-06-07` requires one job covering the full UTC day and an available or degraded dataset condition. It resolves the dated contract mapping, checks OHLC bounds and unique second timestamps for that contract, then reports observed seconds and total volume. Missing, pending or unknown conditions produce an error. A zero observed count describes the file and does not establish session completeness.
- The diagnostic assumes the parent payload follows Databento's time ordering by bar `ts_event`. It checks chronological order from the start through the batch that reaches the next day. Use the [reference-backed partition builder](../docs/project/archive/calendar-engine.md#source-partitions-step-1) for repeated historical queries. [Databento historical batch API](https://databento.com/docs/api-historical/batch/batch-submit-job), [OHLCV schema](https://databento.com/docs/schemas/ohlcv)

All market data and generated artifacts stay outside version control. Only Paul submits downloads.
