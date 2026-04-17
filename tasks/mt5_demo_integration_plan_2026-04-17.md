# MT5 Demo Broker Integration Plan — Observe → Source-of-Truth

**Date:** 2026-04-17
**Status:** Pass 1 (observe-only) shipped. Passes 2–4 are scoped here as design work, not committed code.
**Owner:** josephhiggins91@gmail.com

## 0. Scope of this document

This plan covers the full path from **"MT5 is a read-only pane in the dashboard"** (where we are now) to **"MT5 is the source of truth for fills, price, and P&L; SQLite stores only agent-side metadata"** (target).

This is a *migration plan*, not a rewrite. The agent loop (`trading_agent.py`, `position_tracker.py`, `paper_tracker.py`, `agent_positions.db`, `runner.py`) is **unchanged** in Pass 1. Changes in Passes 2–4 are scoped to avoid rewriting validated components.

## 1. What shipped today (Pass 1 — observe-only)

Small changes, zero impact on the agent loop:

- **`src/forextrader/mt5_bridge.py`** — added `symbols_get(group=None)` and `terminal_info()` wrappers around the existing MetaTrader5 package. Pure passthrough, no side effects.
- **`src/forextrader/broker_symbols.py`** — new module. Loads `data/vantage_symbol_map.json` and exposes `to_broker_symbol(agent_symbol) -> str | None`, `candidates(symbol)`, `broker_catalog()`, `all_mappings()`, `probe_metadata()`, `invalidate_cache()`. Read-only.
- **`scripts/probe_vantage_symbols.py`** — connects to Vantage demo via `mt5_bridge`, enumerates `symbols_get()` (962 symbols), matches against a hand-curated agent-universe list, writes best-guess map + all candidates + full catalog to `data/vantage_symbol_map.json`. Rerun anytime the universe or broker listing changes.
- **`TradingDashboard/server.py`** — new endpoint `GET /api/agent/broker_account`. Connects on each request (not persistent), 10s cache guarded by `threading.Lock`, returns account info + open positions, swallows connect failures into `{"connected": false, "error": "..."}`. Also extended the `ForexTrader/.env` fallback to hydrate `MT5_LOGIN/PASSWORD/SERVER/PATH` into the dashboard process env and added `sys.path.insert` so the dashboard can import `forextrader.mt5_bridge`.
- **`TradingDashboard/static/index.html` + `js/agent.js`** — new "MT5 Broker (Vantage Demo)" card on the Agent tab showing balance / equity / free margin / open-position count + a "CONNECTED · {server}" / "OFFLINE" badge. Polls every 15s through the existing `refreshAgent()` loop.

### What the probe found (Vantage symbol naming quirks)

- **Vantage demo lists 962 symbols** (multi-asset — FX, metals, indices, crypto, US/EU/UK/HK equities, softs).
- **No `m` / `+` / `#` decorators** — Vantage demo uses clean ticker-style names (e.g. `EURUSD`, `XAUUSD`, `BTCUSD`). This is different from many retail brokers which suffix micro contracts with `m` or raw-spread variants with `+`. Our matcher still tolerates those suffixes for future broker swaps.
- **Indices use aliased names**: US30 → `DJ30` (or `DOW`, both exist), US500 → `SP500`, NAS100 → `NAS100`, DAX → `GER40`, UK100 → `UK100`. Oil → `CL` (CME futures notation, not `USOIL` or `WTI`).
- **US equities** exist under the plain ticker (`AAPL`, `MSFT`, `TSLA`, `META`, `GOOG`, `NFLX`, `COIN`, `PLTR`) **plus** a `.24H` extended-hours stream (`AAPL.24H`, `TSLA.24H`). Amazon and Nvidia are **only** available as `AMAZON.24H` and `NVIDIA.24H` — full company name, not ticker. The probe picks the plain ticker when available and falls back to the `.24H` variant otherwise.
- **GOOGL maps to `GOOG`** — Vantage lists only GOOG (Class C). The `.24H` variant is also GOOG.
- **5 gaps** the broker doesn't list at all: `UKOIL` (no Brent), `DOGEUSD`, `AVAXUSD` (limited crypto menu — they only offer majors plus ADA/BNB/XRP/ETC/BAT/XTZ and a few others). `to_broker_symbol` returns `None` for these — the agent can't submit them even when we flip to live.

