# Dukascopy Fetch Report - 2026-04-15

Source script: `scripts/fetch_dukascopy.py`
Log: `tasks/logs/fetch_dukascopy_part2.log`
Offer side: BID; timestamps tz-naive UTC.

## Cache contents after this run (`data/dukascopy/`)

| Symbol | TF | First bar             | Last bar              | Rows    | Status this run |
|--------|----|-----------------------|-----------------------|---------|-----------------|
| USDJPY | H4 | 2003-05-04 16:00:00   | 2026-04-13 20:00:00   |  38006  | pre-existing (Phase 3) |
| AUDUSD | H4 | 2003-08-03 16:00:00   | 2026-04-13 20:00:00   |  38885  | pre-existing (Phase 3) |
| NZDUSD | H4 | 2003-08-03 16:00:00   | 2026-04-13 20:00:00   |  30586  | pre-existing (Phase 3) |
| XAUUSD | H4 | 2003-05-05 00:00:00   | 2026-04-13 20:00:00   |  37387  | pre-existing (Phase 3) |
| EURUSD | H1 | 2003-05-04 19:00:00   | 2026-04-13 23:00:00   | 152907  | pre-existing (prior agent) |
| EURUSD | H4 | 2003-05-04 16:00:00   | 2026-04-13 20:00:00   |  39144  | pre-existing (prior agent) |
| GBPUSD | H1 | 2003-05-04 20:00:00   | 2026-04-13 23:00:00   | 153471  | pre-existing (prior agent) |
| GBPUSD | H4 | 2003-05-04 20:00:00   | 2026-04-13 20:00:00   |  39267  | **fetched** |
| EURGBP | H1 | 2003-08-03 17:00:00   | 2026-04-13 23:00:00   | 151732  | **fetched** |
| AUDJPY | H4 | 2003-11-30 20:00:00   | 2026-04-13 20:00:00   |  38353  | **fetched** |
| AUDJPY | D1 | 2003-11-30 00:00:00   | 2026-04-13 00:00:00   |   7192  | **fetched (native)** |
| NZDJPY | H4 | 2006-01-02 20:00:00   | 2026-04-13 20:00:00   |  37021  | **fetched** |
| NZDJPY | D1 | 2006-01-02 00:00:00   | 2026-04-13 00:00:00   |   6778  | **fetched (native)** |
| AUDNZD | H1 | 2006-12-12 00:00:00   | 2026-04-13 23:00:00   | 130987  | **fetched** |
| USDCHF | H1 | 2003-05-04 20:00:00   | 2026-04-13 23:00:00   | 153463  | **fetched** |
| USDJPY | H1 | 2003-05-04 17:00:00   | 2026-04-13 23:00:00   | 148475  | **fetched** |
| XAUUSD | H1 | 2003-05-05 00:00:00   | 2026-04-13 23:00:00   | 141757  | **fetched** |
| DXY    | H4 | 2017-12-01 00:00:00   | 2026-04-13 20:00:00   |  12664  | **fetched** |

## Skipped / caveats

- **DXY H4**: Dukascopy symbol `INSTRUMENT_IDX_AMERICA_DOLLAR_IDX_USD` was available; history starts 2017-12-01 only (~8.4 yrs). No synthetic fallback used. If longer DXY history is required, a later enrichment step from ICE/Stooq is the right path, not synthesis from majors.
- **AUDJPY/NZDJPY D1**: native D1 was available from Dukascopy, so the H4->D1 resample fallback (added to the script as `resample_h4_to_d1`) was not triggered. Code path remains in place for future pairs.
- History-start differences reflect Dukascopy inception dates per symbol (AUDJPY begins 2003-11-30, NZDJPY/AUDNZD later); nothing was truncated on our side.

## Shortlist status

- #1 London breakout (EURUSD / GBPUSD / EURGBP H1) -> **UNBLOCKED**.
- #2 Carry + trend (AUDJPY / NZDJPY H4 + D1) -> unblocked.
- #3 Regime MR (EURGBP H1 already present, plus AUDNZD H1, USDCHF H1) -> unblocked.
- #4 Post-FOMC MR (USDJPY H1, EURUSD H1, XAUUSD H1) -> unblocked.
- #5 DXY-filtered EURUSD -> unblocked from 2017-12 onward (shorter history caveat above).
