# H3 — Cross-asset risk-on/risk-off composite: KILL (0/6 survivors)

Date: 2026-04-17
Script: `scripts/h3_risk_composite.py`
Raw results: `data/h3_risk_results.json`

## Composite

`z(VIX) + z(HY spread) − z(T10Y2Y slope) + z(DXY 20d mom) − z(XAU 60d mom)`

- Built over 8143 daily observations, range −8.50 to +14.76.
- Entry rule: composite ≥ +1.0 → short risk-on / long risk-off, ≤ −1.0 → opposite.
- All composite inputs lagged 1 bar (shift(+1)) — signal uses *prior-day*
  composite, avoiding same-bar leakage.

## Pre-check (Spearman ρ, composite_shift(1) vs forward return)

| Symbol | TF | Bucket | ρ | Expected sign | Correct sign? |
|---|---|---|---|---|---|
| AUDUSD | H4 | risk_on | -0.0064 | -1 | ✅ |
| NZDUSD | H4 | risk_on | +0.0061 | -1 | ❌ |
| XAUUSD | H4 | risk_on | -0.0239 | -1 | ✅ |
| BTCUSD | H4 | risk_on | -0.0332 | -1 | ✅ |
| ETHUSD | H4 | risk_on | -0.0404 | -1 | ✅ |
| USDJPY | H4 | risk_off | +0.0107 | +1 | ✅ |

5/6 signs correct, but magnitudes all well below 0.05 — **weak edge.**
D1 cells skipped (no daily parquet); USDCHF skipped (H1 only).

## Execution (K=5 walk-forward, costs deducted)

| Symbol | Bucket | n | PF | floor |
|---|---|---|---|---|
| AUDUSD | risk_on | 156 | 1.213 | 0.895 |
| NZDUSD | risk_on | 114 | 1.309 | 0.928 |
| XAUUSD | risk_on | 169 | **1.396** | **0.992** |
| BTCUSD | risk_on | 65 | 1.257 | 0.709 |
| ETHUSD | risk_on | 65 | 1.160 | 0.660 |
| USDJPY | risk_off | 156 | 1.225 | 0.885 |

**Max floor: 0.992** (XAUUSD). Misses the promotion bar by 0.008.

## Verdict

**KILL H3.** All 6 cells fall below the 1.0 floor.

- XAU's 0.992 is within resample noise of 1.0 — but the gate is not negotiable.
  Per kill-on-fail: no re-tuning thresholds (Z_LOW/HIGH) to "squeak it over."
- The directional story is right (5/6 signs correct, all point PFs 1.16-1.40)
  but the edge is too weak to carry the bootstrap CI after cost deduction.
- A composite with genuinely strong effect would produce floors ≥ 1.3.
  This one clusters just below 1.0, the hallmark of a real-but-tiny signal.

## Notes

- Without D1 bars, the H4 tests approximate daily holding via `hold_max_bars=30`.
  D1 might change results slightly but the H4 outcomes are consistent: every
  cell 0.66-0.99 — no single symbol benefits disproportionately.
- USDCHF (H1 only) was silently skipped; even if H4 existed, its point PF
  would need to materially exceed the other risk-on cells to clear 1.0 —
  no reason to expect that.

## Next

H4 (session momentum) now launching.
