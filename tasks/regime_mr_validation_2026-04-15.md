# Regime-Conditional Mean Reversion (EURGBP/AUDNZD/USDCHF H1) — Validation Report (KILLED)

Date: 2026-04-15
Branch: cursor/forex-trader-bot (local, not pushed)
Status: **KILLED on merit.** Pooled p5=0.466, PF=0.952, -678 net pips. Only 1 of 15 symbol×fold cells showed a PF > 1.5 (USDCHF fold1 @ 1.90 with +312 R) — and that single outlier is what made USDCHF's point PF look like 1.67. Strip that fold and the family is structurally negative.

## Verdict summary

| Symbol | OOS n | PF(R) | p5(R) | Net pips | WR | Folds losing |
|--------|------:|------:|------:|---------:|-----:|-------------:|
| EURGBP | 119 | 0.39 | 0.20 | -184 | 35.3% | 4/5 |
| AUDNZD |  82 | 0.78 | 0.47 | -160 | 40.2% | 4/5 |
| USDCHF | 105 | 1.67 | 0.44 | -334 | 36.2% | 4/5 |
| POOLED | 306 | 0.952 | 0.466 | -678 | — | — |

Promotion bar: pooled p5 >= 1.0. Miss by 0.534 — not close.

## Key numbers

- Sample: H1 Dukascopy 2003–2026 per symbol.
- Filter fired often enough — 192–276 raw trades per symbol, 82–119 OOS. n is not the problem.
- WR 35–40% against 1.8 ATR TP / 1.0 ATR SL (R:R 1.8) is insufficient.
- EURGBP fold1 catastrophic: 25 trades, PF 0.07, R=-200. One blow-up period erases otherwise-flat result. Regime filter (ADX<20 + narrow BB) didn't avoid the 2015 CHF unpeg contagion or the 2016 Brexit whipsaws on EURGBP.
- USDCHF point PF 1.67 is an illusion: fold1 has +312 R (one or two outsized wins), folds 0/2/3/4 are all net losing. Remove fold1 and USDCHF point PF drops below 1.0.

## Why killed

The regime filter (ADX<20 AND BB width < P30) does select calm periods, but calm-to-breakdown transitions are exactly where MR fails. The "regime exit on ADX>25" caps losses but doesn't prevent them — by the time ADX breaches 25, the MR position is already 2–3 ATR offside. 2:1 R:R at 35–40% WR is lossy after costs (~1.0–1.5 pip spread on 15–25 pip targets = 4–10% cost drag; enough to push a break-even edge negative).

## What was NOT tried (deliberate)

Per kill-on-fail rule, no parameter iteration on ADX threshold, BB width percentile, RSI level, TP multiplier, symbol carve-out, or session filter. No attempt to "rescue" USDCHF by dropping other symbols — the family premise (shared params across 3 range-bound pairs) fails.

## Artifacts

- Script: `scripts/bootstrap_regime_mr.py`
- Log: `tasks/logs/regime_mr_bootstrap.log`
- Data: `data/bootstrap_regime_mr.json`
- Commit: not committed per promotion-bar rule.

## Next action

Shortlist #4: **Post-FOMC volatility MR pooled USDJPY/EURUSD/XAUUSD H1**. Needs hardcoded FOMC calendar 2003–2026 (~184 meetings). H1 Dukascopy data already in place for all three symbols.

Shortlist #5: **DXY-filtered EURUSD H4**. Needs DXY data series; if unavailable, research doc proposes ablation vs. pure EURUSD 50-EMA filter (cheaper, already have data).
