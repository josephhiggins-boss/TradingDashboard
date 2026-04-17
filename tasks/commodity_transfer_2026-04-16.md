# Commodity transfer test — XAU params on XPT/Cu/WTI/XAG (2026-04-16)

## Outcome

All **8 (strategy, commodity) pairs FAIL** the promotion bar. No candidate advances.

Promotion bar (all four required):
1. pooled n ≥ 30 across K=5 walk-forward folds
2. post-cost PF 90% CI floor (p5) ≥ 1.0
3. β-residual PF 90% CI floor (p5) ≥ 1.0
4. entry-overlap vs XAU book ≤ 25% within ±2 H1 bars

Every pair fails gates 2, 3, and 4 simultaneously. No borderline cases.

| Strategy | Commodity | n | PF | p5 floor | β | Adj p5 | Overlap | Verdict |
|---|---|---:|---:|---:|---:|---:|---:|---|
| MTFPullback | XPTUSD | 78 | 0.76 | **0.43** | +1.181 | **0.36** | **32.0%** | KILL |
| DeltaER     | XPTUSD | 485 | 0.80 | **0.63** | +1.181 | **0.58** | **30.5%** | KILL |
| MTFPullback | CUUSD  | 369 | 0.82 | **0.66** | +0.421 | **0.61** | **31.7%** | KILL |
| DeltaER     | CUUSD  | 1612 | 0.78 | **0.70** | +0.421 | **0.68** | **30.4%** | KILL |
| MTFPullback | WTIUSD | 400 | 0.89 | **0.71** | +0.209 | **0.72** | **33.0%** | KILL |
| DeltaER     | WTIUSD | 1615 | 0.90 | **0.81** | +0.209 | **0.78** | **27.6%** | KILL |
| MTFPullback | XAGUSD | 281 | 0.96 | **0.63** | +1.503 | **0.53** | **45.5%** | KILL |
| DeltaER     | XAGUSD | 1257 | 0.81 | **0.64** | +1.503 | **0.53** | **37.7%** | KILL |

