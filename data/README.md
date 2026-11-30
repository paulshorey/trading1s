# OHLCV-1s archive

Store one Databento job per folder under `data/databento/ohlcv-1s/ROOT--FIRST--LAST/` (inclusive UTC dates in folder names). Each of the initial jobs requested one `ROOT.FUT` parent. The metadata and DBN mapping identify the underlying instruments. A parent can include calendar spreads.

The compressed file is named `ROOT--FIRST--LAST.ohlcv-1s.dbn.zst`. The original vendor filename in the same folder is a relative symlink to that payload. Preserve both when copying a job. The archive reader follows only filenames listed in the vendor manifest, so it reads the payload once. New unsplit jobs may also retain their original filenames directly.

- `metadata.json` identifies the job, parent and requested UTC interval, with an exclusive end.
- `manifest.json` records delivered filenames, lengths and SHA-256 digests.
- `condition.json` gives dataset quality by UTC date. All 15 jobs share those dataset conditions. Each product and contract has its own observed coverage.
- `uv run research catalog --verify` verifies the listed files including sidecars. A normal catalog checks sizes. An empty archive produces an empty catalog.
- `uv run research audit-day GC GCQ0 2010-06-07` resolves the dated symbol mapping, checks OHLC bounds and ordered, unique second timestamps for that contract, then reports observed seconds and total volume. This sequential diagnostic scans from the start of the compressed file. Use the planned partition builder for repeated historical queries.

All market data and generated artifacts stay outside version control. Only Paul submits downloads.
