# ForexTrader — Working Brief for Claude Code

This document describes what the ForexTrader codebase *actually is* as of 2026-04-16. It is the source of truth for any agent working on this repo. For the aspirational greenfield rebuild plan, see `docs/aspirational_rebuild.md` — that document is a design sketch for a different project, not a description of this one.

Before editing anything non-trivial: read the "Rules that have emerged from real kills" section below. Most of them exist because a prior run violated them and cost a week of work.

---

## 1. What the current system is

### Runtime

```
runner.py (15s poll loop)
  ├── broker.py                  — routes by symbol
  │     ├── mt5_bridge.py        — forex + metals (XAUUSD)
  │     └── binance_bridge.py    — crypto (SOLUSD via Binance Futures)
  ├── paper_tracker.py           — paper ledger → data/trades.db (SQLite, WAL)
  ├── AI supervisor pipeline:
  │     calendar filter → regime detection → correlation guard → LLM scoring
  ├── LLM position monitor       — OpenAI reviews open trades
  └── Executor                   — order submission (MT5 or Binance)
```

Config: `.env` → `config.py` (pydantic). Strategy definitions: `src/forextrader/strategies.py`.

### Shipped strategies (5 entries in `ALL_STRATEGIES`)

Capital gating is implemented via `verified: bool` and `capital_weight: float` class attributes on `Strategy` (`src/forextrader/strategies.py`). Unverified strategies still compute signals (logged to ledger with `status='gated_unverified'`) but do not submit orders. Gate is enforced in `runner.py` before order submission.

| # | Strategy | Symbol | TF | Verified | Weight | MT5 Floor | MT5 n | 22yr Floor | 22yr n | Notes |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | MTFPullback | XAUUSD | H1 | ✅ | 1.0 | 1.29 | 66 | **0.79** | 698 | MT5 floor from ~14mo OOS; 22yr K=5 fails (see below) |
| 2 | DeltaER (Oxford) | XAUUSD | H1 | ✅ | 1.0 | 1.03 | 281 | **0.87** | 2660 | MT5 floor from 20k-bar single-split; 22yr K=5 fails |
| 3 | RSIMeanReversion | BTCUSD | H4 | ❌ | 0.0 | 0.39 | 173 | Killed 2026-04-16 (see below) |
| 4 | EMACrossover | ETHUSD | H4 | ❌ | 0.0 | 0.73 | 71 | Killed 2026-04-16 (see below) |
| 5 | MTFPullback | SOLUSD | H1 | ❌ | 0.0 | 0.51 | 391 | Killed 2026-04-16 (see below) |

Entries 3–5 **failed re-bootstrap 2026-04-16** through the corrected framework (commit 7846b41). All three stay `capital_weight=0.0` permanently — logged signals only, no orders. Details in `tasks/crypto_revalidation_2026-04-16.md`.

Verified XAU entry overlap is 6.8% within ±2 bars — genuinely diversified, not the same signal wearing two hats.

**22yr deep-validation warning (2026-04-16):** Both shipped XAU strategies fail K=5 walk-forward on 22yr Dukascopy H1 data. Only fold 4 (~2021-2026) is profitable — the exact window used for the MT5 validation. The MT5 floors (1.29/1.03) are recency artifacts, not deep statistical edges. See `tasks/regime_segmented_validation_2026-04-16.md` Section 5 and `data/diagnostic_xau_deep_wf.json`. This finding blocks the paper deployment prep track until a decision is made on re-scoping validation or halting deployment.

### Retired

