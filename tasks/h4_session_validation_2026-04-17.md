# H4 — Session momentum: KILL (0/24 survivors)

Date: 2026-04-17
Script: `scripts/h4_session.py`
Raw results: `data/h4_session_results.json`

## Scope

8 symbols × 3 variants = 24 cells tested on H1 bars.
(AUDUSD, NZDUSD skipped — no H1 parquet.)

| Session | Hours (UTC) | Edge-trigger bar |
|---|---|---|
| Asian | 00–08 | — |
| London | 08–13 | hour=8 |
| Overlap | 13–16 | — |
| NY | 16–21 | hour=16 |

Variants:
- `london_breakout` — close > Asian high → long, < Asian low → short (fires hour=8)
- `ny_momentum` — prior 6h drift > ±0.1% → follow (fires hour=16)
- `overnight_fade` — Asian drift ≥ ±0.3% → fade at London open

## Results

| Symbol | Variant | n | PF | floor | WR | ratio |
|---|---|---|---|---|---|---|
| EURUSD | london_breakout | 707 | 0.84 | 0.72 | 32.8% | 1.72 |
| EURUSD | ny_momentum | 1753 | 0.84 | 0.76 | 33.9% | 1.64 |
| EURUSD | overnight_fade | 441 | **1.19** | **0.99** | 38.1% | 1.94 |
| GBPUSD | london_breakout | 845 | 0.78 | 0.67 | 30.9% | 1.75 |
| GBPUSD | ny_momentum | 1791 | 0.87 | 0.79 | 34.0% | 1.69 |
| GBPUSD | overnight_fade | 499 | 0.87 | 0.72 | 33.3% | 1.75 |
| USDJPY | london_breakout | 513 | 0.99 | 0.84 | 36.3% | 1.75 |
| USDJPY | ny_momentum | 1720 | 0.84 | 0.76 | 33.5% | 1.66 |
| USDJPY | overnight_fade | 782 | 0.78 | 0.68 | 30.8% | 1.75 |
| USDCHF | london_breakout | 759 | 0.87 | 0.75 | 35.3% | 1.59 |
| USDCHF | ny_momentum | 1785 | 0.80 | 0.73 | 32.6% | 1.66 |
| USDCHF | overnight_fade | 458 | 0.88 | 0.72 | 33.2% | 1.77 |
| EURGBP | london_breakout | 933 | 0.70 | 0.61 | 31.1% | 1.55 |
| EURGBP | ny_momentum | 1639 | 0.83 | 0.75 | 34.6% | 1.57 |
| EURGBP | overnight_fade | 305 | 0.90 | 0.71 | 37.4% | 1.51 |
| AUDNZD | london_breakout | 408 | 0.62 | 0.50 | 28.2% | 1.57 |
| AUDNZD | ny_momentum | 1120 | 0.58 | 0.51 | 27.6% | 1.52 |
| AUDNZD | overnight_fade | 423 | 0.73 | 0.60 | 32.6% | 1.51 |
| XAUUSD | london_breakout | 568 | 0.69 | 0.56 | 29.4% | 1.65 |
| XAUUSD | ny_momentum | 2063 | 0.96 | 0.86 | 34.8% | 1.80 |
| XAUUSD | overnight_fade | 1083 | 0.85 | 0.69 | 30.8% | 1.90 |
| XAGUSD | london_breakout | 249 | 0.71 | 0.39 | 33.7% | 1.40 |
| XAGUSD | ny_momentum | 1122 | 0.71 | 0.56 | 31.7% | 1.53 |
| XAGUSD | overnight_fade | 780 | 0.71 | 0.54 | 31.9% | 1.53 |

**Max floor: 0.99** (EURUSD overnight_fade) — misses by 0.01.
**Max point PF: 1.19** (same cell).

## Verdict

**KILL H4 entirely.** No (symbol, variant) clears the promotion gate.

Patterns worth noting for posterity (not as promotion candidates):
- **`overnight_fade` on EURUSD** is the only cell with both point PF > 1.0 AND floor > 0.95. WR 38.1% and ratio 1.94 is the right shape for a trend-fading signal. Floor fell short.
- **`ny_momentum` is a universal loser** — every symbol's point PF is 0.58–0.96. Following a 6h drift at the NY bar is not an edge after SL/TP + cost.
- **`london_breakout` is near-universally bad** — only USDJPY gets to PF=0.99. Opening-range breakouts on FX don't survive the spread after entry.

Per kill-on-fail: no re-tuning of Asian window boundaries, drift thresholds,
or SL/TP ratios.

## Next

H5 (crypto funding) now launching — the last hypothesis.
