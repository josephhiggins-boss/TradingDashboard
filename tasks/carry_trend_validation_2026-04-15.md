# Carry + Trend (AUDJPY/NZDJPY D1) — Validation Report (KILLED)

Date: 2026-04-15
Branch: cursor/forex-trader-bot (local, not pushed)
Status: **KILLED on merit.** Structural (zero-swap) edge does not clear p5>=1.0. Only the most generous swap scenario (1.0 pip/day) pushes pooled p5 over 1.0 — the edge is broker-dependent, not strategy-dependent. Per promotion bar, kill without iterating.

## Verdict summary — three swap scenarios

| Scenario | Swap (pip/day) | Pooled n | PF | p5 | Net pips | Verdict |
|----------|---------------:|---------:|----:|----:|---------:|---------|
| s0_zero        | 0.0 | 186 | 1.119 | **0.816** | -618  | FAIL |
| s1_pessimistic | 0.5 | 186 | 1.256 | **0.920** | +1107 | FAIL |
| s2_realistic   | 1.0 | 186 | 1.404 | **1.030** | +2832 | marginal |

Promotion bar: pooled p5 >= 1.0 at pessimistic (0.5 pip/day) swap scenario. Miss by 0.08 on p5 — not a noisy near-miss, distribution median at p50=1.265 but left tail too heavy.

## Per-symbol (s1_pessimistic)

| Symbol | OOS n | PF | p5 | Net pips | WR | Folds losing |
|--------|------:|----:|----:|---------:|-----:|-------------:|
| AUDJPY | 95 | 1.46 | 0.90 | +1488 | 42.1% | 1/5 |
| NZDJPY | 91 | 1.06 | 0.64 |  -381 | 35.2% | 3/5 |

AUDJPY has a real edge. NZDJPY does not — it's a negative drag dragging the pool down. The family-level assumption (shared params across both) fails on NZDJPY.

## Key numbers

- Sample: D1 Dukascopy bars 2003–2026 (~6000 bars per symbol), cost-inclusive pips.
- Entries: 225 / 216 candidate trades → 95 / 91 OOS after K=5 walk-forward.
- Average hold: ~19 days. Vol kill: rolling 252d P95 of rv20 (no full-sample lookahead).
- Exit: first of trailing SL (2.5 ATR) or close < Donchian_low_20.

## Why killed

Strict reading of the promotion bar: "pooled p5 >= 1.0" must hold at the **pessimistic** swap scenario (0.5 pip/day), which is a reasonable broker haircut assumption. Only the most generous scenario (1.0 pip/day, full interbank swap) clears. That means:

1. A retail broker applying a typical 50% swap haircut would make this strategy unprofitable in the tail.
2. The "edge" is carry income, not trend capture — the trend component alone (s0) is net-negative.
3. NZDJPY is a net loser across three of five folds even with full swap — the "family" premise is broken.

This is the same class of failure as the thin-n FX bootstrap: shallow edge dressed up by optimistic cost assumptions.

## What was NOT tried (deliberate)

Per research-doc rule, no parameter iteration on buffer, ATR multipliers, vol window, symbol selection, or EMA period. No symbol-specific (AUDJPY-only) carve-out. The p5 gap at s1 is structural for the symbol pair as specified.

## Artifacts

- Script: `scripts/bootstrap_carry_trend.py`
- Log: `tasks/logs/carry_trend_bootstrap.log`
- Data: `data/bootstrap_carry_trend.json`
- Commit: not committed per promotion-bar rule.

## Next action

Shortlist #3: **Regime-conditional MR on EURGBP/AUDNZD/USDCHF H1**. Data already in place for EURGBP (22yr Dukascopy H1). Need to check AUDNZD and USDCHF H1 parquet availability.
