# ForexTrader — System Summary (2026-04-16)

## Where the code lives

- **Repo:** `E:/Projects/ForexTrader` (branch `cursor/forex-trader-bot`, local-only, no remote)
- **Dashboard:** `D:/Projects/TradingDashboard` (separate, not a git repo)
- **Note:** Moved from E: to D: on 2026-04-11 after E: drive was formatted.

## Runtime architecture

```
runner.py (15s poll loop)
  ├── broker.py                  — routes by symbol
  │     ├── mt5_bridge.py        — forex + metals (XAUUSD)
  │     └── binance_bridge.py    — crypto (SOLUSD via Binance Futures)
  ├── paper_tracker.py           — paper ledger → data/trades.db (SQLite)
  ├── AI supervisor pipeline:
  │     calendar filter → regime detection → correlation guard → LLM scoring
  └── LLM position monitor       — OpenAI reviews open trades
```

Config: `.env` → `config.py` (pydantic). Strategy definitions: `src/forextrader/strategies.py`.

## Shipped strategies (5 in ALL_STRATEGIES)

### Bootstrap-verified (trustworthy)

| # | Strategy | Symbol | TF | OOS PF | 90% CI floor | n | Notes |
|---|---|---|---|---|---|---|---|
| 1 | MTF Pullback | XAUUSD | H1 | 2.11 | **1.29** | 66 | Statistically robust |
| 2 | DELTA20_ER (Oxford) | XAUUSD | H1 | — | **1.03** | 281 | +16,471 pips, 35.6% WR, WR×R:R survives costs |

Params:
- **MTF**: rsi_low=25, rsi_high=60, pullback_atr=1.0, sl=1.5 ATR, tp=4.0 ATR
- **DELTA20_ER**: er_w=10, er_high=0.30, er_low=0.10, sl=1.5 ATR, tp=3.0 ATR

Entry overlap: 6.8% within ±2 bars → genuinely diversified, not the same signal.

### Unverified (still shipped, claimed figures only)

| # | Strategy | Symbol | Claimed PF | n | Status |
|---|---|---|---|---|---|
| 3 | RSI MR | BTCUSD | 1.78 | 41 | not bootstrapped |
| 4 | EMA 5/21 | ETHUSD | 1.16 | — | weak, not bootstrapped |
| 5 | MTF Pullback | SOLUSD | 1.31 | 66 | not bootstrapped |

Caveat: the Oxford crypto sweep (2026-04-15) showed **11 blessed candidates failed live revalidation −29% to −62%** before the entry-semantics fix. These 3 were picked pre-fix; claimed PFs are suspect until re-run through the corrected framework.

## What was killed

### Retired 2026-04-14 (Phase 3 deep-n bootstrap, 22yr Dukascopy K=5 folds)

| Strategy | Original floor | Deep-n floor | Folds losing |
|---|---|---|---|
| EMA NZDUSD | 1.08 | **0.49** | 4/5 |
| RSI USDJPY | 2.40 | **0.71** | 3/5 |
| RSI AUDUSD | 1.08 | **0.45** | — |

Lesson: thin-n floors (n=11–14) were sample artifacts. Rule in place: never promote on n<30.

### Research shortlist killed 2026-04-15 (all 5 failed promotion bar)

| # | Family | Symbols | Pooled p5 | Kill reason |
|---|---|---|---|---|
| 1 | London breakout H1 | EURUSD/GBPUSD/EURGBP | 0.73 | WR 37–41% insufficient for R:R ~1.67 after costs |
| 2 | Carry + trend D1 | AUDJPY/NZDJPY | 0.92 | Edge is carry not trend; NZDJPY broken |
| 3 | Regime-MR H1 | EURGBP/AUDNZD/USDCHF | 0.47 | ADX>25 exit fires after adverse excursion |
| 4 | Post-FOMC vol MR H1 | USDJPY/EURUSD/XAUUSD | 0.48 | XAU trends post-FOMC; counter-trend fade wrong direction |
| 5 | DXY-filtered H4 | EURUSD | 0.72 | DXY filter worse than plain 50-EMA (tautology); Donchian structurally negative |

### Kronos foundation model killed 2026-04-16

Tested shiyu-coder/Kronos-small (24.7M params) across 9 symbols / 3 asset classes:

| Phase | Setup | Pooled accuracy | Best symbol | Worst symbol |
|---|---|---|---|---|
| 1 | sample_count=1, n=100/sym | ~45% | ETH 50% | AAPL 41% |
| 2 | sample_count=20 ensemble, n=30/sym | 45% | BTC 53%, corr=+0.22 | SPY 40%, corr=−0.28 |

