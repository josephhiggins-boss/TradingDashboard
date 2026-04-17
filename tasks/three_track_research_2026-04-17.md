# Three-track research plan (2026-04-17)

## Context

0/55 hypotheses survived the autonomous sprint. 0/48 regime cells before that. Both shipped XAU strategies failed 22yr deep validation. The signal-based approach on H1/H4 with current cost structure is exhausted.

Three parallel tracks to test whether edge exists under different assumptions.

---

## Track 1: AI agent — discretionary-systematic hybrid (forward-test only)

### What this is

An LLM agent that reads current charts, news, macro data, and sentiment to propose trades in real-time. NOT backtestable — validated by forward paper trading over 3+ months with 100+ logged decisions.

### Why this might work where signals failed

Rigid signals require the same pattern to work across decades. A discretionary agent adapts to current conditions: it can recognize "this is a news-driven move, not a technical setup" or "positioning is extreme, fade despite the trend." The edge (if real) is contextual judgment, not fixed rules.

### Architecture

```
Live data feeds (every 15 min)
  ├── Price data (MT5 / Binance via ccxt) — last 200 bars H1 + H4 + D1
  ├── News feed (Alpha Vantage News API / Binance announcements)
  ├── Macro context (FRED: VIX, DXY, yields, credit spread — daily)
  ├── COT positioning (weekly, from CFTC — already fetched in H1 sprint)
  └── Crypto: funding rates, OI (Binance API — already fetched in H5 sprint)
          │
          ▼
  LLM Agent (OpenAI or Claude API)
    - System prompt: strict rules (see below)
    - Receives: anonymized multi-timeframe chart summary, news digest,
      macro snapshot, positioning data
    - Outputs: structured JSON decision (see schema below)
          │
          ▼
  Decision validator (deterministic code)
    - Checks: stop/target defined? Risk within limits? Not in drawdown halt?
    - Rejects malformed or oversized proposals
          │
          ▼
  Paper execution (MT5 demo / Binance testnet-equivalent)
    - Logs everything: thesis, entry, stop, target, hold time, outcome
          │
          ▼
  Performance tracker
    - Running hit rate, PF, Sharpe, max DD
    - Weekly summary report
    - 3-month review gate
```

### Agent system prompt (core rules)

```
You are a trading analyst. You review market data and propose trade ideas.

RULES:
1. Output ONLY structured JSON. No prose, no explanations outside the JSON.
2. Every proposal MUST include: symbol, direction (long/short), entry_price,
   stop_loss, take_profit, position_size_pct (max 0.5%), thesis (1-2 sentences),
   confidence (low/medium/high), hold_horizon (hours or days).
3. You may also output {"action": "no_trade", "reason": "..."} — this is valid
   and expected most of the time. Not every bar needs a trade.
4. NEVER output a trade without a stop_loss. Hard requirement.
5. Risk:reward must be >= 1.5 (distance to TP >= 1.5x distance to SL).
6. Max concurrent positions: 3 across all symbols.
7. You will NOT see dates, exchange names, or any info that would identify
   the current time period if you were in a backtest. Your decisions must be
   based on the PATTERN, not on memory.
8. Confidence calibration: "high" means you would risk 0.5% of account.
   "medium" = 0.25%. "low" = 0.1%. The validator enforces this.
```

### Agent output schema

```json
{
  "action": "trade",
  "symbol": "EURUSD",
  "direction": "short",
  "entry_price": 1.0943,
  "stop_loss": 1.0985,
  "take_profit": 1.0870,
  "risk_pct": 0.25,
  "confidence": "medium",
  "thesis": "Price rejected weekly resistance at 1.0950 with bearish engulfing on H4. DXY strengthening on risk-off sentiment. COT shows EUR commercials net-short at 2yr extreme.",
  "hold_horizon": "2-5 days",
  "invalidation": "Break and close above 1.0990 on H4"
}
```

### Symbols for Track 1

All symbols in the asset universe. Agent reviews all, trades whichever it has conviction on.

Forex: EURUSD, GBPUSD, USDJPY, AUDUSD, NZDUSD, USDCAD, USDCHF, EURGBP, EURJPY, GBPJPY
Metals: XAUUSD, XAGUSD
Crypto: BTCUSDT, ETHUSDT, SOLUSDT