See `data/vantage_symbol_map.json` for the full 962-symbol catalog and the hand-correctable `map` block.

## 2. The two-tier storage model (target state)

The key architectural decision for Passes 2–4 is *what lives where* once MT5 becomes authoritative.

### Split by responsibility

| Data | Source of truth | Why |
|---|---|---|
| Order state (open / closed / filled-qty) | **MT5** | MT5 enforces reality — the agent can't "think" a trade is open when it isn't. |
| Entry price, exit price, fill timestamp | **MT5** | Slippage is real; MT5's `price_open` is what actually happened, not what the agent intended. |
| Stop-loss, take-profit prices | **MT5** | The broker owns execution. Modifications survive restarts and match what the server enforces. |
| P&L (pips, USD, swap, commission) | **MT5** | `positions_get()` returns broker-computed profit per position including swap and commission; this is what a CPA would recognize. |
| Symbol name (broker-facing) | **MT5** | Whatever the terminal accepted. |
| Thesis text, confidence, invalidation condition, hold horizon | **SQLite (`agent_positions.db`)** | The agent's *intent* — not a broker concept. |
| Cycle ID, strategy family, regime tags | **SQLite** | Research metadata; doesn't affect execution. |
| Broker ticket → agent position ID join | **SQLite** (new `broker_ticket` column) | The glue. |

### Schema migration (SQLite side)

Add one column to `agent_positions`:

```sql
ALTER TABLE agent_positions ADD COLUMN broker_ticket INTEGER;
CREATE INDEX IF NOT EXISTS idx_agent_positions_broker_ticket ON agent_positions(broker_ticket);
```

After cutover, `broker_ticket` is written at order-fill time from `order_send` result. For pre-cutover rows it stays `NULL` (paper-only positions — see §4 migration).

Remove or deprecate these columns from being treated as authoritative (keep the column for historical rows):

- `entry_price` — stops being updated after cutover; we read MT5's `price_open`.
- `exit_price`, `exit_time`, `pnl_pips`, `pnl_usd`, `status` — computed from MT5 at read time.

A read path (`position_tracker.get_open_positions`) would then:

1. Call `mt5_bridge.positions_get()` to get live tickets / prices / P&L.
2. Query SQLite `SELECT ... FROM agent_positions WHERE broker_ticket IN (?)`.
3. Join on ticket and return enriched rows with both (broker P&L) and (agent thesis).

### Dashboard impact

The `/api/agent/positions` endpoint would switch from "read SQLite + live-price-fill" to "read MT5 + join SQLite metadata". The dashboard JS doesn't change — the row shape stays the same.

## 3. Symbol-mapping strategy

- **Pass 1 (now):** `broker_symbols.to_broker_symbol` is called **nowhere in the hot path**. It's available as a utility and powers the probe. Zero behavioral change.
- **Pass 2 (read-only ticket join):** No mapping needed — we read whatever MT5 reports, which is already broker-side names. The dashboard could show both ("NAS100 / NAS100" or "AMZN / AMAZON.24H") by pairing agent symbol with broker symbol from the map.
- **Pass 3 (executor switch):** Every `order_send` call gains a translation step:
  ```python
  broker_sym = broker_symbols.to_broker_symbol(agent_symbol)
  if broker_sym is None:
      raise TradeRejected(f"{agent_symbol} not listed on broker")
  request["symbol"] = broker_sym
  ```
  This is a ~5-line change in `executor.py`.
- **Pass 4 (multi-broker):** If we add IC Markets / Pepperstone later, `broker_symbols` becomes per-broker (`to_broker_symbol(agent_sym, broker_id)`). The JSON file becomes `{broker_id}/symbol_map.json`.

### Open mapping questions (need user input before Pass 3)