- **2026-04-14 (deep-n bootstrap):** EMA NZDUSD (floor 1.08 → 0.49), RSI USDJPY (2.40 → 0.71), RSI AUDUSD (1.08 → 0.45). Thin-n floors were sample artifacts.
- **2026-04-15 (research shortlist):** all 5 families — London breakout, Carry+trend, Regime-MR, Post-FOMC, DXY-filtered — failed 22yr K=5 walk-forward.
- **2026-04-16 (foundation model):** Kronos-small (24.7M) showed no directional edge single-path or 20-path ensemble across 9 symbols. Don't revisit unless a fine-tuned checkpoint appears.
- **2026-04-16 (regime segmentation):** 8 strategies × 6 regimes = 48 cells, zero survivors. Regime-specific edge does not exist in any tested strategy on 22yr data. Both shipped XAU strategies also fail flat K=5 on 22yr. See `tasks/regime_segmented_validation_2026-04-16.md`.
- **2026-04-16 (crypto re-bootstrap):** All 3 shipped crypto strategies (RSI BTCUSD H4, EMA ETHUSD H4, MTF SOLUSD H1) failed K=5 walk-forward on the post-fix backtester. Point PFs 0.65 / 1.24 / 0.68; CI floors 0.39 / 0.73 / 0.51. Original commit-time PFs were artifacts of the pre-fix Oxford sweep. Crypto vertical has no verified strategy; binance_bridge kept but idle.
- **2026-04-16 (commodity transfer):** All 8 (MTFPullback | DELTA20_ER) × (XPT | Cu | WTI | XAG) pairs failed every gate. PF floors 0.43-0.81, β-residual floors 0.36-0.78 (every pair below 1.0), entry-overlap vs XAU book 27.6-45.5% (all above 25% cap). β values: XAG 1.50, XPT 1.18, Cu 0.42, WTI 0.21. XAU parameters are XAU-specific, not a universal metals/commodities edge. Do not re-tune per the kill-on-fail rule. See `tasks/commodity_transfer_2026-04-16.md`.
- **2026-04-17 (H1 COT positioning contrarian):** 18 (symbol, variant) cells. Max floor 0.842 (EURUSD h4trend). ρ pre-check surfaced real but weak positioning correlation on metals/BTC (|ρ| up to 0.113 XPT), too weak to clear cost + bootstrap CI. See `tasks/h1_cot_validation_2026-04-17.md`.
- **2026-04-17 (H2 variance risk premium):** 4 cells (XAU/EUR/WTI/BTC with FRED IV proxies GVZ/VIX/OVX). All |ρ| ≤ 0.015 (below pre-check gate). Only BTC had usable n (191); floor 0.708. FRED IV too coarse a proxy for per-asset vol. See `tasks/h2_vrp_validation_2026-04-17.md`.
- **2026-04-17 (H3 cross-asset risk composite):** 6 cells. Max floor **0.992 (XAUUSD risk-on)** — multiple-comparison noise across 55-cell sprint, not a near-promotion candidate. 5/6 ρ signs correct but |ρ|<0.05 everywhere. See `tasks/h3_risk_composite_validation_2026-04-17.md`.
- **2026-04-17 (H4 session momentum):** 24 cells (8 symbols × 3 variants: london_breakout / ny_momentum / overnight_fade). Max floor **0.99 (EURUSD overnight_fade)** — multiple-comparison noise. `ny_momentum` universal loser (all symbols 0.58–0.96). `london_breakout` near-universal loser (only USDJPY reached PF 0.99). See `tasks/h4_session_validation_2026-04-17.md`.
- **2026-04-17 (H5 crypto funding contrarian):** 3 cells (BTC/ETH/SOL, Binance Futures funding 2019/2020→2026-04-17 after pagination fix in `scripts/h5_crypto_funding.py`). Max floor 0.424. ETH (ρ=+0.055) and SOL (ρ=+0.031) showed WRONG sign — funding is now momentum, not contrarian, in 2020+ crypto. Only BTC preserved contrarian tilt (ρ=-0.041) and was too weak. See `tasks/h5_crypto_funding_validation_2026-04-17.md`.
- **2026-04-17 (sprint synthesis):** 0 / 55 cells survived across H1–H5. See `tasks/final_research_synthesis_2026-04-17.md`. §5 shipped-XAU decision remains unresolved — this sprint did not move it.
- **2026-04-17 (Track 2, ECN cost re-run):** All 51 H1–H5 killed cells re-bootstrapped with IC Markets / Pepperstone raw-spread costs (table in `src/forextrader/instruments_ecn.py`, ~32–61% cost reduction vs retail). Exactly **1 cell flipped**: H4 `overnight_fade` EURUSD (std floor 0.975 → ECN 1.019, n=437). Marginal pass at cost-only-flip level; not a standalone edge. Every other kill held, including the XAU H1 COT families. Cost structure is NOT the binding constraint on H1/H4 at retail spreads. See `tasks/track2_results_2026-04-17.md`.
- **2026-04-17 (Track 3, weekly/monthly timeframe re-test):** 18 cells (9 COT weekly, 6 risk-composite weekly, 3 VRP monthly). **0 passers under the n≥30/floor≥1.0 gate.** Flagged but sub-n outliers worth recording: cot_weekly XAUUSD (PF 6.06, floor 2.20, n=17), cot_weekly XAGUSD (PF 4.61, floor 0.63, n=11), vrp_monthly XAUUSD/GVZCLS (PF 3.06, floor 0.84, n=7). These are sample-size-limited by the frequency, not PF collapses. Added `min_slice_bars` parameter to `research_harness.k_fold_signal_backtest` (default 500 for H1 → configurable to 80 for weekly/monthly). See `tasks/track3_results_2026-04-17.md`.
- **2026-04-17 (Track 1, LLM trading agent):** Live and logging on the Vantage MT5 demo (demo == paper, see §2 Deployment policy). Claude Opus 4.7 proposer in `src/forextrader/agents/trading_agent.py` with strict tool-use schema and deterministic validator (`decision_validator.py`). 15-min loop (`scripts/run_trading_agent_loop.py`) + outcome reporter (`scripts/agent_performance_report.py`). Approved proposals execute on the demo server; SQLite (`data/agent_positions.db`) mirrors MT5 state with broker_ticket. Promotion gate (before moving to LIVE-money): hit_rate × (avg_win/avg_loss) > 1.0 after ≥100 resolved proposals. See `tasks/track1_status_2026-04-17.md`.