### Implementation for Claude Code

1. Create `src/forextrader/agents/trading_agent.py`:
   - `TradingAgent` class with `propose_trade(market_snapshot) -> TradeProposal | NoTrade`
   - Market snapshot builder: pulls price data (MT5/ccxt), news (Alpha Vantage), macro (cached FRED), COT (cached), crypto signals (cached)
   - Anonymization: strip dates from news (replace with "recent"), normalize prices
   - Pluggable LLM backend (OpenAI / Claude / Ollama)

2. Create `src/forextrader/agents/decision_validator.py`:
   - Validates JSON schema
   - Checks risk:reward >= 1.5
   - Checks position_size within confidence-based limits
   - Checks drawdown breaker status
   - Checks max concurrent positions
   - Rejects or adjusts non-compliant proposals

3. Wire into `runner.py` as an additional signal source:
   - Agent runs on a slower cycle (every 15 min or every H1 bar, not every 15s tick)
   - Agent proposals go through the same capital gating as strategy signals
   - Initially: `verified=False, capital_weight=0.0` — log proposals but don't execute
   - After 100+ proposals logged on paper: review hit rate and PF, decide whether to promote

4. Create `scripts/agent_performance_report.py`:
   - Reads agent proposal log from trades.db
   - Computes: hit rate, avg win/loss, PF, Sharpe, max DD, confidence calibration (are "high" confidence trades actually better?), per-symbol breakdown
   - Weekly auto-report to `data/agent_reports/`

### Validation gate (3-month forward test)

After 100+ proposals (expect ~1-3 per day across all symbols = 100 in ~5-8 weeks):
- Hit rate × (avg_win / avg_loss) > 1.0 after costs → PASS (promote to paper execution with capital_weight > 0)
- Hit rate × (avg_win / avg_loss) <= 1.0 → FAIL (the agent has no edge, kill)
- Confidence calibration: "high" confidence trades must have higher hit rate than "low" confidence. If not, the agent can't assess its own certainty → structural problem.

---

## Track 2: Re-test killed candidates with lower cost assumptions

### Rationale

Many killed candidates had PF floors of 0.7-0.95 — close to 1.0 but cost-killed. If execution costs were 50% lower (ECN raw spread broker), some might survive.

### Realistic lower-cost assumptions

| Symbol class | Current cost (pips) | ECN estimate (pips) | Source |
|---|---|---|---|
| FX majors (EUR/GBP/JPY) | 1.5-2.0 | 0.5-0.8 | IC Markets, Pepperstone raw |
| FX minors (AUD/NZD/CAD/CHF) | 2.0-2.5 | 0.8-1.2 | Same |
| FX crosses (EURGBP etc) | 2.5-3.0 | 1.0-1.8 | Same |
| XAUUSD | 4.0 | 1.5-2.5 | Same |
| Crypto | varies | 0.06-0.08% taker | Binance VIP tier |

### Implementation for Claude Code

1. Create `src/forextrader/instruments_ecn.py` — copy of `instruments.py` with ECN cost assumptions.
2. Re-run EVERY killed hypothesis (H1-H5 from the autonomous sprint + the original 5 indicator families + regime cells) with the ECN cost model. Use the exact same bootstrap scripts, just swap the cost function.
3. This is a pure re-run — no new strategies, no new data, just lower costs. Should be fast (~1 day of compute).
4. Report: which (strategy, symbol) pairs flip from FAIL to PASS at ECN costs?
5. For any that pass: note that this requires actually switching to an ECN broker. The result is conditional on execution improvement, not just a strategy change.

### Kill criteria

If zero candidates flip to PASS even at ECN costs, the cost structure is not the binding constraint — the signals genuinely have no edge. Track 2 killed.

---

## Track 3: Weekly/monthly timeframes (lower frequency, larger moves)

### Rationale

All testing has been on H1/H4 (intraday to multi-day). At those horizons, a 2-pip cost on a 6-pip expected move kills everything. On weekly bars, expected moves are 100-300+ pips on FX and 5,000-20,000 pips on BTC. The same 2-pip cost becomes 1% of the move instead of 30%.

### What to test

Re-run the three most promising signal families on weekly bars:

1. **COT weekly**: This is the NATURAL frequency for COT data (published weekly). The H1 sprint forced a weekly signal through an hourly execution — wrong. Test: enter Monday open when COT flips, hold until COT flips back or stop. Expect 5-15 trades per year per symbol × 20 years = 100-300 trades. Good n, large moves per trade.

2. **Risk composite weekly**: Daily composite averaged to weekly. Enter on weekly close when composite crosses threshold. Hold for 1-4 weeks. Same frequency logic — the macro data that drives the composite moves on weekly/monthly timescales.

3. **VRP monthly**: IV/RV ratio is most stable on 30-day windows. Mean-reversion entries when monthly IV/RV ratio exceeds 1.3. Hold for 2-4 weeks. Very low frequency but large expected moves.

### Symbols

All symbols with weekly data available:
- Forex: all 13 pairs (Dukascopy weekly from H1 aggregation)
- Metals: XAUUSD, XAGUSD (Dukascopy)
- Crypto: BTC, ETH, SOL (from ~2017-2020)

### Implementation for Claude Code

1. Create `scripts/bootstrap_weekly.py` — variant of `bootstrap_pf_deep.py` that operates on weekly bars.
   - Aggregate H1 bars to weekly OHLCV (Monday open → Friday close).
   - Walk-forward K=5 on weekly bars (each fold = ~4 years on 22yr data).
   - Cost is applied once per round-trip (entry + exit), same `get_total_cost_pips` — but now cost-to-move ratio is tiny.
2. Build weekly signal generators:
   - `signals/cot_weekly.py`: COT z-score → direction. Entry on Monday open. Stop: 2× ATR(weekly, 14). Target: 3× ATR(weekly, 14).
   - `signals/risk_composite_weekly.py`: weekly composite → risk-on / risk-off bias. Same entry/stop/target logic.
   - `signals/vrp_monthly.py`: IV/RV ratio on monthly window → mean-reversion entries when elevated. Entry on first day of signal, hold up to 4 weeks.
3. Run bootstrap on all (signal, symbol) pairs. Standard promotion bar: n >= 30, p5 floor >= 1.0 after costs.

### Important notes

- **n will be lower** at weekly frequency. 20 years × 10 trades/year = 200 trades for a moderately active strategy. Some symbols will be sparser. Enforce n >= 30 strictly.
- **Walk-forward folds will have fewer trades per fold.** May need K=3 instead of K=5 for sparse strategies.
- **Transaction costs are proportionally much smaller** — this is the whole point. A strategy that shows PF 0.9 on H1 might show PF 1.3 on weekly because the same edge isn't being eaten by costs.

### Kill criteria

If zero (signal, symbol) pairs pass on weekly bars, the signals genuinely have no predictive power at any frequency. Combined with the H1/H4 kills, this would be a comprehensive negative result across all tested timeframes.

---

## Coordination between tracks

- **Track 1 (agent)** starts immediately and runs continuously — it's forward-only, no compute bottleneck.
- **Track 2 (lower costs)** and **Track 3 (weekly)** can run in parallel — they use different scripts and don't compete for the same compute.
- Results from Track 2/3 inform Track 1: if weekly COT shows edge on certain symbols, the agent can weight those symbols more heavily in its proposals.

## For Claude Code

Priority order:
1. Build the trading agent infrastructure (Track 1) — get it logging proposals on paper ASAP. The sooner it starts, the sooner we have 100 proposals to evaluate.
2. While the agent is running: execute Track 2 (re-run with ECN costs) and Track 3 (weekly timeframes) in sequence.
3. Write results for each track in `tasks/track{1,2,3}_results_YYYY-MM-DD.md`.
4. After Track 2 and 3 complete: update CLAUDE.md with findings.
5. After Track 1 accumulates 100+ proposals (~5-8 weeks): run `agent_performance_report.py` and surface results.

## Success definition

At least ONE of:
- Track 1 agent achieves hit_rate × R:R > 1.0 over 100+ forward proposals
- Track 2 produces at least one (strategy, symbol) pair that passes at ECN costs
- Track 3 produces at least one (strategy, symbol) pair that passes on weekly bars

If all three fail, we've comprehensively tested: 5 indicator families, 6 regimes, 5 alternative data sources, across 3 cost structures, across 3 timeframes, plus a discretionary AI agent. That IS the answer — and it's a valid and valuable one.
