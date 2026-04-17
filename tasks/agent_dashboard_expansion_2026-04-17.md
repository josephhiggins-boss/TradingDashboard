# Full-autonomy AI agent + dashboard expansion (2026-04-17)

## Goal

Turn the Track 1 AI agent into a fully autonomous trading system that:
1. Trades ALL markets: forex, crypto, commodities, AND stocks
2. Makes all entry/exit/sizing decisions on demo accounts
3. Monitors and manages open positions (not just proposes entries)
4. Is fully observable through the Trading Dashboard (E:/Projects/TradingDashboard)

The agent becomes the sole decision-maker. The human monitors via dashboard, intervenes only if circuit breakers trip or something looks structurally wrong.

## Current state (what exists)

### Agent (E:/Projects/ForexTrader)
- `src/forextrader/agents/trading_agent.py` — Claude Opus proposer, tool-use schema, 15 symbols (forex + metals + crypto)
- `src/forextrader/agents/decision_validator.py` — validates R:R, stops, sizing, concurrency
- `scripts/run_trading_agent_loop.py` — 15-min cadence loop
- `data/agent_proposals.jsonl` — append-only proposal log
- `scripts/agent_performance_report.py` — hit rate / PF / Sharpe reporter
- Drawdown breaker (`drawdown_breaker.py`) — 2% daily / 5% weekly, SQLite-persisted

### Dashboard (E:/Projects/TradingDashboard)
- FastAPI backend (`server.py`), static SPA frontend (`static/index.html`)
- Tabs: Overview, Forex, Polymarket, Sentiment & News
- Reads from ForexTrader's `data/` directory: trades.db, decision_log.json, conditions.json, open_positions.json, chart_cache/, position_monitor_log.jsonl
- Auth via session cookie + HTTP Basic
- Cloudflare Tunnel for remote access
- Currently: no agent-specific views

### Execution
- `mt5_bridge.py` — forex + metals via MT5 (demo account ready)
- `binance_bridge.py` — crypto via Binance (public REST, no auth for OHLCV; testnet gone — need auth for order placement)
- No stock/equity execution bridge yet

---

## Expansion plan

### Phase 1: Expand the agent universe and data pipeline

**Add stocks/equities to the universe.**

The agent currently covers forex (10 pairs), metals (2), crypto (3). Add:
- US equities: SPY, QQQ, AAPL, MSFT, GOOGL, AMZN, NVDA, TSLA, META (top ETFs + mega-caps)
- Indices: US30 (Dow), US500 (S&P), NAS100 (Nasdaq) — if available on MT5 broker

**Data sources for stocks:**
- Alpha Vantage: daily + intraday (free tier: 25 requests/min, 500/day as of 2025. May need premium for 15min bars across this many symbols)
- Alternative: `yfinance` for daily OHLCV (free, no key, but check ToS)
- MT5 broker may offer CFDs on US indices and stocks — check `mt5.symbols_get("*US*")` on the demo

**Implementation:**
1. Add to `AGENT_UNIVERSE` in `trading_agent.py`:
   ```python
   # Stocks / ETFs (daily bars from Alpha Vantage or yfinance)
   "SPY", "QQQ", "AAPL", "MSFT", "GOOGL", "AMZN", "NVDA", "TSLA", "META",
   # Indices via MT5 CFD (if broker supports)
   "US30", "US500", "NAS100",
   ```
2. Create `src/forextrader/data/equity_loader.py`:
   - Fetch daily OHLCV for each equity symbol
   - Cache as parquet in `data/equities/`
   - Called by `build_market_snapshot()` when a symbol is in the equity list
   - Refresh: at market open + every hour during US session
3. Expand `_pip_size()` and cost model for equities:
   - SPY: point size 0.01, cost ~$0.005/share (spread) or broker commission
   - Individual stocks: wider spreads, higher commissions
   - Add to `instruments.py` or a new `instruments_equities.py`
4. Expand `build_market_snapshot()`:
   - For equities: provide D1 (200 bars) + H1 (100 bars, if intraday data available) + current bar
   - If only daily data: D1 summary only (still useful for position/swing trades)
