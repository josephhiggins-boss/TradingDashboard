# AI Agent Tab Revamp — Plan

User directive (2026-04-17):
> "I want ai agent to be updated in the same way the forex tab looks. Look how the forex tab has a chart you can view and another chart you can view with entrys tp and sl. I want a visual representation of where money is allocated with stcoks as well, also the news & sentiment analysis should be getting updated regularly. Everythinmg needs to have a visual representation, and you should also be able to talk to the ai agent"

Five deliverables derived: TradingView+Lightweight charts (with entry/SL/TP markers), risk/allocation viz including equities, live-updating news/sentiment, more visuals overall, chat with the agent.

## Phases (in order)

### Phase 1 — `/api/agent/chart_bars` endpoint
- [ ] Add endpoint `GET /api/agent/chart_bars?symbol=X&tf=H1` in `server.py`
- [ ] Read parquets from `ForexTrader/data/dukascopy/` (forex/metals/indices), `ForexTrader/data/equities/` (stocks), `ForexTrader/data/crypto_cache/` (crypto)
- [ ] Return shape `{bars: [{time, open, high, low, close}], source, symbol, tf, count, updated_utc}`
- [ ] Add pandas import (not currently used in `server.py`)
- [ ] Verify all 5 open positions' symbols (AUDUSD, USDCHF, GOOGL, XAGUSD, NAS100) return bars

### Phase 2 — Chart UI on Agent tab
- [ ] Add `#agent-tv-chart-wrap` TradingView iframe (copy Forex tab line 80-91)
- [ ] Add `#agent-lw-levels-chart` Lightweight Charts with `.createPriceLine()` for entry/SL/TP (copy dashboard.js 298-349)
- [ ] Build `AGENT_TV_SYMBOL_MAP` covering all 32 agent symbols (FX, metals, indices, crypto, equities)
- [ ] Symbol picker that drives both charts
- [ ] Wire into `agent.js` refresh cycle

### Phase 3 — Risk allocation visualization
- [ ] Donut/bar chart keyed by asset class (forex/metals/crypto/equities/indices)
- [ ] Compute from open positions: `risk_pct × account_equity_proxy`
- [ ] Label clearly as "Risk Allocation" (NOT dollar notional — positions only store risk_pct)
- [ ] Include equities cleanly (user called this out specifically)

### Phase 4 — Sentiment card with caching
- [ ] Server-side TTL cache (5 min) on `/api/sentiment` (advisor flagged rate-limit risk at 15s polling)
- [ ] Wire sentiment card into `#panel-agent`
- [ ] Visible freshness indicator

### Phase 5 — Agent chat
- [x] New `/api/agent/chat` endpoint with agent-specific context: open positions, recent cycles, `by_asset_class`, sentiment biases, last activity
- [x] Reuse existing chat widget UI — route by active tab (Forex → `/api/chat`, Agent → `/api/agent/chat`)

## Review

All 5 phases landed. Post-build cleanups also applied per advisor:
- Sentiment cache: only stores on non-empty fetch (won't pin an empty response for 5 min if RSS+F&G both transiently fail)
- `agentTfFor` dead helper removed; TF inlined as `H1`
- `/api/agent/chat` context is compact: per-position one-liner, cycle counts (not full proposals), by-asset-class P&L, sentiment biases — first-person Opus 4.7 system prompt
- `initChat` reads `.tab.active`'s `data-tab` at send time and dispatches to `/api/chat` or `/api/agent/chat`

Backend verification (TestClient via FastAPI):
- `/api/agent/chat` → 200, answered "what positions do you hold" with all 5 real positions (AUDUSD, USDCHF, GOOGL, XAGUSD, NAS100) in first-person
- `/api/chat` regression: 200, correctly reports "2 open forex positions"
- Sentiment cache: call 1 age=0, call 2 age=1 (cache hit + non-failure path)

**Not visually verified (flag):** Phases 2–4 UI rendering has not been eyeballed — TradingView iframe, Lightweight Charts price lines (entry/SL/TP), SVG donut layout, sentiment card are proven only by their backend data. Per CLAUDE.md, UI correctness is not provable without a browser check; user or a manual pass should open http://127.0.0.1:8050 and click through the Agent tab to confirm render.

**Known residual risk:** TV indices tickers `PEPPERSTONE:US30` / `PEPPERSTONE:US500` in the symbol map are unverified — only `PEPPERSTONE:NAS100` is known-good from the Forex tab. If they render as "invalid symbol," fall back to `CAPITALCOM:US30` / `CAPITALCOM:US500`.

## Verification targets (5 open positions)

| id | symbol | direction | entry | SL | TP |
|---|---|---|---|---|---|
| 1 | AUDUSD | (from db) | - | - | - |
| 2 | USDCHF | (from db) | - | - | - |
| 3 | GOOGL  | (from db) | - | - | - |
| 4 | XAGUSD | long | 79.56 | 76.8 | 84.5 |
| 5 | NAS100 | long | 26434 | 26100 | 27100 |

Each phase must be verified end-to-end before moving to the next.

## Advisor constraints honored in this plan

1. Don't reuse `forex/chart_bars` — it's Forex-bot-specific M15 cache
2. Cache `/api/sentiment` server-side (TTL ~5 min) to avoid 3rd-party rate limits
3. Label allocation viz honestly — risk_pct × equity proxy, not fabricated USD notional
4. Full TV symbol map for all 32 symbols (not just forex)
5. Reuse existing chat widget, route by tab
6. Phase implementation — chart bars first (backend), then UI, allocation, sentiment, chat
