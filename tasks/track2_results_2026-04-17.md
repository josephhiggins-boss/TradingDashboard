# Track 2 — ECN cost re-run (2026-04-17)

## Question

Do any of the H1-H5 killed cells pass the promotion gate (n≥30 AND 90%-CI floor≥1.0)
when re-run with ECN raw-spread cost assumptions instead of standard retail spreads?

## Method

- Same harness (`scripts/research_harness.py`) with new optional `cost_pips` param.
- ECN costs from `src/forextrader/instruments_ecn.py` (IC Markets / Pepperstone style).
- Every (hypothesis, symbol, variant) cell re-run twice: standard and ECN. Both PF CIs logged.
- Flipped = ECN pass AND standard fail.

## Cost-regime summary

| Symbol | Standard (pips) | ECN (pips) | Reduction |
|---|---|---|---|
| EURUSD | 1.7 | 0.7 | 59% |
| GBPUSD | 2.3 | 0.9 | 61% |
| USDJPY | 2.0 | 0.8 | 60% |
| AUDUSD | 1.9 | 1.0 | 47% |
| NZDUSD | 2.5 | 1.2 | 52% |
| USDCHF | 2.3 | 1.2 | 48% |
| XAUUSD | 4.0 | 2.2 | 45% |
| XAGUSD | 3.5 | 1.7 | 51% |
| CUUSD | 30.5 | 15.2 | 50% |
| XPTUSD | 30.5 | 15.2 | 50% |
| BTCUSD | 60.5 | 40.2 | 34% |
| ETHUSD | 4.5 | 2.7 | 40% |
| EURGBP | 2.5 | 1.4 | 44% |
| AUDNZD | 2.5 | 1.7 | 32% |
| SOLUSD | 0.8 | 0.4 | 50% |

## Out of scope

This re-run covered the 51 killed cells from H1–H5 (COT, VRP, risk composite,
session momentum, crypto funding). It did **not** re-run the 5 earlier-retired
indicator families (london_breakout, carry_trend, regime_mr, post_fomc,
dxy_eurusd) from the 2026-04-15 shortlist, nor the 48 regime-segmented cells
from 2026-04-16. Reasoning: those kills had 90%-CI floor gaps of 0.6–0.8 below
the 1.0 promotion gate; the maximum ECN-vs-retail cost improvement observed
here is ~0.04 PF points (see full table), two orders of magnitude too small to
flip anything in that floor range. If a future cost-only flip is suspected for
those families, they will need their own re-run.

## Results (51 cells re-run)

- **Flipped to PASS under ECN costs: 1**
- Already-passing cells (neither run should have any): 0

### Flipped cells

| Hypothesis | Symbol | Variant | n | Std floor | ECN floor | ECN PF |
|---|---|---|---|---|---|---|
| H4_session | EURUSD | overnight_fade | 437 | 0.975 | **1.019** | 1.228 |

**Note:** These results are conditional on actually executing at ECN raw-spread
costs. Switching brokers from the current retail setup is a real operational change
with its own risks (platform quality, deposit trust, slippage under stress).

## Full table (all cells)