Ensemble averaging did not recover signal. Model oriented toward pattern/level completion, not direction. Do not revisit unless a fine-tuned checkpoint appears.

## Tooling (validated 2026-04-15)

### Bootstrap / validation
- `scripts/bootstrap_pf.py` — 2000-resample PF CI for any ALL_STRATEGIES entry
- `scripts/bootstrap_pf_deep.py` — 22yr Dukascopy K=5 walk-forward bootstrap
- `scripts/bootstrap_oxford.py`, `sweep_oxford_*.py` — Oxford signal sweep (entry-semantics fixed commit `7846b41`)
- `scripts/compare_oxford_vs_live.py` — sweep-vs-live drift checker
- Custom bootstraps per research family: `bootstrap_carry_trend.py`, `bootstrap_regime_mr.py`, `bootstrap_dxy_eurusd.py`, `bootstrap_post_fomc.py`

### Kronos probes (all failed, kept for reference)
- `scripts/kronos_smoke.py` — single prediction benchmark (7.3s CPU)
- `scripts/kronos_direction_test.py` — 6 FX symbols, sc=1
- `scripts/kronos_direction_test_native.py` — 6 equity+crypto, sc=1
- `scripts/kronos_one_symbol.py` — CLI single-symbol, sc=1 (parallelization)
- `scripts/kronos_ensemble_test.py` — CLI single-symbol, sc=20 (ensemble)

## Data assets

- `data/dukascopy/*_H4.parquet` and `*_H1.parquet` — 22yr FX/metals bars, local
- `data/trades.db` — SQLite paper/live ledger
- `external/Kronos/` — cloned foundation model repo (killed, kept for reference)
- `data/kronos_dir_*.json`, `data/kronos_ens_*.json` — Kronos test artifacts

## Known limitations / gotchas

1. **Frequency problem unresolved.** Portfolio trades ~28/month. Param-grid approaches exhausted (0/1700 combos passed with IS PF ≥ 1.2 + OOS PF ≥ 1.3 guard).
2. **Binance Futures testnet is gone** (ccxt `NotSupported` on `set_sandbox_mode`). Use public REST without auth for data-only sweeps.
3. **`binance_bridge.get_rates_range` expects tz-NAIVE datetimes** — passing tz-aware raises at line 162.
4. **MTFPullback needs `h4_df=` parameter** — silently produces n=0 otherwise.
5. **`get_total_cost_pips(symbol)` must be deducted** before any PF bootstrap. On FX (4–6 pip moves, 1.5–2.5 pip cost), gross-pips optimism flips PF<1 reality.
6. **Trailing stops are not a free win** on shipped strategies. Sweep hurt EMA NZDUSD by 35–70%; DELTA20 XAU unaffected.
7. **Script output must redirect to D:** (`> D:/… 2>&1`). C: is chronically near-full.
8. **Use `python -u`** for unbuffered output when redirecting on Windows.

## `CLAUDE.md` at repo root

The `E:/Projects/ForexTrader/CLAUDE.md` file describes a **greenfield rebuild plan** (phased: scaffold → honest harness → reference strategies → walk-forward → risk layer → sentiment agent → paper trading → multi-agent). This is *aspirational* — it does not describe the current system. Current system was built ad-hoc pre-CLAUDE.md and has different architecture (pandas-ta/custom indicators vs backtrader, no pydantic strategy configs, no LangGraph agents, etc.).

Decision pending: fresh-start per CLAUDE.md phases, or continue iterating on the current codebase.

## Strategic fork (unresolved)

After killing 5 shortlist candidates + Kronos, trustworthy set is **XAUUSD-only**. Options:

- **(a) Expand proven XAU edge** — try MTF Pullback / DELTA20_ER on silver (XAGUSD), platinum (XPTUSD), oil (WTI), copper. Same mechanical edge may transfer within commodity complex.
- **(b) Accept gold-only portfolio** — 2 diversified strategies at trustworthy floors, ~28 trades/month, ship real capital gradually.
- **(c) Commission new research** with fundamentally different edge sources not yet tried: microstructure (orderbook imbalance), cross-asset (risk-on/off proxy), calendar-anomaly pooled portfolios.
- **(d) Rebuild per CLAUDE.md** — wipe and restart on backtrader + proper phase gating.

No decision made. Next move requires user input.
