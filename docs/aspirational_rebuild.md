# AI Trading System — Implementation Guide for Claude Code

This is a working brief for Claude Code to build an AI-augmented algorithmic trading system in phases. Read this whole file before starting any phase. Do not skip phases — each one gates the next.

## Non-negotiable rules

1. **No real money until every phase passes.** All development runs on Binance testnet, MT5 demo accounts, or Alpha Vantage historical data.
2. **No lookahead bias, ever.** Signals computed at bar `t` must only use data available through bar `t`. Execution happens at bar `t+1` open.
3. **Every strategy reports honest costs.** Commissions and slippage are on by default in every backtest.
4. **No overfitting.** Parameter tuning happens on train set only. Test set is touched once at the end.
5. **Risk layer is mandatory before any live run** (demo counts). Fixed-fractional sizing, daily loss limit, max concurrent positions.
6. **LLM agents never output prices or sizes.** They output categorical labels (bullish/neutral/bearish, trend/chop/crisis, etc.) that deterministic code converts to actions.
7. **Git commit after each phase passes its acceptance criteria.** Tag each milestone.

## Stack

- Python 3.11+
- `backtrader` — primary backtesting engine
- `ccxt` — Binance live/testnet API (cleaner than python-binance)
- `MetaTrader5` — official MT5 bridge
- `alpha_vantage` or direct REST — equities + news data
- `pandas-ta` — indicators (pure Python; easier install than TA-Lib)
- `vectorbt` — fast vectorized param sweeps
- `optuna` — hyperparameter search with purged CV
- `pytest` — tests
- `pydantic` — config models
- `python-dotenv` — secrets
- `loguru` — logging
- Later: `langgraph` or `langchain` for agent orchestration; `ollama` for local LLM

## Repository layout

```
trading/
├── CLAUDE.md                   # this file
├── README.md
├── pyproject.toml
├── .env.example                # API key template; real .env is gitignored
├── .gitignore
├── config/
│   ├── settings.py             # pydantic settings loaded from .env
│   └── strategies/             # per-strategy YAML configs
├── src/
│   ├── data/
│   │   ├── binance.py          # ccxt wrapper, OHLCV fetch + cache
│   │   ├── mt5.py              # MT5 bridge
│   │   ├── alpha_vantage.py    # equities + news
│   │   └── cache.py            # parquet cache layer
│   ├── strategies/
│   │   ├── base.py             # BaseStrategy(bt.Strategy) w/ logging, sizing hooks
│   │   ├── donchian_atr.py
│   │   └── bollinger_rsi.py
│   ├── risk/
│   │   ├── sizing.py           # fixed-fractional, vol-targeted, half-Kelly
│   │   ├── limits.py           # daily loss, max positions, exposure caps
│   │   └── portfolio.py
│   ├── agents/
│   │   ├── base.py             # AgentProtocol — inputs, outputs, caching
│   │   ├── sentiment.py
│   │   ├── regime.py
│   │   └── post_trade.py
│   ├── execution/
│   │   ├── base.py             # ExecutorProtocol
│   │   ├── binance_testnet.py
│   │   └── mt5_demo.py
│   ├── backtest/
│   │   ├── runner.py           # cerebro setup with realistic defaults
│   │   ├── walkforward.py
│   │   └── metrics.py          # CAGR, Sharpe, Sortino, max DD, profit factor
│   └── live/
│       ├── scheduler.py
│       └── monitor.py
├── tests/
│   ├── test_no_lookahead.py    # CRITICAL — see Phase 1
│   ├── test_costs_applied.py
│   ├── test_risk_limits.py
│   └── test_agents.py
├── notebooks/                  # exploration only, never authoritative
└── scripts/
    ├── run_backtest.py
    ├── run_walkforward.py
    └── run_paper_trade.py
```

## Phase 0 — Scaffold (half a day)

**Goal:** working repo, env, data fetch, one dummy strategy that runs end-to-end.

Tasks:
1. `git init`, create layout above, `pyproject.toml` with pinned versions.
2. `.env.example` with placeholders: `BINANCE_TESTNET_KEY`, `BINANCE_TESTNET_SECRET`, `MT5_LOGIN`, `MT5_PASSWORD`, `MT5_SERVER`, `ALPHA_VANTAGE_KEY`, `OPENAI_API_KEY` (or `OLLAMA_HOST`).
3. `src/data/binance.py`: `fetch_ohlcv(symbol, timeframe, since, until)` using ccxt, with parquet caching in `data/cache/`. Paginate, rate-limit-aware.
4. `src/strategies/base.py`: `BaseStrategy(bt.Strategy)` with structured logging and a `size_for_trade(...)` hook that the risk layer will override.
5. `scripts/run_backtest.py` that runs a trivial buy-and-hold on BTC/USDT 1h for a fixed date range and prints metrics.

Acceptance:
- `pytest -q` passes (empty tests fine).
- `python scripts/run_backtest.py` prints CAGR, Sharpe, max DD.
- Re-running the script uses the cache (second run noticeably faster, no network).

Commit: `phase-0-scaffold`.

## Phase 1 — Honest backtest harness (1–2 days)