(β is OLS slope of log-return(commodity) on log-return(XAUUSD) over the full
H1 overlap window; adjusted_return = cmd_pct_return − β·xau_pct_return over
each trade's window, then PF-bootstrap the residuals.)

## Per-fold detail

### MTFPullback XPTUSD — 3/5 folds losing, costs eat residuals
```
fold0: n=18 PF=1.22 pnl=  +241p
fold1: n=17 PF=0.53 pnl=  -469p
fold2: n=19 PF=0.42 pnl=  -762p
fold3: n=15 PF=1.70 pnl=  +856p
fold4: n= 9 PF=0.46 pnl= -1783p
```

### DeltaER XPTUSD — 4/5 folds losing
```
fold0: n=103 PF=0.65 pnl= -2736p
fold1: n=113 PF=0.46 pnl= -3748p
fold2: n=104 PF=0.54 pnl= -3314p
fold3: n=100 PF=0.80 pnl= -2019p
fold4: n= 65 PF=1.05 pnl= +1126p
```

### MTFPullback CUUSD — 3/5 folds losing
```
fold0: n=82 PF=0.53 pnl= -5859p
fold1: n=70 PF=0.80 pnl= -1902p
fold2: n=72 PF=0.64 pnl= -5024p
fold3: n=83 PF=1.00 pnl=   -48p
fold4: n=62 PF=1.03 pnl=  +468p
```

### DeltaER CUUSD — 5/5 folds losing (every fold sub-1.0 PF)
```
fold0: n=318 PF=0.70 pnl=-12609p
fold1: n=351 PF=0.81 pnl= -8317p
fold2: n=342 PF=0.85 pnl= -8803p
fold3: n=348 PF=0.70 pnl=-17998p
fold4: n=253 PF=0.81 pnl=-15508p
```

### MTFPullback WTIUSD — 5/5 folds losing
```
fold0: n=97 PF=0.98 pnl=  -90p
fold1: n=84 PF=0.80 pnl= -418p
fold2: n=74 PF=0.98 pnl=  -58p
fold3: n=83 PF=0.82 pnl= -689p
fold4: n=62 PF=0.86 pnl= -454p
```

### DeltaER WTIUSD — 4/5 folds losing (fold0 the only profitable slice)
```
fold0: n=349 PF=1.20 pnl= +2574p
fold1: n=339 PF=0.94 pnl=  -525p
fold2: n=338 PF=0.80 pnl= -3157p
fold3: n=345 PF=0.76 pnl= -4292p
fold4: n=244 PF=0.89 pnl= -1413p
```

### MTFPullback XAGUSD — 3/5 folds losing, 45.5% entry overlap with XAU book
```
fold0: n=63 PF=0.92 pnl=  -39p
fold1: n=56 PF=0.52 pnl= -245p
fold2: n=64 PF=1.15 pnl= +116p
fold3: n=60 PF=0.70 pnl= -309p
fold4: n=38 PF=1.10 pnl= +279p
```

### DeltaER XAGUSD — 5/5 folds losing
```
fold0: n=253 PF=0.51 pnl= -1258p
fold1: n=255 PF=0.69 pnl=  -617p
fold2: n=276 PF=0.68 pnl= -1323p
fold3: n=274 PF=0.59 pnl= -2096p
fold4: n=199 PF=0.98 pnl=  -257p
```

## What the β and overlap tell us

- **β(XAG, XAU) = +1.50**: silver is the scaled-XAU copy we feared. MTF on silver has 45.5% ±2-bar entry overlap — it fires on the same signals the XAU book already captures, then loses because silver's per-trade move (ATR ≈ 95 pips) is closer to the 3.5-pip cost than gold's (ATR ≈ 304 pips) relative to its larger β-amplified moves.
- **β(XPT, XAU) = +1.18**: platinum is gold-like but on a shorter sample (2021-11 onward, 26k H1 bars). Overlap 30-32% confirms it's largely mirroring XAU signals.
- **β(Cu, XAU) = +0.42**: copper is only weakly correlated with XAU on short-horizon H1 returns, yet overlap is still 30-32%. Strategy timing co-triggers on USD-macro moves, not on metal-specific structure.
- **β(WTI, XAU) = +0.21**: oil least correlated, yet overlap 27-33% and PF floors remain sub-1.0. The XAU parameters are not tuned to WTI's range-bounded regime dynamics.

The β-residual floors sit 0.03-0.10 *below* the raw PF floor on most pairs —
even stripping out the XAU-driven component leaves negative-expectancy returns.
Cost structure (post-cost PF) is the dominant reason these fail, not
correlation-to-XAU alone. Overlap is a secondary confirmation that these
candidates are not diversifying the book.

## Root cause

The XAU MTFPullback and DELTA20_ER parameters were tuned to XAU's specific
volatility regime (ATR ≈ 304 H1 pips) and its trend-vs-mean-reversion mix.
Transferring them unchanged to commodities with different volatility
structures, session rhythms, and cost-to-move ratios yields strategies
that:
- fire too often in chop (DeltaER on Cu/WTI: 1500+ trades, all sub-1.0 PF)
- fire at the same macro turning points as XAU (30-45% overlap everywhere)
- do not have the per-trade edge to survive their own spread

This is consistent with the 2026-04-14 rule: **don't re-tune failed
candidates** — if XAU parameters don't transfer, the answer is "this
strategy is XAU-specific," not "let me grid-search copper."

## Disposition

- No `ALL_STRATEGIES` additions. `_VERIFIED_ALLOCATIONS` unchanged.
- Dukascopy commodity parquets are retained under `data/dukascopy/` in case
  a future research track (different strategy family, different tuning)
  wants to probe these symbols. The `fetch_dukascopy.py` `TARGETS` matrix
  already covers H1+H4 for all four.
- `instruments.py` cost entries for XPT/WTI/Cu stay (they are correct
  realizable broker costs and don't incur drift for strategies that don't
  touch those symbols).
- Do **not** iterate parameters on these pairs. Per the kill-on-fail rule,
  a failed commodity transfer is not an invitation to sweep a new grid.

## Script + data

- Script: `scripts/bootstrap_commodity_transfer.py`
- Raw JSON: `data/bootstrap_commodity_transfer.json`
- Log: `tasks/logs/bootstrap_commodity_transfer.log`
- H1/H4 cache: `data/dukascopy/{XAGUSD,XPTUSD,WTIUSD,CUUSD}_{H1,H4}.parquet`

## Next

Step 5: XAU-only paper deployment prep. The verified book remains just
MTFPullback XAUUSD (floor 1.29, n=66) and DELTA20_ER XAUUSD (floor 1.03,
n=281). Before real-capital deployment:
- add daily (2%) and weekly (5%) drawdown circuit breakers in `runner.py`
- size via half-Kelly off the lower CI floor, cap 0.5%/trade
- 2-4 weeks paper with breakers engaged at 100% intended size
- then real-capital at 10% of intended size for initial rollout
