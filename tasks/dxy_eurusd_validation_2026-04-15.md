# DXY-Filtered EURUSD Momentum (H4) — Validation Report (KILLED)

Date: 2026-04-15
Branch: cursor/forex-trader-bot (local, not pushed)
Status: **KILLED on merit — and the ablation confirmed the tautology.** All three variants fail p5 >= 1.0, and the DXY filter is actually *worse* than the EURUSD-only 50-EMA filter. This is the result the research doc flagged as likely ("partially tautological; DXY is 58% EUR").

## Verdict summary — ablation

| Variant | OOS n | PF(R) | p5(R) | Net pips | WR |
|---------|------:|------:|------:|---------:|-----:|
| V1 DXY filter    | 766 | 0.82 | **0.72** | -4633 | 34.3% |
| V2 EURUSD 50-EMA | 761 | 0.85 | **0.75** | -3223 | 35.1% |
| V3 No filter     | 770 | 0.85 | **0.75** | -3781 | 35.1% |

- V1 fails bar (p5 0.724 < 1.0).
- V1 does NOT beat V2 — it's 0.024 *worse*. The DXY data dependency buys nothing.
- V2 and V3 also fail bar — the underlying Donchian20 H4 breakout is negative-expectancy on EURUSD across 2003–2026.

## Key numbers

- Sample: 22yr Dukascopy H4 EURUSD + DXY, ~1830 raw trades per variant.
- Win rate ~34–35% at R:R 2.5/1.5 = 1.67. Required break-even WR ~37.5%. Short by ~2.5–3 pct.
- All five folds net losing on V1 (R sums: -6.7, -18.9, -55.1, -13.2, -0.8).
- Donchian breakouts on H4 majors — well-studied, competed-away edge on EUR in modern era.

## Why killed

- **Primary:** p5 0.72 miss is structural — every fold loses money.
- **Ablation:** DXY filter performed 3% worse than a pure EURUSD EMA50 filter. Research-doc tautology confirmed. Even if V1 had cleared the bar, it would have been the wrong strategy to ship (V2 captures the same information more cheaply).

## What was NOT tried

Per kill-on-fail rule, no variation on Donchian period, SL/TP multipliers, timeframe (H1/D1), or trend-filter cutoff.

## Artifacts

- Script: `scripts/bootstrap_dxy_eurusd.py`
- Log: `tasks/logs/dxy_eurusd_bootstrap.log`
- Data: `data/bootstrap_dxy_eurusd.json`
- Commit: not committed.