5. Expand `_snapshot_to_user_message()`:
   - Add section headers: "## FOREX", "## METALS", "## CRYPTO", "## EQUITIES"
   - For equities: include sector context if available (from Alpha Vantage company overview)

**Expand crypto universe:**
Add to `AGENT_UNIVERSE`: `BNBUSDT`, `XRPUSDT`, `DOGEUSDT`, `AVAXUSDT`, `ADAUSDT`

Fetch via ccxt public OHLCV (no auth needed). Cache in `data/crypto_cache/`.

### Phase 2: Position management (agent manages the full lifecycle)

Currently the agent only PROPOSES entries. It doesn't manage open positions. Expand to full lifecycle:

**Add position tracker for agent trades:**

Create `src/forextrader/agents/position_tracker.py`:
```python
class AgentPositionTracker:
    """SQLite-backed tracker for agent-originated positions.

    Schema:
      agent_positions (
        id INTEGER PRIMARY KEY,
        symbol TEXT,
        direction TEXT,           -- long | short
        entry_price REAL,
        stop_loss REAL,
        take_profit REAL,
        risk_pct REAL,
        confidence TEXT,
        thesis TEXT,
        hold_horizon TEXT,
        invalidation TEXT,
        status TEXT,              -- open | closed | stopped_out | target_hit | expired | manual_close
        entry_time TEXT,          -- ISO UTC
        exit_time TEXT,
        exit_price REAL,
        pnl_pips REAL,
        pnl_usd REAL,
        cycle_id TEXT,            -- which agent cycle opened this
        close_cycle_id TEXT,      -- which agent cycle closed this (if agent-initiated)
        close_reason TEXT,        -- "stop_loss" | "take_profit" | "agent_exit" | "drawdown_breaker" | "expired"
        market_asset_class TEXT,  -- forex | crypto | metals | equities
      )
    """
```

**Add position review to the agent prompt:**

Expand `SYSTEM_PROMPT` and the tool schema:
```
ADDITIONAL RULES FOR POSITION MANAGEMENT:
11. You will see your currently open positions. You may propose EXITS (partial or full) alongside new entries.
12. Exit reasons: invalidation thesis broken, better opportunity elsewhere, time-based expiry, trailing-stop adjustment.
13. You may propose ADJUSTING stop_loss or take_profit on open positions (only to tighten stops or trail into profit — never widen a stop).
14. You may propose "close_all" if macro conditions warrant (e.g., major surprise event).
```

Add a second tool: `manage_positions`:
```python
MANAGE_POSITIONS_TOOL = {
    "name": "manage_positions",
    "description": "Exit, adjust, or hold open positions.",
    "input_schema": {
        "type": "object",
        "properties": {
            "actions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "position_id": {"type": "integer"},
                        "action": {"type": "string", "enum": ["hold", "close", "adjust_stop", "adjust_target"]},
                        "new_stop_loss": {"type": "number"},
                        "new_take_profit": {"type": "number"},
                        "reason": {"type": "string", "maxLength": 200},
                    },
                    "required": ["position_id", "action", "reason"],
                },
            },
        },
        "required": ["actions"],
    },
}
```

**Execution bridges for agent trades:**

Route agent-approved trades to demo accounts:
- Forex + metals: existing `mt5_bridge.py` (MT5 demo)
- Crypto: `binance_bridge.py` — need Binance API keys for testnet or live demo-equivalent. If testnet is still dead, options:
  - Use Binance Spot API with tiny real orders ($1 positions) — NOT ideal
  - Paper-trade internally (track positions in SQLite, mark-to-market against live prices, no actual exchange orders)
  - Use a different exchange testnet (Bybit, OKX)
- Equities: paper-trade internally (no execution bridge needed initially — just track against live prices). If Alpaca is available, use their paper trading API.

Recommended approach: **paper-trade all agent positions internally in SQLite, mark-to-market against live prices from the data pipeline.** This is the safest path and doesn't require exchange auth. When the agent proves its edge over 100+ resolved trades, switch to real demo execution.

### Phase 3: Dashboard — agent monitoring tab

Add a new "AI Agent" tab to the Trading Dashboard.

**New API endpoints in `server.py`:**