**Goal:** make it impossible to run a dishonest backtest.

Tasks:
1. In `src/backtest/runner.py`, centralize `build_cerebro()` that:
   - Sets commission per venue (Binance taker 0.1%, MT5 pass-through configurable).
   - Sets slippage: `cerebro.broker.set_slippage_perc(0.0005)` default.
   - Uses `cheat_on_open=False` and configures orders to execute at next bar's open.
   - Enables `runonce=False` if any indicator needs stepwise evaluation.
2. `src/backtest/metrics.py`: CAGR, Sharpe (annualized, rf=0), Sortino, max DD, Calmar, profit factor, win rate, avg win/avg loss, exposure %. Return a `BacktestResult` pydantic model.
3. **Lookahead tests (critical).** In `tests/test_no_lookahead.py`:
   - Run a strategy twice: once on full series, once on the series truncated at bar N. Compare signals up to bar N — must be identical. Any mismatch = lookahead.
   - Assert no strategy class references `self.data.close[1]` or positive offsets anywhere (AST scan).
4. `tests/test_costs_applied.py`: assert commission + slippage change P&L vs. a zero-cost run by expected magnitude.

Acceptance:
- Lookahead test passes for the dummy strategy.
- Buy-and-hold run shows realistic drag from costs.
- A deliberately-broken strategy using `close[1]` is caught by the test.

Commit: `phase-1-honest-harness`.

## Phase 2 — Two reference strategies (2–3 days)

**Goal:** one trend, one mean-reversion, both cleanly implemented.

Tasks:
1. `src/strategies/donchian_atr.py` — Donchian breakout (N-bar high/low) with ATR-based trailing stop. Parameters: `n_donchian`, `atr_period`, `atr_mult`.
2. `src/strategies/bollinger_rsi.py` — Long when price closes below lower Bollinger and RSI<30; exit at middle band or opposite signal. Parameters: `bb_period`, `bb_std`, `rsi_period`, `rsi_low`.
3. Both inherit from `BaseStrategy`, use the `size_for_trade` hook (initially: fixed 1 unit; risk layer added next phase).
4. YAML configs in `config/strategies/` for each.
5. Backtest on BTC/USDT 1h, 3+ years. Produce a markdown report per strategy in `reports/<strategy>_<timestamp>.md` with all metrics + equity curve PNG.

Acceptance:
- Both strategies run end-to-end without errors.
- Reports show metrics, trade count ≥ 50 for statistical meaningfulness.
- Strategies pass the Phase 1 lookahead test.
- Do not tune parameters yet — use sensible defaults from literature (Donchian 20, ATR 14×3; BB 20×2, RSI 14, 30/70).

Commit: `phase-2-reference-strategies`.

## Phase 3 — Walk-forward + robustness (2–3 days)

**Goal:** know whether a strategy's edge is real or curve-fit.

Tasks:
1. `src/backtest/walkforward.py`: rolling window walk-forward. Inputs: train window, test window, step. For each fold, optimize on train (optuna), evaluate on test. Output per-fold metrics.
2. **Purged K-fold support** (López de Prado style): embargo period between train and test to prevent leakage from overlapping labels.
3. Parameter robustness heatmaps: for each strategy, sweep key params ±50%; report Sharpe stability. A robust strategy doesn't have Sharpe cliffs at parameter neighborhoods.
4. Cross-asset sanity check: run BTC-tuned params on ETH/USDT and SOL/USDT, 1h. Expect degradation but not collapse.

Acceptance:
- Walk-forward report shows out-of-sample Sharpe per fold; median OOS Sharpe reported.
- Robustness heatmap saved per strategy.
- Honest conclusion recorded in `reports/phase3_summary.md`: which strategy (if any) is worth taking forward. **If neither is, do not proceed — go back to Phase 2 with new ideas.** This is the key gate.

Commit: `phase-3-walkforward`.

## Phase 4 — Risk layer (1–2 days)

**Goal:** survival. Highest-ROI phase in the whole project.

Tasks:
1. `src/risk/sizing.py`:
   - `fixed_fractional(equity, stop_distance, risk_pct=0.005)` — risk 0.5% of equity per trade, size derived from stop distance.
   - `vol_target(equity, realized_vol, target_vol=0.15)` — scale position inverse to realized vol.
   - `half_kelly(win_rate, avg_win, avg_loss)` — use with strong caveats; cap at 0.25.
2. `src/risk/limits.py`:
   - `DailyLossLimit(max_daily_drawdown_pct=0.03)` — halts new entries when breached.
   - `MaxConcurrentPositions(n=3)`.
   - `MaxGrossExposure(pct=1.0)`.
3. Wire risk layer into `BaseStrategy.size_for_trade` and into a pre-trade check that can veto orders.
4. Re-run Phase 2 strategies with risk layer on. Compare: risk-adjusted returns should improve (lower DD, possibly lower CAGR).

Acceptance:
- `tests/test_risk_limits.py` verifies circuit breakers fire correctly on synthetic equity curves.
- Updated reports show Sharpe up or flat, max DD meaningfully lower.

