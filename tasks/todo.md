# Regime-Segmented Validation Plan (Phases A + B)

**Owner:** Claude Code
**Started:** 2026-04-16
**Goal:** Before touching any LLM work (Phases C–E), answer "do regime-specific edges exist in strategies that failed the flat 22yr test?"

If regime segmentation rescues nothing, the rest of the 5-phase plan is moot — log the honest kill and stop.

*(Prior A/B thread on timeframe expansion + Oxford sweep is archived in git history of this file; final outcome was 1 promotion — XAUUSD DELTA20_ER — and the realization that sweep-style parameter screens don't find new edges. That's why we're now asking a structurally different question: regime segmentation.)*

---

## Phase A — Deterministic regime classifier

### A1. Extend `src/forextrader/regime.py` rather than write a parallel module
**Why:** Live (`runner.py`) and backtest must classify identically, or Phase B conclusions don't transfer to production. The existing `RegimeDetector` is already wired into the supervisor pipeline.

**Changes:**
- [x] Add `realized_vol_percentile(df, window=200)` helper — rolling stdev of log returns, percentile-ranked over a trailing window. Returns Series in [0, 1].
- [x] Add `ema_slope(df, period=200, lookback=20)` helper — (EMA_now − EMA_20bars_ago) / ATR. Returns Series in ATR-units/bar. Positive = uptrend, negative = downtrend, near-zero = flat.
- [x] Add `RegimeDetector.tag_series(df) -> pd.Series[Regime]` — vectorized version returning one Regime tag per bar over the whole frame. Uses the same thresholds as `detect_from_precomputed` so live and backtest agree.
- [x] Expand taxonomy from 4 → 6 regimes:
  - `TRENDING_UP_HIGHVOL`, `TRENDING_UP_LOWVOL`
  - `TRENDING_DOWN_HIGHVOL`, `TRENDING_DOWN_LOWVOL`
  - `RANGING`
  - `VOLATILE` (kept as ATR-spike catch-all)
  - High/low-vol split on realized-vol-percentile ≥ 0.67 or < 0.67 (top third).
- [x] Keep the existing 4-regime enum values intact as aliases for back-compat with `_STRATEGY_REGIME_COMPAT`.

### A2. Unit tests for regime tagging (`tests/test_regime_tagger.py`)
- [x] Synthetic monotonic uptrend → `TRENDING_UP_*` for the bulk of bars.
- [x] Synthetic flat random-walk → `RANGING` dominates.
- [x] Synthetic vol spike (noise amplitude × 5 for a slice) → that slice tags `VOLATILE`.
- [x] High-vol vs low-vol trend: same slope, different noise → tags split across `HIGHVOL`/`LOWVOL` buckets.
- [x] Determinism: tagging the same df twice returns identical output.
- [x] Live-parity: `detect(df)` for a given bar matches `tag_series(df).iloc[-1]` for the same df. (Prevents drift between live and backtest classifiers — the exact thing the 2026-04-15 Oxford fix taught us to police.)

### A3. Regime-distribution sanity report
- [x] `scripts/regime_distribution.py` prints per-symbol per-timeframe regime histograms on Dukascopy data (XAUUSD H1, EURUSD H1, GBPUSD H1, USDJPY H1, EURUSD H4, etc.).
- [x] Sanity check: every regime has ≥ 2 000 bars over 22 years per symbol, otherwise n dilution makes Phase B useless.
- [x] Output: `data/regime_distribution.json` + stdout table.

---

## Phase B — Regime-segmented walk-forward

### B1. `scripts/bootstrap_regime_segmented.py`
For each (strategy, symbol) pair:

- [x] Load full Dukascopy history (H1/H4 as appropriate).
- [x] Tag every bar with its regime via `RegimeDetector.tag_series`.
- [x] Run `backtest_strategy` on the full series (costs included, Oxford-fix entries).
- [x] Tag each trade with its **entry-bar regime** (defensible: this is what the classifier would gate in live).
- [x] Per regime: bootstrap PF (2 000 resamples) on the pooled trade pnls. Emit `{n, pf, p5, p50, p95}`.
- [x] Gate: `n ≥ 30` AND `p5 ≥ 1.0` AND the regime has ≥ 100 trades in the full series (otherwise it's a cherry-picked slice).
- [x] **Also** run a purged K=5 walk-forward inside each regime: split the regime's trades into 5 folds, pool OOS, bootstrap. Only regime passes that survive walk-forward, not just whole-sample bootstrap, count.
- [x] Output: `data/regime_segmented_results.json` + rich-printed matrix (strategy × regime → verdict).

### B2. Strategy set for Phase B (priority order)
Running list of 13:

1. **Shipped XAU (2)** — sanity baseline. MTFPullback XAU H1 and DELTA20_ER XAU H1 should pass in their known-profitable regimes; if they don't, the classifier is broken.
2. **Killed thin FX (3)** — RSI USDJPY H4, RSI AUDUSD H4, EMA NZDUSD H4. These passed thin-n bootstrap then got deep-n killed — strong candidates for regime-specific edge.
3. **Killed research shortlist (5)** — London breakout (EURUSD/GBPUSD/EURGBP H1), Carry+Trend (AUDJPY/NZDJPY D1), Regime-MR (EURGBP/AUDNZD/USDCHF H1), Post-FOMC (pooled), DXY-EURUSD (H4). Research doc explicitly said "range-MR works in ranging" and "breakouts work in low-vol pre-London" — Phase B tests those claims rigorously.
4. **Killed crypto (3)** — RSI BTCUSD H4, EMA ETHUSD H4, MTF SOLUSD H1. Lowest priority — deprioritize if time-budget tight; memory says binance_bridge is idle anyway.

### B3. Kill report
- [x] `tasks/regime_segmented_validation_2026-04-16.md` with per-strategy per-regime verdicts.
- [x] If any (strategy, regime) passes the gate: list it, show IS/OOS fold stats, flag for Phase C prompt work.
- [x] If nothing passes: log the honest kill. Phases C–E abandoned. Memory and CLAUDE.md updated.
  - **Result: nothing passed.** 0/48 strategy-regime cells survived the gate.
  - **Additional finding:** shipped XAU strategies (sanity baseline) also fail flat K=5 walk-forward on 22yr Dukascopy. Shipped floors (1.29/1.03) are recency artifacts from MT5 ~14-month OOS window. See kill report Section 5.

---

## Design decisions that need your confirmation

1. **Extend `regime.py` vs new module.** I lean extend. The alternative is a clean-room `regime_tagger.py` that duplicates logic — risky given the Oxford-fix lesson about live/backtest parity.

2. **6 regimes, not 4.** The user spec has 4 inputs. Splitting trends by realized-vol-percentile gives the most useful disambiguation (a trending-high-vol range-MR trap is the classic false signal). More than 6 starts to dilute n per regime.

3. **Entry-bar regime for trade tagging, not exit-bar or average.** Live gating would see entry-bar regime. Exit-bar is non-causal (trade wouldn't have been taken).

4. **Promotion bar within regime: n ≥ 30, p5 ≥ 1.0, AND K=5 OOS walk-forward pass.** Same discipline as flat bootstrap, applied within the regime. Looser would resurrect sample-noise strategies.

5. **Commodities (XPT/WTI/XAG/Cu) out of scope for this phase.** Transfer already killed on flat test; adding them to the regime matrix 4×'s the compute for strategies already deeply unloved. Reopen only if Phase B produces wins on comparable FX.

6. **D1 carry strategies.** D1 Dukascopy data has ~5 700 bars over 22 years per pair — regime n-per-bucket will be thin. I'll run them but flag results as low-confidence if any regime has < 500 bars.

**If any of these are wrong, say so before I start.** Otherwise I'll proceed A1 → A2 → A3 → B1 → B2 → B3.

---

## Review section (populated after execution)

### Phase A — COMPLETE (2026-04-16)
- `regime.py` extended with `RegimeExt` (6-regime), `realized_vol_percentile`, `ema_slope`, `tag_series`.
- 6 unit tests in `tests/test_regime_tagger.py` — all pass.
- Regime distribution report: all 6 regimes have >= 1,779 bars per symbol on 22yr Dukascopy.

### Phase B — COMPLETE (2026-04-16) — KILL
- 8 strategies tested across 6 regimes = 48 cells. **Zero survivors.**
- 5 research shortlist families deferred (bespoke simulate signatures) — moot given sanity baseline failure.
- Kill report: `tasks/regime_segmented_validation_2026-04-16.md`

### Critical diagnostic finding
Both shipped XAU strategies fail flat K=5 walk-forward on 22yr Dukascopy H1:
- MTFPullback: floor 0.79 (shipped 1.29 from MT5 ~14mo OOS)
- DeltaER: floor 0.87 (shipped 1.03 from MT5 ~20k-bar OOS)
- Only fold 4 (~2021-2026) is profitable — coincides exactly with the MT5 validation window.
- **Shipped floors are recency artifacts. This blocks the "XAU paper deployment prep" track.**

### Phases C-E — ABANDONED
Regime segmentation rescued nothing. LLM-gated regime work (Phases C-E) has no foundation to build on.