```python
# Agent proposals (raw log)
@app.get("/api/agent/proposals")
async def agent_proposals(limit: int = 50):
    """Last N agent proposal cycles from agent_proposals.jsonl"""

# Agent open positions
@app.get("/api/agent/positions")
async def agent_positions(status: str = "open"):
    """Open or closed agent positions from agent_positions table"""

# Agent performance summary
@app.get("/api/agent/performance")
async def agent_performance():
    """Hit rate, PF, Sharpe, max DD, total trades, by asset class"""

# Agent equity curve
@app.get("/api/agent/equity_curve")
async def agent_equity_curve():
    """Cumulative P&L over time for the agent book"""

# Agent activity feed (real-time-ish)
@app.get("/api/agent/activity")
async def agent_activity(limit: int = 20):
    """Last N actions: proposals, entries, exits, stop adjustments, rejections"""

# Agent position details
@app.get("/api/agent/position/{position_id}")
async def agent_position_detail(position_id: int):
    """Full detail on one position: thesis, entry, current P&L, stops, market snapshot at entry"""

# Agent cycle log
@app.get("/api/agent/cycles")
async def agent_cycles(limit: int = 20):
    """Recent cycles with proposal count, approval count, cycle_note"""

# Agent heartbeat / status
@app.get("/api/agent/status")
async def agent_status():
    """Is the loop alive? Last heartbeat, last cycle time, uptime, drawdown breaker state"""

# Per-asset-class breakdown
@app.get("/api/agent/by_asset_class")
async def agent_by_asset_class():
    """Performance broken down by forex/crypto/metals/equities"""
```

**New dashboard tab: "AI Agent"**

Layout (top to bottom):

```
┌─────────────────────────────────────────────────────────────────┐
│ AI AGENT STATUS BAR                                             │
│ [●  Loop alive — last cycle 3m ago]  [Drawdown: OK]  [Pos: 2/3]│
│ [Total trades: 47]  [Win rate: 58%]  [PF: 1.34]  [Sharpe: 0.9]│
└─────────────────────────────────────────────────────────────────┘

┌──────────────────────────────┬──────────────────────────────────┐
│ EQUITY CURVE                 │ ASSET CLASS BREAKDOWN            │
│ [Line chart: cumulative P&L  │ Forex:   23 trades  PF 1.41     │
│  over time, colored by       │ Crypto:  12 trades  PF 1.18     │
│  drawdown periods]           │ Metals:   8 trades  PF 1.52     │
│                              │ Equities: 4 trades  PF 0.87     │
└──────────────────────────────┴──────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────┐
│ OPEN POSITIONS                                                   │
│ ┌────────┬───────┬───────┬──────┬──────┬───────┬───────────────┐│
│ │ Symbol │ Dir   │ Entry │ Curr │ P&L  │ R:R   │ Thesis        ││
│ ├────────┼───────┼───────┼──────┼──────┼───────┼───────────────┤│
│ │ EURUSD │ short │1.0943 │1.0921│ +22p │ 1.8:1 │ ECB dovish... ││
│ │ BTCUSD │ long  │67420  │67890 │+470p │ 2.1:1 │ Funding neg...││
│ └────────┴───────┴───────┴──────┴──────┴───────┴───────────────┘│
└─────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────┐
│ ACTIVITY FEED (real-time scroll)                                 │
│ 14:30  [PROPOSAL] XAUUSD long — "H4 bullish engulfing at..."   │
│ 14:30  [APPROVED] XAUUSD long — entry 2341.50 SL 2332 TP 2356  │
│ 14:15  [NO TRADE] "Choppy, all symbols mid-range"               │
│ 14:00  [EXIT] GBPUSD short — target hit +47 pips               │
│ 13:45  [ADJUST] EURUSD short — stop tightened 1.0985 → 1.0960  │
│ 13:30  [REJECTED] SOLUSD long — "R:R 1.2 below minimum 1.5"    │
└─────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────┐
│ RECENT CLOSED TRADES (table)                                     │
│ Symbol | Dir | Entry | Exit | P&L | Hold time | Confidence      │
│ USDJPY | long| 154.20|155.80| +160p| 3 days   | high            │
│ ETHUSDT| short|3420  | 3380 | +40p | 18 hours | medium          │
│ SPY    | long| 542.30|539.10| -320p| 2 days   | low             │
└─────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────┐
│ CONFIDENCE CALIBRATION                                           │
│ High (0.5%):   12 trades  Win rate: 67%  Avg P&L: +38 pips     │
│ Medium (0.25%): 22 trades  Win rate: 55%  Avg P&L: +12 pips    │
│ Low (0.1%):    13 trades  Win rate: 46%  Avg P&L: -8 pips      │
│ [Calibration OK — higher confidence = higher win rate ✓]         │
└─────────────────────────────────────────────────────────────────┘
```