### Tooling

**Bootstrap / validation:**
- `scripts/bootstrap_pf.py` — 2000-resample PF CI for any ALL_STRATEGIES entry.
- `scripts/bootstrap_pf_deep.py` — 22yr Dukascopy K=5 walk-forward with costs.
- `scripts/sweep_oxford_*.py`, `scripts/bootstrap_oxford.py` — Oxford sweep family (post commit 7846b41).
- `scripts/compare_oxford_vs_live.py` — sweep-vs-live drift checker.
- Family-specific bootstraps: `bootstrap_carry_trend.py`, `bootstrap_regime_mr.py`, `bootstrap_dxy_eurusd.py`, `bootstrap_post_fomc.py`.

**Data:**
- `data/dukascopy/*_H1.parquet`, `*_H4.parquet` — 22yr FX/metals bars.
- `data/trades.db` + WAL — SQLite paper/live ledger.
- `external/Kronos/` — cloned model repo (killed, kept for reference).

---

## 2. Rules that have emerged from real kills

Each of these cost real work. Honor them.

### Statistical discipline

- **Never promote on n < 30.** The 2026-04-14 deep-n bootstrap crushed three thin-n strategies whose original floors looked great. PF 3+ on n<15 is almost always sample noise — always bootstrap CI before trusting.
- **Deduct `get_total_cost_pips(symbol)` before any PF bootstrap.** On FX (4–6 pip moves, 1.5–2.5 pip cost), gross-pips optimism flips PF < 1. Only XAU has enough per-trade margin to survive 4-pip cost (~79 pips/trade).
- **When grid-searching, require BOTH IS PF ≥ 1.2 AND OOS PF ≥ 1.3.** OOS-alone is gameable. The MIN_IS_PF=1.2 guard in `optimize_frequency.py` produced 0/1700 passes — that's a feature, not a bug.
- **Kill failing candidates. Do not iterate them.** The EMA/RSI trap (2026-04-14) was re-tuning until a grid square passed; those squares were noise. Research shortlist 2026-04-15 applied the kill-on-fail rule and prevented five false positives from shipping.

### Entry semantics

- **Backtest entries must use `close[i]` + edge-trigger semantics, not next-bar-open + level-triggers.** This was the Oxford sweep bug (pre-commit 7846b41) that let 80/225 crypto combos pass sweep but fail live by −29% to −62%. Post-fix: sweep PF and live PF agree within a few percent on XAU/crypto/FX.
- **MTFPullback requires `h4_df=` parameter.** Without it the backtester computes `n=0` trades silently (see `backtester.py` line 576–578). Every sweep or bootstrap touching MTFPullback must fetch H4 bars and pass them.

### Risk and sizing