- `US30` has two candidates on Vantage: `DOW` and `DJ30`. Both appear to be cash indices. Which one does the user prefer for execution? Currently probe picks `DJ30` (alphabetical first after `pick_best` ordering).
- For AMZN / NVDA: is it acceptable to trade `AMAZON.24H` / `NVIDIA.24H` exclusively (since plain tickers don't exist)? 24H streams include after-hours pricing which may bias historical calibration.
- `.24H` vs plain ticker for symbols where both exist (AAPL, TSLA, META, ...): the agent's parquet cache is likely RTH-only, so trading the plain ticker is safer to avoid backtest/live mismatch.

## 4. Migration of in-flight paper positions at cutover

### The problem

At the moment of cutover (Pass 3), the agent's SQLite ledger may contain N open paper positions. They don't exist on MT5. Three options:

**Option A — Force-close paper, start clean.**

- At cutover, mark every `status='open'` row in `agent_positions` as `status='migrated_closed'` with `close_reason='pre_mt5_cutover'`. Leave P&L frozen at last-seen mark.
- Agent restarts, new proposals submit to MT5 fresh.
- Pros: clean split, no ambiguity. Cons: artificial exit from positions the agent would not have exited; distorts hit-rate stats.

**Option B — Submit equivalents to MT5.**

- For each open paper position, compute (symbol, side, volume, SL, TP) and issue `order_send` to MT5 at whatever the live market price is.
- Update SQLite with `broker_ticket` and set `entry_price` to the **new** broker fill (not the original paper entry).
- Pros: preserves open positions. Cons: original paper entry price is lost; if the paper trade was up 2R, the broker trade starts at 0R — favorable for the strategy-quality read but messy for audit.

**Option C — Paper + live run in parallel for a window.**

- Keep the paper ledger open. At cutover, spawn a *shadow* executor that mirrors **new** proposals to MT5 but not existing paper positions.
- Paper positions resolve naturally via the existing paper tracker.
- Pros: clean transition, no artificial events. Cons: double bookkeeping for the window; have to remember which side "counts" for performance reports.

**Recommendation:** Option C for the first week, then Option A to retire the paper ledger once all pre-cutover paper positions have resolved naturally (most are H1 / H4, so 7 days is enough for the vast majority).

### Agent-loop code surface for Pass 3

Smaller than it looks:

1. `executor.py` — translate symbol, issue `order_send`, write `broker_ticket` back to SQLite.
2. `position_tracker.py` — `get_open_positions()` reads MT5 first, joins SQLite metadata by ticket.
3. `paper_tracker.py` — deprecated for new positions, remains for pre-cutover rows until they resolve.
4. `runner.py` — one flag: `use_mt5_ledger: bool`. Default `false` for the paper/live parallel window, flip to `true` at cleanup.

## 5. Open questions (no sensible answer without user input)

1. **Account currency. — RESOLVED 2026-04-17: EUR.** Vantage demo is denominated in EUR (100,000). Chose option (c): all P&L math is now sized off `DEMO_BALANCE_EUR = 100_000.0` in `position_tracker._pnl`. The dashboard live-P&L path (`server._agent_fill_live_pnl`) reads the cached MT5 balance from `/api/agent/broker_account` (10s TTL) and falls back to the same 100k EUR constant if MT5 is unreachable. The SQLite column `pnl_usd` is a legacy name that now holds EUR; schema rename deferred to the Pass 3 cutover. UI labels updated: "Equity Curve (EUR)" and "P&L €" columns.
2. **Order reconciliation for manually-placed trades.** If the user (or a different process) opens a position on MT5 outside the agent, it shows up in `positions_get()` with no matching SQLite row. Do we:
    - Ignore it in the agent's `get_open_positions` (filter by `broker_ticket IN (SELECT FROM agent_positions)`)?
    - Show it on the dashboard as "external" in a separate row?
    - Auto-import it with a blank thesis?
    I'd lean "filter by magic number" — have every agent order include `request["magic"] = 20260417` and ignore positions without it.
3. **Partial fills and position aggregation.** MT5 can open multiple tickets on the same symbol (netting vs hedging account). Vantage demo is hedging by default (I haven't confirmed, need to check `account_info.margin_mode`). If hedging, one agent proposal could map to several tickets; SQLite should store a list.
4. **Broker disconnection mid-cycle. — RESOLVED 2026-04-17: fall back to paper.** Chose option (b). Rationale: until Pass 3 cutover, MT5 is observe-only and the paper ledger is the source of truth anyway — so a disconnect simply means the dashboard MT5 card shows OFFLINE and P&L sizing reverts to the constant `DEMO_BALANCE_EUR` fallback. Post-cutover, the two-ledger risk is real, so this decision is **scoped to Pass 1–2 only**. At Pass 3 we revisit: likely skip + loud alert, or retry queue, depending on how often MT5 actually disconnects in practice.
5. **Slippage modeling.** Once live, `entry_price` from MT5 may differ from the price the agent computed. Do we log the slippage and feed it back into cost-model calibration?
6. **Leverage and margin.** Vantage demo offers 1:500 leverage. Agent risk sizing (`risk.py`) sizes from risk_pct and SL distance, not leverage. Probably fine, but worth confirming that we're not implicitly over-leveraging when the broker allows it.
7. **`DEMO_BALANCE_USD = 20000`. — RESOLVED 2026-04-17.** Renamed to `DEMO_BALANCE_EUR = 100_000.0` in `position_tracker.py` to match the Vantage demo. SL-scaled P&L formula (`pnl_eur = pnl_pips × (balance × risk_pct/100) / sl_pips`) replaces the old forex-only `pip_value_per_lot × risk_pct/0.5` shortcut. At the stop-loss, the loss now equals `risk_pct%` of balance exactly, across forex/metals/crypto/indices/equities. Dashboard live-P&L path reads live MT5 balance when cached, constant otherwise.

## 6. Pass-by-pass rollout

| Pass | Status | Scope |
|---|---|---|
| **1 — Observe-only** | DONE 2026-04-17 | mt5_bridge extensions, symbol probe, broker_account endpoint, UI card. |
| **2 — Read-only ticket join** | TODO | Add `broker_ticket` column (nullable), start writing it when executor fires (dual-write: paper AND MT5). Dashboard reads paper still, but broker account card now shows positions it recognizes. |
| **3 — Cutover** | TODO | Flip `position_tracker.get_open_positions` to read MT5 first. Retire `paper_tracker` for new positions. Migration per §4. |
| **4 — Multi-broker / cleanup** | TODO | If a second broker is added, generalize `broker_symbols`. Drop deprecated SQLite columns once all pre-cutover rows are archived. |

## 7. Verification checklist (Pass 1)

- [x] `scripts/probe_vantage_symbols.py` runs clean, produces `data/vantage_symbol_map.json`.
- [x] `broker_symbols.to_broker_symbol("EURUSD")` returns `"EURUSD"`, `to_broker_symbol("NAS100")` returns `"NAS100"`, `to_broker_symbol("AMZN")` returns `"AMAZON.24H"`, `to_broker_symbol("FROGUSD")` returns `None`.
- [x] `curl -u jo3vo:X6ne7rjz http://localhost:8050/api/agent/broker_account` returns live Vantage demo account data (balance 100,000 EUR, leverage 1:500, positions: []).
- [x] Dashboard Agent tab serves the MT5 Broker card (HTML grep confirmed; JS ships `refreshAgentBroker`; cache returns `cached=True` on second hit within 10s).
- [x] Agent loop, `paper_tracker.py`, `agent_positions.db`, `AgentPositionTracker`, `DEMO_BALANCE_USD = 20000` all untouched.

## 8. Files touched in Pass 1

```
E:/Projects/ForexTrader/src/forextrader/mt5_bridge.py        (+ symbols_get, terminal_info)
E:/Projects/ForexTrader/src/forextrader/broker_symbols.py    (new, 86 LOC)
E:/Projects/ForexTrader/scripts/probe_vantage_symbols.py     (new)
E:/Projects/ForexTrader/data/vantage_symbol_map.json         (generated output)
E:/Projects/TradingDashboard/server.py                       (+ fx-env hydrate, sys.path, /api/agent/broker_account)
E:/Projects/TradingDashboard/static/index.html               (+ MT5 Broker card)
E:/Projects/TradingDashboard/static/js/agent.js              (+ refreshAgentBroker)
E:/Projects/ForexTrader/tasks/mt5_demo_integration_plan_2026-04-17.md  (this doc)
E:/Projects/ForexTrader/tasks/logs/probe_vantage.log         (run output)
```