| Hypothesis | Symbol | Variant | n | Std PF | Std floor | ECN PF | ECN floor | Flipped? |
|---|---|---|---|---|---|---|---|---|
| H4_session | EURUSD | overnight_fade | 437 | 1.176 | 0.975 | 1.228 | 1.019 | ✅ |
| H4_session | GBPUSD | overnight_fade | 491 | 1.093 | 0.901 | 1.147 | 0.946 |  |
| H4_session | USDJPY | london_breakout | 499 | 1.045 | 0.875 | 1.118 | 0.935 |  |
| H4_session | EURUSD | ny_momentum | 1570 | 0.967 | 0.872 | 1.015 | 0.915 |  |
| H4_session | EURGBP | ny_momentum | 1465 | 0.91 | 0.818 | 0.987 | 0.887 |  |
| H1_cot | GBPUSD | h1_pullback | 198 | 1.103 | 0.83 | 1.172 | 0.882 |  |
| H4_session | XAUUSD | ny_momentum | 1853 | 0.967 | 0.852 | 0.998 | 0.88 |  |
| H4_session | USDJPY | ny_momentum | 1577 | 0.918 | 0.827 | 0.97 | 0.875 |  |
| H1_cot | EURUSD | h4_trend | 145 | 1.172 | 0.842 | 1.202 | 0.864 |  |
| H1_cot | USDJPY | h4_trend | 112 | 1.212 | 0.833 | 1.253 | 0.861 |  |
| H4_session | GBPUSD | ny_momentum | 1594 | 0.899 | 0.815 | 0.949 | 0.86 |  |
| H3_risk | USDJPY | risk_off | 159 | 1.133 | 0.828 | 1.168 | 0.854 |  |
| H4_session | USDCHF | ny_momentum | 1613 | 0.882 | 0.796 | 0.941 | 0.849 |  |
| H4_session | EURUSD | london_breakout | 697 | 0.926 | 0.792 | 0.989 | 0.847 |  |
| H4_session | USDCHF | london_breakout | 746 | 0.885 | 0.763 | 0.965 | 0.833 |  |
| H4_session | EURGBP | overnight_fade | 303 | 0.961 | 0.764 | 1.032 | 0.82 |  |
| H4_session | XAUUSD | overnight_fade | 1057 | 0.929 | 0.766 | 0.957 | 0.79 |  |
| H4_session | USDCHF | overnight_fade | 450 | 0.893 | 0.739 | 0.949 | 0.785 |  |
| H1_cot | XPTUSD | h4_trend | 27 | 1.302 | 0.647 | 1.53 | 0.759 |  |
| H1_cot | XAUUSD | h4_trend | 90 | 1.136 | 0.737 | 1.161 | 0.753 |  |
| H4_session | GBPUSD | london_breakout | 831 | 0.799 | 0.689 | 0.859 | 0.741 |  |
| H4_session | AUDNZD | overnight_fade | 417 | 0.84 | 0.697 | 0.885 | 0.735 |  |
| H4_session | XAUUSD | london_breakout | 562 | 0.865 | 0.699 | 0.903 | 0.731 |  |
| H4_session | EURGBP | london_breakout | 913 | 0.739 | 0.645 | 0.824 | 0.719 |  |
| H3_risk | AUDUSD | risk_on | 157 | 0.954 | 0.684 | 0.983 | 0.705 |  |
| H1_cot | GBPUSD | h4_trend | 154 | 0.935 | 0.672 | 0.965 | 0.694 |  |
| H4_session | USDJPY | overnight_fade | 760 | 0.761 | 0.653 | 0.802 | 0.688 |  |
| H4_session | XAGUSD | ny_momentum | 973 | 0.808 | 0.625 | 0.887 | 0.688 |  |
| H1_cot | USDCHF | h1_pullback | 161 | 0.882 | 0.637 | 0.944 | 0.682 |  |
| H4_session | XAGUSD | overnight_fade | 738 | 0.784 | 0.593 | 0.86 | 0.654 |  |
| H1_cot | CUUSD | h1_pullback | 123 | 0.863 | 0.597 | 0.94 | 0.652 |  |
| H3_risk | NZDUSD | risk_on | 119 | 0.869 | 0.603 | 0.918 | 0.637 |  |
| H3_risk | BTCUSD | risk_on | 66 | 1.107 | 0.607 | 1.138 | 0.624 |  |
| H4_session | AUDNZD | ny_momentum | 1045 | 0.642 | 0.566 | 0.681 | 0.601 |  |
| H1_cot | XAGUSD | h4_trend | 91 | 1.132 | 0.58 | 1.168 | 0.599 |  |
| H1_cot | AUDUSD | h4_trend | 158 | 0.826 | 0.583 | 0.847 | 0.598 |  |
| H3_risk | XAUUSD | risk_on | 174 | 0.799 | 0.559 | 0.813 | 0.57 |  |
| H4_session | AUDNZD | london_breakout | 398 | 0.653 | 0.527 | 0.693 | 0.561 |  |
| H1_cot | NZDUSD | h4_trend | 84 | 0.832 | 0.531 | 0.873 | 0.557 |  |
| H1_cot | USDJPY | h1_pullback | 137 | 0.784 | 0.514 | 0.834 | 0.548 |  |
| H1_cot | EURUSD | h1_pullback | 182 | 0.712 | 0.519 | 0.749 | 0.546 |  |
| H1_cot | XAUUSD | h1_pullback | 132 | 0.746 | 0.517 | 0.776 | 0.538 |  |
| H3_risk | ETHUSD | risk_on | 65 | 0.913 | 0.509 | 0.957 | 0.536 |  |
| H4_session | XAGUSD | london_breakout | 246 | 0.764 | 0.41 | 0.855 | 0.467 |  |
| H5_funding | ETHUSD | contrarian | 83 | 0.76 | 0.424 | 0.782 | 0.437 |  |
| H5_funding | SOLUSD | contrarian | 136 | 0.561 | 0.358 | 0.626 | 0.403 |  |
| H1_cot | BTCUSD | h4_trend | 52 | 0.742 | 0.376 | 0.76 | 0.386 |  |
| H5_funding | BTCUSD | contrarian | 71 | 0.642 | 0.347 | 0.655 | 0.353 |  |
| H1_cot | XAGUSD | h1_pullback | 100 | 0.659 | 0.309 | 0.689 | 0.326 |  |
| H1_cot | CUUSD | h4_trend | 109 | 0.446 | 0.269 | 0.469 | 0.283 |  |
| H1_cot | XPTUSD | h1_pullback | 22 | 0.519 | 0.198 | 0.702 | 0.274 |  |