- **Trailing stops are not a free win.** Sweep on EMA NZDUSD crushed floor 0.73 → 0.22–0.47. DELTA20 XAU was unaffected because trades exit on TP/SL faster than trail activation. Do not enable trailing on any shipped strategy without a strategy-specific sweep proving it helps.
- **Don't size off point-estimate PF.** DELTA20_ER's point PF looks good but the CI floor is 1.03 — half-Kelly the floor, not the point.
- **LLM agents never output prices or sizes.** Categorical outputs only; deterministic code converts.

### Deployment policy

- **The MT5 demo account IS paper trading.** (Vantage demo, login 24856673, 100k EUR, 1:500.) For this project, "paper" means "no real money at risk" — the demo server holds positions, marks them out, and applies realistic broker execution (slippage, requotes, fill prices, session hours). It is strictly better paper data than a local SQLite mark-out. The promotion gate (hit_rate × avg_win/avg_loss > 1.0 after ≥100 resolved) applies before switching to a **LIVE-money** account, not before switching the ledger from SQLite to MT5 demo.
- **What this means operationally:** The LLM agent's forward-test monitoring phase (Track 1) runs on the MT5 demo — proposals execute on the demo server, positions are recorded with their MT5 ticket, and resolution comes from demo fills rather than parquet mark-outs. The local SQLite paper ledger (`data/agent_positions.db`) mirrors the demo state; MT5 is source of truth for fills.
- **What this does NOT mean:** This policy does not relax the promotion gate, the n≥30 / floor≥1.0 rule, or any statistical discipline. It only clarifies that running the loop against a demo server counts as "paper" for purposes of what needs to be cleared before deployment.

### Tooling and platform

- **All script output must redirect to E:** (`> E:/...path.../log 2>&1`). C: drive is chronically near-full and Claude Code background task outputs live there.
- **Use `python -u`** for unbuffered output when redirecting on Windows (block-buffers otherwise).
- **Use `cmd //c "robocopy ..."`** not bash robocopy — bash on Windows misinterprets /E and other flags as paths.
- **Binance Futures testnet/sandbox is gone** (ccxt `NotSupported` on `set_sandbox_mode`). For data-only sweeps, instantiate `ccxt.binanceusdm()` directly without auth; public REST OHLCV needs no keys.
- **`binance_bridge.get_rates_range` expects tz-NAIVE datetimes** (ValueError at line 162 otherwise).

### Foundation-model rule

- **Don't wire a foundation time-series model as a direction predictor without fine-tuning and rigorous validation.** Kronos-small tested across 9 symbols, 2 sample-count regimes, produced no directional edge. Pattern-completion models aren't forecasters. Same rule applies to any future generative k-line model unless a project-specific fine-tune has been validated through the deep-n bootstrap framework.

---

## 3. Gaps between current system and best practice

These are places the codebase is still ad-hoc. Document them honestly so future work can close them.

- **Purged K-fold embargo: parameter exists, default is 0.** `bootstrap_pf_deep.py` now accepts `embargo_bars` (module-level `EMBARGO_BARS`, default 0 for backcompat). Recommended value `max(5, 2*label_horizon)` — set it per-strategy when a future candidate cuts close. All recent kills failed at the OOS-PF floor so the embargo is not currently load-bearing.
- **Daily/weekly drawdown circuit breaker — SHIPPED 2026-04-16.** `src/forextrader/drawdown_breaker.py` (2% daily / 5% weekly off UTC-day and ISO-week baselines, SQLite-persisted, wired into `runner.py` before risk_guard). Half-Kelly off lower CI floor capped at 0.5% in `risk.py` (both XAU strategies bind at cap). 10 unit tests in `tests/test_drawdown_breaker.py`. Ready for XAU paper deployment.
- **Strategy configs are Python constructor args, not pydantic YAML.** Parameters are not round-trippable from disk; you can't diff or version them independently of code. Not urgent, but future param-sweep tooling would benefit.
- **`Strategy.analyze` returns a `Signal` dataclass, not a backtrader bar-stream.** The custom backtester (`backtester.py`) is purpose-built. This is fine for the sweep/live path but complicates integration with mature libraries (vectorbt, backtrader). Don't switch unless there's a compelling reason — the current harness is trusted post-Oxford-fix.
- **AST lookahead scan — SHIPPED 2026-04-16.** `tests/test_no_lookahead.py` walks `strategies.py` AST for `.shift(-N)`, `.iloc[i + positive]`, and `self.data.<series>[positive]` patterns. Includes a self-test that seeds each leak type and verifies the scanner catches them.
- **Paper trading is not gated by Oxford-fix verification.** The 3 unverified crypto strategies were gated at capital_weight=0 as of 2026-04-16 (see strategies.py `_VERIFIED_ALLOCATIONS`), so they log signals but don't take positions until re-bootstrap passes.
- **Cost model is static, not ad-valorem.** `instruments.py` was corrected for crypto 2026-04-15 (BTC 60, ETH 4, SOL 0.3 pips) but the sweep vs live drift has a residual 15–30% from static-vs-ad-valorem cost mismatch. Worth fixing if a borderline strategy appears.

