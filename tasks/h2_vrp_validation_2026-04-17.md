# H2 — Variance risk premium (IV/RV contrarian): KILL (0/4 survivors)

Date: 2026-04-17
Script: `scripts/h2_vrp.py` (D1 → H4 fallback; no D1 bars available)
Raw results: `data/h2_vrp_results.json`

## Pre-check (Spearman ρ, IV/RV ratio vs forward 5d return)

| Symbol | IV source | TF | ρ | n | signal_nonzero |
|---|---|---|---|---|---|
| XAUUSD | GVZCLS | H4 | +0.0022 | 29021 | 28915 |
| EURUSD | VIXCLS | H4 | +0.0086 | 39094 | 39113 |
| WTIUSD | OVXCLS | H4 | -0.0035 | 23087 | 22986 |
| BTCUSD | VIXCLS | H4 | -0.0150 | 18921 | 12886 |

All |ρ| < 0.02 — **below even the cheap pre-check gate.** The IV/RV ratio
has no rank-correlation with forward returns on any of the 4 tested pairs.

Secondary observation: `signal_nonzero` ≈ total bars on XAU/EUR/WTI because
IV > 0.8·RV holds almost continuously (the classic equity-style VRP),
meaning the thresholded signal is effectively "always on" → edge-trigger
fires once and holds. BTC (VIX as proxy) has genuine off-periods and
produced n=191 OOS trades, but even there PF=0.99 / floor=0.71.

## Execution

| Symbol | n | PF | floor |
|---|---|---|---|
| XAUUSD | 10 | 1.88 | 0.185 |
| EURUSD | 1 | 0.00 | 0.00 |
| WTIUSD | 8 | 1.292 | 0.293 |
| BTCUSD | 191 | 0.985 | 0.708 |

**Only BTC gave a statistically useful sample (n=191) and it failed.** The
XAU/EUR/WTI cells are uninterpretable (n<12) — but the pre-check ρ ≈ 0
had already killed them.

## Verdict

**KILL H2.** No (symbol, IV source) passes either the ρ pre-check or the
execution gate. Kill-on-fail — no re-tuning of thresholds / holds / lags.

The VRP hypothesis on FRED-derived equity IV is too coarse a mapping for
FX/metals/crypto. Strategy-specific IV (actual FX vol surface, crypto IV
indices like DVOL/BVIV) might work, but sourcing that data is out of scope
for this research sprint.

## Next

H3 (cross-asset risk composite) now launching.
