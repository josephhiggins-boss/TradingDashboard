# Track 1 — LLM trading agent: initial deployment status (2026-04-17)

## Built

- `src/forextrader/agents/trading_agent.py` — Claude Opus 4.7 driven proposer.
  Builds dateless multi-timeframe snapshots (H1/H4/D1 for each of ~12 symbols),
  forces tool-use with a strict JSON schema. Refuses to emit prose. Outputs 0–3
  proposals per cycle with `{symbol, direction, entry_price, stop_loss,
  take_profit, risk_pct ∈ {0.1, 0.25, 0.5}, confidence, thesis, hold_horizon,
  invalidation}`.
- `src/forextrader/agents/decision_validator.py` — deterministic checks
  (R:R ≥ 1.5, confidence↔risk_pct coherence, stop-distance > cost_pips,
  ≤3 concurrent, no duplicate symbol).
- `scripts/run_trading_agent.py` — one-shot cycle runner.
- `scripts/run_trading_agent_loop.py` — 15-min cadence loop with heartbeat
  written to `data/agent_loop_heartbeat.txt`.
- `scripts/agent_performance_report.py` — outcome resolver + aggregator.
  Produces hit_rate, PF, avg_win, avg_loss, promotion metric (hit_rate ×
  avg_win/avg_loss), max DD (R units), Sharpe, per-symbol and per-confidence
  breakdowns. Graceful about pending (stale-bar) proposals.

## Live state as of 2026-04-17T11:45 UTC

- Loop running (PID ~42292, 15-min cadence).
- Proposals logged: **4** (2 cycles × 2 each). All medium confidence, 0.25% risk.
- All 4 currently "pending": bar data ends 2026-04-13, entries are dated
  2026-04-17, so no forward bars exist yet to resolve outcomes.
- API cost per cycle: ~5544 in + ~555 out tokens (Opus 4.7) ≈ $0.12/cycle.

## What the agent proposed on cycles 1–2

| Cycle | Symbol | Dir | Entry | SL | TP | RR | Conf | Thesis (short) |
|---|---|---|---|---|---|---|---|---|
| 1 | USDCHF | short | 0.78319 | 0.7862 | 0.7775 | 1.89 | medium | H1 downtrend continuation |
| 1 | XAUUSD | long | 4757.36 | 4685 | 4900 | 1.97 | medium | H4 uptrend pullback |
| 2 | USDCHF | short | 0.78319 | 0.7875 | 0.775 | 1.90 | medium | H1 downtrend continuation |
| 2 | XAGUSD | long | 75.667 | 74.0 | 78.5 | 1.70 | medium | H1+H4 breakout continuation |

Both cycles saw "USD weak, metals bid" — agent behaved coherently across cycles.
Neither rejected any proposal at the validator. No high-confidence proposals
yet — agent is appropriately cautious.

## Promotion path

Plan doc gate: **hit_rate × (avg_win/avg_loss) > 1.0 after ≥100 resolved proposals.**

At 2 proposals/cycle × 96 cycles/day × 5 working days/week = ~960 proposals/week
theoretical max, but agent is averaging 2/cycle so ~96/day. In practice many
cycles will yield 0-1 proposals when no clean setup exists. Realistic cadence:
**5–8 weeks to reach 100+ resolved**, matching the plan doc timeline.

## Critical caveat — stale bar inputs

The agent is proposing against parquet bars that end 2026-04-13 while cycles are
timestamped 2026-04-17 — a 4-day gap. Two consequences:

1. **Decisions are stale.** The identical USDCHF short on cycles 1 and 2 is not a
   sign of signal persistence; it's the same input producing the same output.
   Until the loop refreshes bars before each snapshot (or `backfill_dukascopy.py`
   runs pre-cycle), proposals reflect Apr-13 market state, not live market state.
2. **Fill price is not the agent's `entry_price`.** The snapshot's last close
   ≠ the price available when the next bar arrives. `agent_performance_report.py`
   now resolves outcomes against `fwd.iloc[0]["open"]` (next-bar-open after the
   proposal timestamp) and skips that bar for SL/TP checks, so the reported PF
   reflects a research-clean fill. But the *agent's decision quality* is still
   being graded on stale inputs — a different and more serious problem that no
   downstream resolver can fix.

**Forward-test validity is conditional on the loop calling backfill before each
cycle.** This must be addressed before the 100-proposal promotion gate is
meaningful. Near-term fix: prepend `scripts/backfill_dukascopy.py` to
`run_trading_agent_loop.py`'s per-cycle block.

## Risks and next checkpoints

- **Bar staleness.** Reporter resolves outcomes against local parquet data.
  Need to run `scripts/backfill_dukascopy.py` + the crypto equivalent weekly
  before running the reporter, or forward bars will not exist.
- **Proposal stationarity.** Same USDCHF short appeared on back-to-back cycles
  15 minutes apart. When the agent sees identical market state, it produces
  identical proposals — and the validator doesn't dedupe across cycles, only
  within-cycle. Near-term mitigation: don't rate-limit at the validator (may
  over-filter), instead apply dedup at outcome aggregation (treat same
  entry_price±slippage as one trade). Long-term: have the agent read
  `data/agent_proposals.jsonl` tail as context.
- **Opus 4.7 API availability.** If `claude-opus-4-7` errors, the loop swallows
  the exception and retries next cycle. Confirmed by try/except coverage in
  `run_trading_agent_loop.py`.

## Open items before promotion

1. Let the loop run until ≥100 resolved proposals.
2. Schedule weekly auto-report (Windows Task Scheduler or cron-style loop
   inside `agent_performance_report.py`).
3. Add dedup logic (same (symbol, direction, entry within 0.5×ATR) within
   ~4 hours = same trade).
4. Reconcile agent's proposed entry_price against actual live bid/ask at
   time of outcome resolution (if live mid moved > spread between proposal
   and resolution, the "entry" we assumed may not have been fillable).
