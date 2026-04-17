# Regime-Segmented Validation — Kill Report

**Date:** 2026-04-16
**Phase:** B (regime-segmented walk-forward)
**Owner:** Claude Code
**Verdict: KILL — regime segmentation rescued no strategy.**

---

## 1. Question asked

> "Does any strategy have an edge inside a specific regime, even when it fails the flat 22yr bootstrap?"

Motivation: strategies killed on flat 22yr K=5 walk-forward might still have a genuine edge in specific market regimes (e.g., RSI mean-reversion in RANGING, EMA crossover in TRENDING_UP_LOWVOL). If so, the live regime gate could selectively enable them only in profitable regimes, rescuing value from otherwise-dead strategies.

---

## 2. Methodology

### Regime taxonomy (6 regimes)
Extended from legacy 4 to 6 by splitting trending directions by realized-vol-percentile (top third = HIGHVOL):

| Regime | Description |
|---|---|
| TRENDING_UP_HIGHVOL | ADX >= 20, price > EMA200, vol-pct >= 0.67 |
| TRENDING_UP_LOWVOL | ADX >= 20, price > EMA200, vol-pct < 0.67 |
| TRENDING_DOWN_HIGHVOL | ADX >= 20, price <= EMA200, vol-pct >= 0.67 |
| TRENDING_DOWN_LOWVOL | ADX >= 20, price <= EMA200, vol-pct < 0.67 |
| RANGING | ADX < 20, no ATR spike |
| VOLATILE | ATR/ATR_avg > 2.5 (news spike) |

Classifier: `RegimeDetector.tag_series(df)` — vectorized, deterministic, live-parity verified (`detect(df)` matches `tag_series(df).iloc[-1]` for same frame).

### Walk-forward protocol
For each (strategy, symbol):
1. Run `backtest_strategy` on full 22yr Dukascopy OHLC (H1/H4, costs included via `get_total_cost_pips`).
2. Tag each trade with its entry-bar regime (causal: live would gate on entry).
3. Per regime: K=5 walk-forward on the regime-filtered trades (sort by entry_time, split into 5 rolling slices, 67% IS + 33% OOS per slice, pool OOS PnLs).
4. Bootstrap pooled OOS PnLs (2000 resamples) → {n, PF, p5, p50, p95}.

### Gate
- `n_full >= 100` (cherry-pick guard — regime must have substantial trade volume)
- `n_oos >= 30` (minimum OOS sample for CI to mean anything)
- `p5 >= 1.0` (90% CI floor above breakeven)

All three must pass. Same discipline as flat bootstrap, applied within the regime.

---

## 3. Strategies tested (8 of 13)

| # | Strategy | Symbol | TF | Source | Category |
|---|---|---|---|---|---|
| 1 | MTFPullback | XAUUSD | H1 | Dukascopy | Shipped (sanity baseline) |
| 2 | DeltaER | XAUUSD | H1 | Dukascopy | Shipped (sanity baseline) |
| 3 | EMACrossover | NZDUSD | H4 | Dukascopy | Retired thin FX |
| 4 | RSIMeanReversion | USDJPY | H4 | Dukascopy | Retired thin FX |
| 5 | RSIMeanReversion | AUDUSD | H4 | Dukascopy | Retired thin FX |
| 6 | RSIMeanReversion | BTCUSD | H4 | Crypto cache | Killed crypto |
| 7 | EMACrossover | ETHUSD | H4 | Crypto cache | Killed crypto |
| 8 | MTFPullback | SOLUSD | H1 | Crypto cache | Killed crypto |

**Deferred (5):** London breakout, Carry+trend, Regime-MR, Post-FOMC, DXY-filtered — each has a bespoke `simulate()` signature incompatible with `backtest_strategy`. Deferred because the sanity baseline failure (Section 5) makes regime segmentation moot for weaker candidates.

---

## 4. Results matrix

### 4a. Shipped XAU (sanity baseline)

**MTFPullback XAUUSD H1** — flat PF=0.976, floor=0.856

| Regime | n_full | bars | n_oos | PF | floor | Verdict |
|---|---|---|---|---|---|---|
| TRENDING_UP_HIGHVOL | 347 | 17095 | 83 | 0.93 | 0.61 | FAIL |
| TRENDING_UP_LOWVOL | 518 | 49889 | 124 | 1.03 | 0.81 | FAIL |
| TRENDING_DOWN_HIGHVOL | 191 | 10498 | 45 | 0.86 | 0.41 | FAIL |
| TRENDING_DOWN_LOWVOL | 266 | 26447 | 68 | 1.22 | 0.63 | FAIL |
| RANGING | 337 | 36049 | 81 | 0.80 | 0.46 | FAIL |
| VOLATILE | 77 | 1779 | — | — | — | INSUFFICIENT_N |

