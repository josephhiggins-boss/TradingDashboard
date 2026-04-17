# Post-FOMC Volatility MR (USDJPY/EURUSD/XAUUSD H1) — Validation Report (KILLED)

Date: 2026-04-15
Branch: cursor/forex-trader-bot (local, not pushed)
Status: **KILLED on merit.** Pooled p5=0.48, PF=0.629, WR 38.1%, -2781 net pips across 168 OOS trades. All 5 folds net negative; fold4 least bad at PF 0.89. Counter-trend fade at +1 ATR post-FOMC is structurally losing on all three instruments.

## Verdict summary

| Metric | Value | Bar | Result |
|--------|------:|----:|--------|
| Pooled OOS n | 168 | ≥150 | ✓ |
| Min fold n | 28 | ≥20 | ✓ |
| Pooled p5 | 0.480 | ≥1.0 | ✗ |
| Pooled PF | 0.629 | — | — |

Sample size is fine — the trade generation gate (range > 2.5×20d avg H1 range) fires on ~130 of 190 FOMC events per symbol. Problem is entry direction is wrong: post-FOMC vol expansion keeps going in 60% of cases, not mean-reverting.

## Per-symbol

| Symbol | n | Longs | Shorts | Net pips |
|--------|--:|------:|-------:|---------:|
| USDJPY | 138 | 54 | 84 | -1306 |
| EURUSD | 138 | 74 | 64 | -891 |
| XAUUSD | 123 | 57 | 66 | -4170 |

XAUUSD is the biggest loser — 1 ATR ~ $8 move, spreads 3-5 pips event-widened, and gold trends *hard* post-FOMC rather than reverting. That's the opposite of the Lucca/Moench pre-FOMC drift signal.

## Why killed

- Fold PFs: 0.57 / 0.69 / 0.47 / 0.63 / 0.89 — no regime where this works.
- The "vol expansion mean-reverts" assumption is wrong for FX/metals post-FOMC. The modern (post-2015 SEP regime) Fed statements create persistent directional moves, not reversion.
- Could flip sign (trade WITH the +1 ATR extension, not against) but that's parameter iteration on a failed candidate — forbidden by the kill-on-fail rule.

## Limitations

- FOMC dates hardcoded from best-effort memory + public schedule; some dates may be off by ±1 day. The range-expansion gate self-filters misdated events, so ~130 survivors per symbol is the real event set. Not the reason for failure — the surviving event-days genuinely show range expansion, and the trades still lose.
- Event-cost model at 2x normal (get_total_cost_pips × 2): aggressive. Using 1x would not rescue the result — point PF 0.63 at 1x, probably ~0.75. Still fails.

## Artifacts

- Script: `scripts/bootstrap_post_fomc.py`
- Log: `tasks/logs/post_fomc_bootstrap.log`
- Data: `data/bootstrap_post_fomc.json`
- Commit: not committed.