Commit: `phase-4-risk-layer`.

## Phase 5 — First agent: sentiment filter (2–3 days)

**Goal:** one LLM agent, used as a filter, measured rigorously.

Design constraints:
- Input: recent news headlines (Alpha Vantage News API for equities; Binance announcements RSS for crypto).
- Output: categorical label per symbol per day — `{bullish, neutral, bearish}` + confidence.
- Never outputs prices, sizes, or entries.
- Deterministic: cache responses by content hash so backtests are reproducible.
- Lookahead-safe: news timestamp must be ≤ decision bar timestamp. Enforce in code.

Tasks:
1. `src/agents/base.py`: `AgentProtocol` with `analyze(context) -> AgentOutput`. `AgentOutput` is pydantic, categorical.
2. `src/agents/sentiment.py`:
   - Pluggable LLM backend (OpenAI or local Ollama via env var).
   - Prompt with few-shot examples; system prompt forbids numerical predictions.
   - Anonymize ticker/company when feasible to reduce training-data lookahead.
   - On-disk response cache keyed by `(content_hash, model, prompt_version)`.
3. Wire the agent into a strategy as a filter: skip entries when sentiment strongly opposes trade direction. Do not let it initiate trades.
4. A/B compare: run the strategy with and without the sentiment filter over the same OOS window. Report whether filtered version has better Sharpe AND lower DD.
5. Drift/cost dashboard: log tokens per call, latency, and cost. Abort if cost per trade > a set threshold.

Acceptance:
- A/B report shows measurable improvement (or documents that it doesn't — that's a valid outcome).
- Lookahead test extended: assert no news item with timestamp > decision bar is ever passed to the agent.
- Cost per trade under budget.

Commit: `phase-5-sentiment-agent`.

## Phase 6 — Paper trading (4+ weeks, real calendar time)

**Goal:** prove backtest results hold live before any real capital.

Tasks:
1. `src/execution/binance_testnet.py`: ccxt-based executor hitting testnet. Idempotent order IDs, reconciliation loop, position state persisted to SQLite.
2. `src/execution/mt5_demo.py`: parallel for MT5 demo.
3. `scripts/run_paper_trade.py`: scheduler that runs the strategy at bar close, applies risk layer, calls agent filter, submits orders.
4. `src/live/monitor.py`: health checks, heartbeat, alerting (Discord/Telegram/email webhook) on stalls, disconnects, or drawdown breaches.
5. Daily report: fills, P&L, slippage vs. backtest expectation, any circuit-breaker trips.

Acceptance:
- 4+ weeks of continuous paper trading.
- Live Sharpe ≥ 50% of backtest Sharpe.
- Live max DD not worse than 1.5× backtest max DD.
- Zero unreconciled orders, zero silent failures.
- If live deviates badly from backtest: **do not proceed**, debug the gap (usually slippage, fills, data quality, or regime).

Commit: `phase-6-paper-trading`.

## Phase 7 — (Optional, only after 6 passes) Multi-agent expansion

Only consider this after a single-agent-filtered strategy has survived paper trading. At that point, study TradingAgents / FinRobot as reference architectures and add roles one at a time, measuring each addition the same A/B way. Candidate next agents:

1. **Regime classifier** — gates which sub-strategy runs.
2. **Post-trade analyst** — daily prose log explaining the day's trades; helps the human (you) find bugs and biases.
3. **Risk overseer** — reviews proposed orders against portfolio constraints before submission.

Avoid adding a "trader agent" that picks entries. LLMs are not reliable at that. Keep execution deterministic.

## Guardrails for Claude Code specifically

- If asked to skip Phase 1's lookahead tests, refuse.
- If asked to hide commissions to "make the backtest look better", refuse.
- If asked to wire the system to a real (non-demo) account before Phase 6 passes, refuse and explain why.
- If an LLM agent is asked to output a position size or price, refuse — route that through deterministic code.
- If the user asks for a "guaranteed profitable" strategy, explain this is impossible and offer to improve robustness instead.

## Common failure modes to watch for during implementation

- Using `self.data.close[0]` at bar open instead of `self.data.close[-1]` (previous close).
- Backtrader `cheat_on_open=True` sneaking in — disallowed.
- Forgetting that `pandas-ta` indicators can use future data if the caller isn't careful; always compute indicators on the full series and index by decision-bar.
- Agent caching keyed on symbol+date but not on prompt version — silent staleness.
- MT5 timezone mismatches (broker time ≠ UTC).
- Binance rate limits during backfill — respect ccxt's `rateLimit` or get IP-banned.
- Alpha Vantage free tier: 5 calls/min, 500/day. Cache aggressively.

## Done-definition for v1

- Two strategies pass Phase 3 (one survives walk-forward with OOS Sharpe > ~0.8 after costs).
- Risk layer active and tested.
- One sentiment agent improves (or at least doesn't harm) the best strategy.
- 4+ weeks clean paper trading on both Binance testnet and MT5 demo.
- All phases have passing tests and a written report in `reports/`.
- `README.md` documents how to reproduce every result from scratch.

That is the minimum bar before discussing real capital. Even then, start tiny.