Best regime: TRENDING_UP_LOWVOL (floor 0.81) — still well below 1.0 gate.

**DeltaER XAUUSD H1** — flat PF=0.924, floor=0.861

| Regime | n_full | bars | n_oos | PF | floor | Verdict |
|---|---|---|---|---|---|---|
| TRENDING_UP_HIGHVOL | 939 | 17095 | 222 | 0.89 | 0.71 | FAIL |
| TRENDING_UP_LOWVOL | 1521 | 49889 | 351 | 0.87 | 0.73 | FAIL |
| TRENDING_DOWN_HIGHVOL | 664 | 10498 | 157 | 0.98 | 0.69 | FAIL |
| TRENDING_DOWN_LOWVOL | 1077 | 26447 | 271 | 0.79 | 0.62 | FAIL |
| RANGING | 1566 | 36049 | 370 | 1.05 | 0.93 | FAIL |
| VOLATILE | 371 | 1779 | 79 | 0.77 | 0.41 | FAIL |

Best regime: RANGING (floor 0.93) — closest to gate but still fails.

### 4b. Retired thin FX

| Strategy | Symbol | flat PF | flat floor | Best regime | Best floor | Verdict |
|---|---|---|---|---|---|---|
| EMACrossover | NZDUSD | 0.752 | 0.513 | — | — | All INSUFFICIENT_N |
| RSIMeanReversion | USDJPY | 0.988 | 0.757 | TRENDING_DOWN_LOWVOL | 0.57 | ALL FAIL |
| RSIMeanReversion | AUDUSD | 0.685 | 0.473 | — | — | Best 0.66 (RANGING) |

All three thin FX strategies fail every regime gate. Regime segmentation does not rescue them.

### 4c. Killed crypto

| Strategy | Symbol | flat PF | flat floor | Best regime | Best floor | Verdict |
|---|---|---|---|---|---|---|
| RSIMeanReversion | BTCUSD | 0.647 | 0.393 | RANGING | 0.88 | FAIL |
| EMACrossover | ETHUSD | 1.240 | 0.728 | TRENDING_UP_LOWVOL | 0.68 | FAIL |
| MTFPullback | SOLUSD | 0.677 | 0.509 | — | — | All INSUFFICIENT_N |

No crypto strategy passes any regime gate.

### Summary: 0 survivors out of 48 strategy-regime cells tested.

---

## 5. CRITICAL FINDING: Sanity baseline failure

The Phase B plan stated: *"Shipped XAU (2) — sanity baseline. MTFPullback XAU H1 and DELTA20_ER XAU H1 should pass in their known-profitable regimes; if they don't, the classifier is broken."*

Both shipped strategies fail **every regime** AND the **flat (unsegmented) bootstrap** on 22yr Dukascopy data. This is NOT a classifier issue — it's a validation-window issue.

### Diagnostic: K=5 walk-forward on 22yr Dukascopy H1 (flat, no regime split)

**MTFPullback XAUUSD H1:**
| Fold | OOS bars | n | PF | PnL |
|---|---|---|---|---|
| 0 | 12,475 | 149 | 0.90 | -587p |
| 1 | 12,475 | 141 | 0.67 | -2,478p |
| 2 | 12,475 | 142 | 0.90 | -438p |
| 3 | 12,475 | 156 | 0.85 | -1,143p |
| 4 | 9,357 | 110 | **1.24** | +3,538p |
| **Pooled** | — | **698** | **0.97** | — |
| **Floor** | — | — | — | **0.79** |

**DeltaER XAUUSD H1:**
| Fold | OOS bars | n | PF | PnL |
|---|---|---|---|---|
| 0 | 12,475 | 560 | 0.84 | -3,720p |
| 1 | 12,475 | 499 | 1.01 | +292p |
| 2 | 12,475 | 610 | 0.95 | -929p |
| 3 | 12,475 | 577 | 0.75 | -8,035p |
| 4 | 9,357 | 414 | **1.13** | +7,690p |
| **Pooled** | — | **2,660** | **0.97** | — |
| **Floor** | — | — | — | **0.87** |