**Also update the Overview tab:**
- Add "AI Agent" card alongside "Forex" and "Polymarket" cards
- Show: total trades, win rate, total P&L, open positions count
- Status dot: green if loop alive, red if heartbeat > 30 min stale

**Also update the header:**
- Add agent status indicator: `<div class="bot-status" id="status-agent"><span class="status-dot off"></span> AI Agent</div>`

### Phase 4: Agent prompt expansion for full-autonomy

Expand the system prompt to handle the full universe and lifecycle:

```
You are an autonomous trading analyst managing a demo portfolio across forex, crypto, metals, and equities.

UNIVERSE:
- Forex: EURUSD, GBPUSD, USDJPY, AUDUSD, NZDUSD, USDCAD, USDCHF, EURGBP, EURJPY, GBPJPY
- Metals: XAUUSD, XAGUSD
- Crypto: BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT, XRPUSDT, DOGEUSDT, AVAXUSDT, ADAUSDT
- Equities: SPY, QQQ, AAPL, MSFT, GOOGL, AMZN, NVDA, TSLA, META
- Indices: US30, US500, NAS100 (if available)

RULES (all previous rules PLUS):
11. Review your open positions each cycle. Propose exits when thesis is invalidated, stops should be trailed, or hold_horizon has elapsed.
12. Never widen a stop. You may tighten or trail stops only.
13. For equities: think in INVESTMENT terms (weeks to months), not day-trading. Look for value, momentum, sector rotation. Higher hold_horizon (1-4 weeks minimum).
14. For forex: think in TRADING terms (hours to days). Technical + macro alignment.
15. For crypto: factor in funding rates, sentiment, BTC dominance rotation. Higher volatility = tighter risk (use "low" confidence unless setup is exceptional).
16. For metals: macro-driven (rates, DXY, risk sentiment). Medium hold horizon (days to weeks).
17. Portfolio-level awareness: don't overload one asset class. Max 2 positions per asset class. Max 5 total open positions.
18. Correlations matter: don't go long EURUSD AND short USDCHF simultaneously — those are effectively the same trade. Think in terms of unique exposures.
19. When equities data is daily-only (no intraday), base entries on daily close levels and use wider stops (ATR-based on daily bars).

INVESTMENT vs TRADING distinction:
- Equities (SPY, QQQ, individual stocks): these are INVESTMENTS. Hold periods: weeks to months. Size based on portfolio allocation, not pip risk. Think about earnings, sector trends, macro cycle. Exit on fundamental thesis change, not intraday noise.
- Everything else: these are TRADES. Hold periods: hours to days. Standard stop/target framework.

EACH CYCLE YOU RECEIVE:
1. Multi-timeframe market snapshots for all symbols
2. Your current open positions with live P&L
3. Portfolio summary (total exposure, per-asset-class breakdown, drawdown status)
4. Macro context (VIX, DXY, yields — when available)

YOU SUBMIT:
1. submit_proposals — new entries (0-3 per cycle)
2. manage_positions — hold/close/adjust open positions
Both are required every cycle (even if empty arrays).
```

### Phase 5: Data freshness (fix the stale bar problem)

The agent currently reads from parquet files that end April 13. Fix this:

1. **For forex/metals:** Use MT5 Python bridge (`MetaTrader5.copy_rates_from_pos()`) to pull the latest bars directly from the broker. This gives real-time H1/H4/D1 bars with no delay. Call this at the start of each agent cycle.

2. **For crypto:** Use `ccxt.binance().fetch_ohlcv()` to pull latest bars. Public endpoint, no auth needed. Call at cycle start.

