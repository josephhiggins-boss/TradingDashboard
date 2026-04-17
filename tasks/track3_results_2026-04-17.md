# Track 3 — Weekly/monthly timeframe re-test (2026-04-17)

## Question

Does the same hypothesis (COT / risk composite / VRP) show edge when tested at
its NATURAL frequency (weekly for COT, weekly composite, monthly for VRP IV/RV)
where the cost-to-expected-move ratio is much smaller than H1/H4?

## Method

- Aggregate H1 parquets → weekly (W-SUN) or monthly (ME) OHLCV.
- Build signals at that frequency (no intraday gating).
- K=3 walk-forward bootstrap (K=5 leaves too few trades per fold at weekly).
- Standard retail cost assumptions — this test is timeframe effect, not cost effect.
- Promotion gate: n ≥ 30 and 90% CI floor ≥ 1.0.
- ATR SL=2.0·ATR, TP=3.0·ATR.

## Results (18 cells tested)

- **Passers (n≥30 AND floor≥1.0): 0**

### No passers

The same hypotheses fail at their natural frequency too.
Combined with H1/H4 kills (55 cells) and regime cells (48 cells), this
is a comprehensive negative result: no tested signal family carries edge
at any tested timeframe.

**Track 3 KILL.**

### Thin-n outliers (informational, NOT promotable)

Three cells produced high point PFs but failed the n≥30 gate. Flagging
them because their rejection is purely a sample-size ceiling imposed by
weekly/monthly frequency, not a PF collapse under bootstrap:

| Hypothesis | Symbol | n | PF | 90% CI floor | Why sub-n |
|---|---|---|---|---|---|
| cot_weekly | XAUUSD | 17 | 6.06 | **2.20** | 22yr × 52 weekly bars with |z|≥1.5 cap the event count; natural ceiling. |
| cot_weekly | XAGUSD | 11 | 4.61 | 0.63 | Same structural cap. |
| vrp_monthly | XAUUSD (GVZCLS) | 7 | 3.06 | 0.84 | GVZ history begins 2008-06 → only ~18yr monthly, K=3 fold OOS even smaller. |

Reaching n≥30 requires either (a) longer history, (b) relaxed signal thresholds (|z|=1.0
instead of 1.5 — would double count but dilute edge), or (c) pooling across symbols (XAU+XAG
COT as a "precious metals positioning" composite signal). None were attempted in this sprint
because the plan doc specified the strict n≥30/floor≥1.0 gate. Documented here so a future
follow-up knows where to look.

## Full table

| Hypothesis | Symbol | Variant | n_sig | n_trades | PF | Floor | Pass |
|---|---|---|---|---|---|---|---|
| cot_weekly | XAUUSD |  | 217 | 17 | 6.063 | 2.195 |  |
| vrp_monthly | XAUUSD | GVZCLS | 99 | 7 | 3.062 | 0.837 |  |
| risk_weekly | NZDUSD | risk_on | 716 | 18 | 1.827 | 0.705 |  |
| cot_weekly | GBPUSD |  | 279 | 23 | 1.5 | 0.682 |  |
| cot_weekly | XAGUSD |  | 159 | 11 | 4.612 | 0.634 |  |
| risk_weekly | XAUUSD | risk_on | 889 | 29 | 0.896 | 0.355 |  |
| risk_weekly | USDJPY | risk_off | 860 | 26 | 0.735 | 0.304 |  |
| cot_weekly | EURUSD |  | 306 | 23 | 0.849 | 0.286 |  |
| risk_weekly | AUDUSD | risk_on | 877 | 28 | 0.697 | 0.284 |  |
| cot_weekly | AUDUSD |  | 300 | 17 | 0.885 | 0.282 |  |
| cot_weekly | NZDUSD |  | 359 | 11 | 0.699 | 0.166 |  |
| cot_weekly | USDJPY |  | 209 | 14 | 0.585 | 0.108 |  |
| cot_weekly | BTCUSD |  | 88 | 8 | 0.635 | 0.099 |  |
| risk_weekly | BTCUSD | risk_on | 350 | 7 | 0.559 | 0.086 |  |
| risk_weekly | ETHUSD | risk_on | 350 | 7 | 0.497 | 0.082 |  |
| cot_weekly | USDCHF |  | 286 | 16 | 0.284 | 0.035 |  |
| vrp_monthly | EURUSD | VIXCLS | 246 | 2 | 0.0 | 0.0 |  |
| vrp_monthly | BTCUSD | VIXCLS | 92 | 0 | 0.0 | 0.0 |  |