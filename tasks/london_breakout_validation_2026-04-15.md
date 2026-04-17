# London Breakout — Validation Report (KILLED)

Date: 2026-04-15
Branch: cursor/forex-trader-bot (local, not pushed)
Status: **KILLED on merit.** Bootstrap ran on 22yr Dukascopy H1 data across EURUSD/GBPUSD/EURGBP. Verdict: FAIL on all three symbols AND pooled. Per the promotion bar in the research doc, do not iterate parameters — kill the candidate.

## Verdict summary

| Symbol | OOS n | PF(R) | p5(R) | Net pips | WR | Folds losing |
|--------|-------|-------|-------|----------|-----|--------------|
| EURUSD | 2030  | 0.84  | 0.77  | -3215    | 40.5% | 5/5 |
| GBPUSD | 2091  | 0.82  | 0.75  | -5705    | 39.0% | 5/5 |
| EURGBP | 2114  | 0.67  | 0.62  | -4682    | 37.4% | 5/5 |
| POOLED | 6235  | 0.766 | 0.729 | -13602   | —     | — |

Promotion bar: pooled p5 >= 1.0 and per-symbol n >= 30. Fails on p5 across the board — the entire bootstrap distribution is below 1.0 (p95 pooled = 0.803). This is not a noisy near-miss; the edge is structurally negative after costs.

## Key numbers

- Sample: H1 Dukascopy bars 2003–2026 (~150k bars per symbol), cost-inclusive pips via `get_total_cost_pips`.
- Entries: 4849 / 5002 / 5055 candidate trades; ~2000 OOS per symbol after K=5 walk-forward carve-out.
- Win rate 37–41% with 2.5 ATR TP vs ~1.5 ATR SL cap — insufficient hit rate for R:R of ~1.67.
- All 15 symbol×fold cells lose money. No fold on any symbol produced PF > 1.0. The closest was EURGBP fold0 at 0.98.

## What went wrong

The strategy as specified in the research doc was fully faithful: coil filter (Asian range < 0.8 × ATR_D1), 0.2 ATR buffer, SL = min(opposite Asian extreme, 1.5 ATR), TP = 2.5 ATR, 07:00–15:00 UTC window, close[i] + edge trigger, shared params across 3 symbols. The short answer: for majors with ~1 pip cost on TP ~18-25 pip targets, the breakout hit rate in 2003–2026 simply isn't there. The filter that was supposed to produce genuine coils (low Asian range vs D1 ATR) doesn't find directional continuation — 60% of those tight-range breakouts reverse.

## What was NOT tried (deliberate)

Per research-doc rule: "If a shortlist candidate fails any, kill it — do not iterate parameters on a failing candidate. That was the EMA/RSI trap."

So no parameter grid on buffer_atr / coil_mult / tp_atr / time-stop / entry-window was run. The failure signal is strong enough (all-folds-negative, all-symbols-negative, p95 still < 1.0) that hunting for a parameter pocket is data-mining, not research.

## Bug fixed during run

First execution produced only 2 trades per symbol due to an unbounded asian-mask clause (`(idx >= day) & (idx.hour < ASIAN_END_HOUR)` matched every future day's 00–06 bars, inflating asian_high/low and triggering the coil filter on essentially every day). Fixed by adding `& (idx < day + 1 day)`. The 4849/5002/5055 numbers are post-fix and believable.

## Artifacts

- Script: `scripts/bootstrap_london_breakout.py`
- Log: `tasks/logs/london_breakout_bootstrap.log`
- Data: `data/bootstrap_london_breakout.json`, `data/london_breakout_sample_trades.json`
- Commit: not committed per promotion-bar rule ("Do not commit until bootstrap passes.").

## Next action

Per research doc shortlist order, next candidate is **#2 Carry + trend filter (AUDJPY/NZDJPY D1)**. The data is already in place (`AUDJPY_H4.parquet` + `AUDJPY_D1.parquet`, same for NZDJPY). Open question #1 from the research doc is load-bearing for this family: MT5 broker swap history availability back to 2003. If swap data is not reconstructible to that depth, the carry component has to be modeled (policy-rate diff × haircut) rather than observed — which the research doc flags as p5-inflating.

Recommend addressing swap-data sourcing before running carry+trend bootstrap, otherwise the p5 floor won't be trustworthy even if it passes.