3. **For equities:** Use Alpha Vantage `TIME_SERIES_INTRADAY` (60min) and `TIME_SERIES_DAILY` for each symbol. Rate limit: 25/min free tier. With 9 stocks × 2 calls each = 18 calls → fits in one minute. Call at cycle start during US market hours. Outside hours: use cached daily data.

4. **Update `build_market_snapshot()` to pull live bars first, fall back to parquet cache if live fetch fails.**

Implementation in `run_trading_agent.py`:
```python
def run_one_cycle(symbols=None, dry_run=False):
    # Step 0: refresh bar data from live sources
    refresh_live_bars(symbols)
    # Step 1: build snapshot from refreshed data
    snapshots = build_market_snapshot(symbols)
    # ... rest of cycle
```

### Phase 6: Outcome tracking and auto-resolution

Currently proposals are logged but never resolved (no "did this trade hit TP or SL?"). Add:

1. **Price monitor in the agent loop:** each cycle, check all open agent positions against current prices:
   - If current price crossed stop_loss → mark as `stopped_out`, record exit P&L
   - If current price crossed take_profit → mark as `target_hit`, record exit P&L
   - If hold_horizon elapsed and price is between SL and TP → flag for agent review (it can choose to hold, close, or adjust)

2. **Log resolution to agent_positions table** with exit_price, exit_time, pnl_pips, pnl_usd, close_reason.

3. **Dashboard auto-updates:** the equity curve and performance metrics update automatically as positions resolve.

---

## Implementation order for Claude Code

1. **Phase 5 first** — fix stale bars. Without live data, nothing else works. The agent is proposing against April 13 prices.
2. **Phase 1** — expand universe (add equities + more crypto). Data pipeline for all new symbols.
3. **Phase 2** — position tracker + position management tool. Agent manages full lifecycle.
4. **Phase 6** — outcome tracking and auto-resolution. Positions actually close on SL/TP.
5. **Phase 3** — dashboard tab. All the visibility.
6. **Phase 4** — expanded prompt for full-autonomy.

Phases 1+5 are parallel (data pipeline work). Phases 2+6 are sequential (need positions before resolution). Phase 3 can start as soon as the API data exists. Phase 4 is a prompt change that goes in after 2+6.

## Validation gate (unchanged)

After 100+ resolved proposals (expect 5-8 weeks):
- hit_rate × (avg_win / avg_loss) > 1.0 → the agent has edge. Promote to real demo execution.
- ≤ 1.0 → the agent has no edge. Log the kill.
- Confidence calibration: high-confidence trades must outperform medium, which must outperform low. If not, the agent can't assess its own certainty.

## Risk safeguards (non-negotiable)

- Drawdown breaker stays active (2% daily, 5% weekly)
- Max 5 concurrent positions across all asset classes
- Max 2 positions per asset class
- No correlated double-ups (agent is instructed; validator should also check)
- Half-Kelly sizing capped at 0.5% per trade
- Agent NEVER trades real money until 100+ resolved proposals pass the gate
- All positions are paper-traded (SQLite mark-to-market) until promotion

## Files to create/modify

### New files:
- `src/forextrader/data/equity_loader.py` — stock/ETF data pipeline
- `src/forextrader/data/live_refresh.py` — MT5 + ccxt + Alpha Vantage bar refresh
- `src/forextrader/agents/position_tracker.py` — SQLite position lifecycle
- `src/forextrader/instruments_equities.py` — cost model for stocks

### Modified files:
- `src/forextrader/agents/trading_agent.py` — expanded universe, position review in prompt, manage_positions tool, live bar refresh
- `src/forextrader/agents/decision_validator.py` — correlation check, per-asset-class limits, equity-specific validation
- `scripts/run_trading_agent.py` — live bar refresh pre-cycle, position monitoring post-cycle
- `scripts/run_trading_agent_loop.py` — heartbeat enhanced with position count + drawdown state
- `scripts/agent_performance_report.py` — per-asset-class breakdown, confidence calibration
- `E:/Projects/TradingDashboard/server.py` — new /api/agent/* endpoints
- `E:/Projects/TradingDashboard/static/index.html` — new "AI Agent" tab
- `E:/Projects/TradingDashboard/static/js/*.js` — agent tab JS
- `E:/Projects/TradingDashboard/static/css/dashboard.css` — agent tab styles
