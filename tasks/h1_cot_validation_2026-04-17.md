# H1 — COT positioning contrarian: KILL (0/18 survivors)

Date: 2026-04-17
Harness: `scripts/research_harness.py` (edge-trigger fix applied)
Script: `scripts/h1_cot.py`
Raw results: `data/h1_cot_results.json`, `data/h1_cot_{SYM}_{variant}.json`

## Pre-check (Spearman ρ, commercial_net_z[lag=3d] vs forward 5d return)

| Symbol | rho_z52 | rho_z156 | n |
|---|---|---|---|
| EURUSD | **-0.0845** | -0.0740 | 37220 |
| GBPUSD | -0.0232 | -0.0024 | 37350 |
| USDJPY | +0.0284 | +0.0026 | 36090 |
| AUDUSD | +0.0237 | +0.0169 | 37371 |
| NZDUSD | +0.0596 | +0.0661 | 21884 |
| USDCHF | +0.0052 | +0.0191 | 145924 |
| XAUUSD | +0.0468 | +0.0157 | 35478 |
| XAGUSD | **+0.1079** | +0.0392 | 18697 |
| CUUSD | +0.0153 | -0.0018 | 22484 |
| XPTUSD | **+0.1132** | +0.0928 | 7060 |
| BTCUSD | +0.0727 | +0.0822 | 16678 |
| USDCAD | SKIP (no bars) | — | — |

Max |ρ| = 0.1132 (XPT). Metals/BTC have real but weak positioning signal;
FX majors have near-zero rank correlation. Spearman > 0.02 gate passed by
9/11 symbols, execution gate was the kill.

## Execution (K=5 walk-forward bootstrap, costs deducted, SL=1.5·ATR, TP=3·ATR)

| Symbol | Variant | n | PF | p5 (floor) |
|---|---|---|---|---|
| EURUSD | h1pull | 182 | 0.712 | 0.519 |
| EURUSD | h4trend | 145 | 1.172 | 0.842 |
| GBPUSD | h1pull | 198 | 1.103 | 0.830 |
| GBPUSD | h4trend | 154 | 0.935 | 0.672 |
| USDJPY | h1pull | 137 | 0.784 | 0.514 |
| USDJPY | h4trend | 112 | 1.212 | 0.833 |
| AUDUSD | h4trend | 158 | 0.826 | 0.583 |
| NZDUSD | h4trend | 84 | 0.832 | 0.531 |
| USDCHF | h1pull | 161 | 0.882 | 0.637 |
| XAUUSD | h1pull | 132 | 0.746 | 0.517 |
| XAUUSD | h4trend | 90 | 1.136 | 0.737 |
| XAGUSD | h1pull | 100 | 0.659 | 0.309 |
| XAGUSD | h4trend | 91 | 1.132 | 0.580 |
| CUUSD | h1pull | 123 | 0.863 | 0.597 |
| CUUSD | h4trend | 109 | 0.446 | 0.269 |
| XPTUSD | h1pull | 22 | 0.519 | 0.198 |
| XPTUSD | h4trend | 27 | 1.302 | 0.647 |
| BTCUSD | h4trend | 52 | 0.742 | 0.376 |

**Max floor: 0.842** (EURUSD h4trend). Gate requires ≥1.0.

## Verdict

**KILL H1 entirely.** No (symbol, variant) passes n≥30 AND floor≥1.0.

- 3 variants have point PF > 1.1 (EURUSD h4trend 1.17, USDJPY h4trend 1.21,
  XAUUSD h4trend 1.14, XAGUSD h4trend 1.13, XPTUSD h4trend 1.30) but every
  floor is below the promotion bar.
- Best observed floor (0.842) is ~16% short of the promotion threshold.
- XPT point PF 1.30 is an n=27 artifact (below the n≥30 bar).

The ρ pre-check was not a false positive — it correctly identified real but
weak positioning correlation. What it cannot identify is whether that edge is
large enough to survive cost + SL/TP + bootstrap CI at the recommended
bar. Answer: it is not, on any of 11 symbols × up to 3 variants.

Per kill-on-fail discipline: H1 closed. No re-tuning.

## Next

H2 (variance risk premium) now launching on the same harness.