### Root cause

Both strategies are profitable ONLY in fold 4 (~2021-2026). This is exactly the window covered by the MT5 20k-bar H1 data used for the original validation:

| Strategy | Shipped floor | Shipped n | Shipped OOS period | 22yr K=5 floor | 22yr n |
|---|---|---|---|---|---|
| MTFPullback | 1.29 | 66 | 2025-02 → 2026-04 (~14 mo) | 0.79 | 698 |
| DeltaER | 1.03 | 281 | ~2024 → 2026 (MT5 window) | 0.87 | 2,660 |

**The shipped floors are recency artifacts.** The strategies exploit patterns in the 2021-2026 XAU bull market. On 22yr data covering multiple market regimes, the edge vanishes.

The CLAUDE.md note "Dukascopy K=5, post-cost" for MTFPullback is incorrect — `data/bootstrap_pf.json` shows OOS period 2025-02-27 → 2026-04-10 sourced from MT5 via `bootstrap_pf.py`. The shipped floor was never K=5 walk-forward validated on deep historical data.

### Why this wasn't caught earlier

1. `bootstrap_pf_deep.py` ran MTFPullback on H4 data (wrong timeframe) without passing `h4_df` — produced n=0 trades (visible in `data/bootstrap_pf_deep.json`). The control never actually ran.
2. `bootstrap_oxford.py` validated DeltaER only on MT5 20k-bar data with single train/test split. No 22yr K=5 validation was ever performed.
3. CLAUDE.md was written with "Dukascopy K=5" for MTFPullback based on intent, not on what actually ran.

---

## 6. Implications

### For Phase B (regime segmentation)
**Kill confirmed.** Regime segmentation does not rescue any of the 8 strategies tested. The 5 deferred shortlist families (which already failed flat 22yr bootstrap with bespoke simulators) are not worth testing — the sanity baseline failure means the methodology is working correctly, and the answer is simply "no regime-specific edge."

### For the shipped XAU book (BLOCKING follow-up)
The diagnostic reveals that neither shipped strategy has a validated edge on 22yr data. This does NOT necessarily mean they should be retired — they show genuine profitability in the 2021-2026 period — but it means:

1. **The CI floors in CLAUDE.md (1.29, 1.03) are overstated.** They reflect a ~14-month OOS window, not deep statistical validation.
2. **The "XAU paper deployment prep" track (current active work) is building on unvalidated foundations.** Deploying with drawdown breakers and half-Kelly sizing off floors that don't replicate is unsound.
3. **A decision is needed:** either (a) re-scope validation to the modern XAU market (~2015+) with explicit acknowledgment of limited historical depth, or (b) accept that the strategies are unvalidated and halt deployment prep until a strategy with genuine deep edge is found.

This is a separate decision from Phase B and should be its own track.

### For the research shortlist (5 deferred families)
Not worth regime-segmenting. All 5 already failed flat 22yr K=5 walk-forward. The regime segmentation test confirmed that even strategies with higher prior probability of regime-specific edge (DeltaER in RANGING, MTFPullback in TRENDING) don't pass.

---

## 7. Files produced

| File | Contents |
|---|---|
| `data/regime_segmented_results.json` | Full per-regime per-strategy results for 8 strategies |
| `data/diagnostic_xau_deep_wf.json` | K=5 walk-forward + full-series baseline for shipped XAU |
| `data/diagnostic_xau_deep_wf.log` | Console output from diagnostic run |
| `scripts/bootstrap_regime_segmented.py` | Phase B1 runner (8 backtest-compatible strategies) |
| `scripts/diagnostic_xau_deep_wf.py` | Flat K=5 walk-forward diagnostic for shipped XAU |

---

## 8. Corrective actions

- [ ] **Correct CLAUDE.md** — MTFPullback floor note should say "MT5 20k-bar single-split" not "Dukascopy K=5". Add 22yr K=5 floor (0.79) as the deep-validation result.
- [ ] **Flag shipped strategy status** — both strategies are verified=True with capital_weight=1.0 based on floors that don't replicate. This needs a decision before paper deployment proceeds.
- [ ] **Fix `bootstrap_pf_deep.py`** — MTFPullback control should load H1 data and pass h4_df. Currently produces n=0 silently.
- [ ] **Memory update** — record that regime segmentation was tested and killed; shipped floors are recency artifacts pending re-evaluation.