---

## 4. Do / don't

### Do

- Run scripts autonomously; redirect output to `E:/...` not `C:/...`.
- Update memory (`C:/Users/user/.claude/projects/E--Projects/memory/`) after corrections or validated approaches.
- Gate new strategies at `capital_weight=0.0` until they pass bootstrap.
- Write kill reports in `tasks/<family>_validation_YYYY-MM-DD.md` when a candidate fails.

### Don't

- Don't relax the promotion bar (n≥30, floor≥1.0, post-cost) to "get more trades". The frequency problem is real but 0/1700 is the honest answer.
- Don't rebuild per `docs/aspirational_rebuild.md`. Port disciplines across, don't greenfield.
- Don't revisit Kronos or any generative model as a direction predictor. Move on.
- Don't hunt new edge families while a research track is open. One question at a time.

---

## 5. Current open tracks (2026-04-17)

1. ~~Re-bootstrap the 3 unverified crypto strategies.~~ **Done 2026-04-16, all 3 killed.** See `tasks/crypto_revalidation_2026-04-16.md`.
2. ~~Commodity transfer research (XAG/XPT/WTI/Cu).~~ **Done 2026-04-16, all 8 pairs killed.** See `tasks/commodity_transfer_2026-04-16.md`.
3. ~~**XAU-only paper deployment prep.**~~ **BLOCKED 2026-04-16.** 22yr K=5 walk-forward diagnostic found both shipped XAU strategies have floor < 1.0 on deep data (MTF 0.79, DeltaER 0.87). Shipped floors (1.29/1.03) came from MT5 ~14-month OOS window — the only profitable period in 22yr. Deploying with half-Kelly sized off floors that don't replicate is unsound. See `tasks/regime_segmented_validation_2026-04-16.md` Section 5.
4. ~~Regime-segmented validation (Phases A+B).~~ **Done 2026-04-16, KILL.** 0/48 regime-strategy cells passed. Phases C-E (LLM regime gating) abandoned — no foundation to build on.
5. **DECISION NEEDED: Shipped XAU strategy status.** Options: (a) Re-scope validation to modern XAU market (~2015+) with explicit limited-depth acknowledgment, or (b) Accept strategies as unvalidated on deep data and halt deployment until a strategy with genuine 22yr edge is found. The fold-4-only-profitable pattern is the textbook signature of a curve-fit.
6. ~~Three-track research (agent + ECN re-run + weekly/monthly).~~ **Executed 2026-04-17.** Track 1 (LLM agent) is live and logging proposals; needs 5–8 weeks to reach ≥100 resolved. Track 2 (ECN re-run) found 1 marginal flip (H4 overnight_fade EURUSD, floor 1.019, conditional on broker switch). Track 3 (weekly/monthly) found 0 passers but 2 sample-size-ceiling outliers worth recording (XAU COT weekly floor 2.20, XAU VRP monthly floor 0.84). See `tasks/track{1_status,2_results,3_results}_2026-04-17.md`.
7. **OPEN: Track 1 forward-test monitoring on MT5 demo.** Run the loop against the Vantage demo account (see §2 Deployment policy — demo == paper). Weekly-run `scripts/backfill_dukascopy.py` + `scripts/agent_performance_report.py`. Assess promotion gate (hit_rate × avg_win/avg_loss > 1.0, n≥100 resolved) before moving the agent to a LIVE-money account.

See `tasks/system_summary_2026-04-16.md` for the full snapshot these plans were sourced from.
