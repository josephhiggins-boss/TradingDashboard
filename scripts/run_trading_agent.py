"""Track 1 runner: one agent cycle with live bars + position lifecycle.

Pipeline per cycle:
  0. Refresh H1/H4/D1 bars for the full universe from MT5 / ccxt / yfinance.
  1. Resolve any open positions whose SL/TP was hit on the newest bar
     (auto-resolution — Phase 6).
  2. Build a dateless multi-timeframe snapshot + attach the agent's remaining
     open positions (with unrealized pips vs current price).
  3. Call Claude Opus for proposals AND `manage_positions` actions.
  4. Apply the agent's position actions (close / adjust_stop / adjust_target).
  5. Validate new proposals (per-asset-class + correlation), open approved
     paper positions.
  6. Append the full cycle record to `data/agent_proposals.jsonl`.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

try:
    from dotenv import load_dotenv  # type: ignore
    load_dotenv(ROOT / ".env")
except Exception:
    pass

from forextrader.agents.trading_agent import (  # type: ignore  # noqa: E402
    AGENT_UNIVERSE,
    TradingAgent,
    _load_bars,
    _pip_size,
    _snapshot_to_user_message,
    append_proposal_log,
    asset_class_of,
    build_market_snapshot,
    snapshot_brief,
)
from forextrader.agents.triage_agent import TriageAgent  # type: ignore  # noqa: E402
from forextrader.agents.decision_validator import DecisionValidator  # type: ignore  # noqa: E402
from forextrader.agents.position_tracker import AgentPositionTracker  # type: ignore  # noqa: E402
from forextrader.agents import mt5_executor  # type: ignore  # noqa: E402
from forextrader import broker_symbols, mt5_bridge  # type: ignore  # noqa: E402
from forextrader.config import load_config  # type: ignore  # noqa: E402
from forextrader.data.live_refresh import refresh_live_bars  # type: ignore  # noqa: E402


_MT5_CONNECTED = False


def _is_fx_weekend(now: datetime | None = None) -> bool:
    """True during the forex weekly close: Fri 22:00 UTC → Sun 22:00 UTC.

    Conservative window — covers every broker's close regardless of DST.
    Crypto trades 24/7 but equities/FX/metals are the bulk of our universe
    and the LLM can't add useful value scanning stale bars for 30 symbols.
    Skipping these ~28 cycles/week trims ~$7.70/week at 30-min cadence.
    """
    now = now or datetime.now(timezone.utc)
    wd = now.weekday()  # Mon=0 … Sun=6
    if wd == 5:                        # Saturday — always closed
        return True
    if wd == 4 and now.hour >= 22:     # Friday after 22:00 UTC
        return True
    if wd == 6 and now.hour < 22:      # Sunday before 22:00 UTC
        return True
    return False


def _ensure_mt5_connected() -> bool:
    """Establish MT5 connection once per process lifetime.

    Idempotent — returns True immediately on subsequent calls. Non-fatal if
    connection fails: individual proposals will log `mt5_rejected` via the
    executor rather than the loop crashing.
    """
    global _MT5_CONNECTED
    if _MT5_CONNECTED:
        return True
    try:
        cfg = load_config()
    except Exception:
        log.exception("cannot load MT5 config — executor will reject every submit")
        return False
    ok = mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path)
    _MT5_CONNECTED = bool(ok)
    if _MT5_CONNECTED:
        log.info("MT5 connected for agent loop — executor active")
    else:
        log.warning("MT5 connect failed — proposals will log mt5_rejected and skip")
    return _MT5_CONNECTED


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("agent_runner")


def _current_price(symbol: str) -> float | None:
    """Latest close from the H1 parquet (fallback H4, then D1)."""
    for tf in ("H1", "H4", "D1"):
        df = _load_bars(symbol, tf)
        if df is not None and not df.empty:
            return float(df["close"].iloc[-1])
    return None


def _last_bar_hl(symbol: str) -> tuple[float, float] | None:
    """Latest bar (high, low) for SL/TP intra-bar checks."""
    for tf in ("H1", "H4", "D1"):
        df = _load_bars(symbol, tf)
        if df is not None and not df.empty:
            row = df.iloc[-1]
            return float(row["high"]), float(row["low"])
    return None


def _auto_resolve_positions(tracker: AgentPositionTracker, cycle_id: str) -> list[dict]:
    """Mark positions stopped_out / target_hit if the latest bar touched SL/TP.

    Uses the most recent bar's high/low so a wick that blew the stop still counts.
    """
    resolved: list[dict] = []
    for pos in tracker.open_positions():
        hl = _last_bar_hl(pos.symbol)
        if hl is None:
            continue
        hi, lo = hl
        hit_sl = (pos.direction == "long" and lo <= pos.stop_loss) or \
                 (pos.direction == "short" and hi >= pos.stop_loss)
        hit_tp = (pos.direction == "long" and hi >= pos.take_profit) or \
                 (pos.direction == "short" and lo <= pos.take_profit)
        # If both hit on the same bar we conservatively assume SL hit first.
        if hit_sl:
            tracker.close_position(pos.id, pos.stop_loss, "stop_loss", close_cycle_id=cycle_id)
            resolved.append({"id": pos.id, "symbol": pos.symbol,
                             "reason": "stop_loss", "exit_price": pos.stop_loss})
        elif hit_tp:
            tracker.close_position(pos.id, pos.take_profit, "take_profit", close_cycle_id=cycle_id)
            resolved.append({"id": pos.id, "symbol": pos.symbol,
                             "reason": "take_profit", "exit_price": pos.take_profit})
    return resolved


def _positions_for_prompt(tracker: AgentPositionTracker) -> list[dict]:
    """Enrich open positions with current price + unrealized pips for the LLM briefing."""
    out = []
    for pos in tracker.open_positions():
        cur = _current_price(pos.symbol)
        pip = _pip_size(pos.symbol)
        if cur is not None and pip:
            raw = (cur - pos.entry_price) if pos.direction == "long" else (pos.entry_price - cur)
            unrealized = round(raw / pip, 1)
        else:
            unrealized = None
        out.append({
            "id": pos.id,
            "symbol": pos.symbol,
            "direction": pos.direction,
            "entry_price": pos.entry_price,
            "stop_loss": pos.stop_loss,
            "take_profit": pos.take_profit,
            "risk_pct": pos.risk_pct,
            "confidence": pos.confidence,
            "thesis": pos.thesis,
            "hold_horizon": pos.hold_horizon,
            "invalidation": pos.invalidation,
            "cycle_id": pos.cycle_id,
            "current_price": cur,
            "unrealized_pips": unrealized,
        })
    return out


def _apply_position_actions(
    tracker: AgentPositionTracker,
    actions: list[dict],
    cycle_id: str,
) -> list[dict]:
    """Apply agent `manage_positions` actions. Returns audit entries."""
    applied: list[dict] = []
    for a in actions or []:
        pid = a.get("position_id")
        act = str(a.get("action", "")).lower()
        reason = a.get("reason", "")
        if not pid or act not in ("hold", "close", "adjust_stop", "adjust_target"):
            applied.append({**a, "result": "ignored_invalid"})
            continue
        if act == "hold":
            applied.append({"position_id": pid, "action": "hold",
                            "reason": reason, "result": "held"})
            continue
        if act == "close":
            price = _current_price(_symbol_for_position(tracker, pid))
            if price is None:
                applied.append({**a, "result": "no_price"})
                continue
            ok = tracker.close_position(pid, price, "agent_exit", close_cycle_id=cycle_id)
            applied.append({**a, "result": "closed" if ok else "close_failed",
                            "exit_price": price})
            continue
        if act == "adjust_stop":
            new_sl = a.get("new_stop_loss")
            if new_sl is None:
                applied.append({**a, "result": "missing_new_stop_loss"})
                continue
            ok = tracker.adjust_stop(pid, float(new_sl))
            applied.append({**a, "result": "adjusted" if ok else "rejected_widen"})
            continue
        if act == "adjust_target":
            new_tp = a.get("new_take_profit")
            if new_tp is None:
                applied.append({**a, "result": "missing_new_take_profit"})
                continue
            ok = tracker.adjust_target(pid, float(new_tp))
            applied.append({**a, "result": "adjusted" if ok else "rejected_invalid"})
    return applied


def _symbol_for_position(tracker: AgentPositionTracker, pid: int) -> str:
    for pos in tracker.open_positions():
        if pos.id == pid:
            return pos.symbol
    return ""


def run_one_cycle(symbols: list[str] | None = None, dry_run: bool = False) -> dict:
    symbols = symbols or AGENT_UNIVERSE
    cycle_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    if not dry_run and _is_fx_weekend():
        log.info("cycle %s skipped — FX weekend (Fri 22:00 → Sun 22:00 UTC)", cycle_id)
        return {"cycle_id": cycle_id, "status": "markets_closed"}

    log.info("cycle %s starting — %d symbols", cycle_id, len(symbols))

    # Demo == paper (CLAUDE.md §2 Deployment policy). Connect MT5 once per
    # process so approved proposals can execute on the Vantage demo.
    if not dry_run:
        _ensure_mt5_connected()

    # Step 0: live bar refresh
    try:
        refresh_stats = refresh_live_bars(symbols)
    except Exception:
        log.exception("live bar refresh failed — continuing with cached bars")
        refresh_stats = {}

    # Step 1: auto-resolve SL/TP on open positions against the new bars
    tracker = AgentPositionTracker()
    resolved = _auto_resolve_positions(tracker, cycle_id)
    if resolved:
        log.info("auto-resolved %d positions: %s", len(resolved), resolved)

    # Step 2: build snapshot + enrich open positions
    snapshots = build_market_snapshot(symbols=symbols)
    if not snapshots:
        log.warning("no snapshots built — aborting cycle")
        return {"cycle_id": cycle_id, "status": "no_data"}
    log.info("built snapshots for %d symbols", len(snapshots))

    open_positions = _positions_for_prompt(tracker)

    if dry_run:
        log.info("dry run — skipping LLM call")
        return {
            "cycle_id": cycle_id, "status": "dry_run",
            "symbols": list(snapshots.keys()),
            "refresh_stats": refresh_stats,
            "open_positions": open_positions,
            "auto_resolved": resolved,
        }

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        log.error("ANTHROPIC_API_KEY not set — cannot call agent")
        return {"cycle_id": cycle_id, "status": "no_api_key"}

    # Step 3: Haiku triage — always runs. Handles position management and
    # decides whether Opus should be invoked for new-entry analysis.
    # Fail-open: if triage fails, escalate to Opus so we don't silently
    # miss trade opportunities.
    triage_agent = TriageAgent(api_key=api_key)
    triage_result = None
    try:
        triage_result = triage_agent.scan(snapshots, open_positions=open_positions)
        triage_actions = triage_result["position_actions"]
        escalate = triage_result["escalate"]
        log.info(
            "triage: escalate=%s flagged=%s reason=%r (haiku tokens in=%s out=%s cache_r=%s cache_w=%s)",
            escalate, triage_result["flagged_symbols"], triage_result["reason"][:100],
            triage_result["input_tokens"], triage_result["output_tokens"],
            triage_result["cache_read_tokens"], triage_result["cache_write_tokens"],
        )
    except Exception:
        log.error("triage call failed — escalating to Opus as fallback:\n%s",
                  traceback.format_exc())
        triage_actions = []
        escalate = True

    # Step 4: apply Haiku's position-management actions
    applied_actions = _apply_position_actions(tracker, triage_actions, cycle_id)

    # Step 5: decide whether Opus fires. Skip when at 5-position cap — no room
    # for new trades regardless of setup quality.
    post_mgmt_open = _positions_for_prompt(tracker)
    at_capacity = len(post_mgmt_open) >= 5
    opus_result = None
    proposals: list[dict] = []

    if escalate and not at_capacity:
        agent = TradingAgent(api_key=api_key)
        try:
            opus_result = agent.propose(
                snapshots,
                open_positions=post_mgmt_open,
                force_proposals_only=True,
            )
            proposals = opus_result.get("proposals", [])
            log.info(
                "opus returned %d proposals (tokens in=%s out=%s cache_r=%s cache_w=%s)",
                len(proposals),
                opus_result.get("input_tokens"), opus_result.get("output_tokens"),
                opus_result.get("cache_read_tokens"), opus_result.get("cache_write_tokens"),
            )
        except Exception:
            log.error("Opus call failed:\n%s", traceback.format_exc())
    elif escalate and at_capacity:
        log.info("triage escalated but portfolio at 5-position cap — skipping Opus")
    else:
        log.info("triage declined to escalate — no Opus call this cycle")

    # Step 6: validate new proposals with full portfolio awareness.
    # post_mgmt_open was recomputed above after Haiku's position actions.
    validator = DecisionValidator()
    validation = validator.validate_cycle(
        proposals,
        open_positions=len(post_mgmt_open),
        open_positions_detail=post_mgmt_open,
    )
    approved = validation["approved"]
    rejected = validation["rejected"]
    if rejected:
        for r in rejected:
            log.info("rejected: %s", r["errors"])

    # Step 5: submit approved proposals to MT5 demo + mirror in SQLite.
    # Demo IS paper (CLAUDE.md §2). MT5 is source of truth for fills; SQLite
    # records the position alongside its broker_ticket. Three reject paths:
    #   - unmapped_drop: symbol not in vantage_symbol_map.json
    #   - mt5_rejected : executor returned None (symbol_select, tick, volume,
    #                    or retcode failure — executor already logged details)
    #   - exception    : hard failure; no SQLite row
    new_position_ids: list[int] = []
    if approved:
        acct = mt5_bridge.account_info() if _MT5_CONNECTED else {}
        balance_eur = float(acct.get("balance") or 100_000.0)
    else:
        balance_eur = 0.0
    for p in approved:
        try:
            broker_sym = broker_symbols.to_broker_symbol(p["symbol"])
            if broker_sym is None:
                log.info("unmapped_drop: %s not listed on broker — skipping", p.get("symbol"))
                continue
            fill = mt5_executor.submit_market(p, broker_sym, balance_eur)
            if fill is None:
                log.info("mt5_rejected: %s — skipping SQLite INSERT", p.get("symbol"))
                continue
            p["entry_price"] = fill.fill_price  # fill != LLM target; mirror the truth
            pid = tracker.open_position(p, cycle_id, broker_ticket=fill.ticket)
            new_position_ids.append(pid)
        except Exception:
            log.exception("failed to open position for %s", p.get("symbol"))

    # Prefer Opus's cycle_note when it ran, else Haiku's.
    cycle_note = (opus_result or {}).get("cycle_note") or \
                 (triage_result or {}).get("cycle_note") or ""
    models_used = []
    if triage_result:
        models_used.append(triage_result.get("model"))
    if opus_result:
        models_used.append(opus_result.get("model"))

    record = {
        "cycle_id": cycle_id,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "models": models_used,
        "universe": list(snapshots.keys()),
        "market_brief": snapshot_brief(snapshots),
        "open_positions_at_start": open_positions,
        "auto_resolved": resolved,
        "position_actions_applied": applied_actions,
        "triage": {
            "escalate": escalate,
            "flagged_symbols": (triage_result or {}).get("flagged_symbols", []),
            "reason": (triage_result or {}).get("reason", ""),
            "at_capacity": at_capacity,
            "opus_fired": opus_result is not None,
        },
        "raw_proposals": proposals,
        "approved": approved,
        "rejected": rejected,
        "new_position_ids": new_position_ids,
        "cycle_errors": validation["cycle_errors"],
        "cycle_note": cycle_note,
        "refresh_stats": refresh_stats,
        # Stored for the weekly audit: replay declined cycles through Opus
        # with the exact briefing Haiku saw, not a rebuilt one (bars change).
        "user_message": _snapshot_to_user_message(snapshots, open_positions=open_positions),
        "tokens": {
            "triage": {
                "input": (triage_result or {}).get("input_tokens"),
                "output": (triage_result or {}).get("output_tokens"),
                "cache_read": (triage_result or {}).get("cache_read_tokens"),
                "cache_write": (triage_result or {}).get("cache_write_tokens"),
            },
            "opus": {
                "input": (opus_result or {}).get("input_tokens"),
                "output": (opus_result or {}).get("output_tokens"),
                "cache_read": (opus_result or {}).get("cache_read_tokens"),
                "cache_write": (opus_result or {}).get("cache_write_tokens"),
            },
        },
    }
    append_proposal_log(record)
    log.info("cycle %s logged: %d approved, %d rejected, %d resolved, %d actions",
             cycle_id, len(approved), len(rejected), len(resolved), len(applied_actions))
    return record


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", type=str, default="",
                    help="Comma-separated subset (default: full universe)")
    ap.add_argument("--dry-run", action="store_true",
                    help="Build snapshot only; no LLM call")
    args = ap.parse_args()
    syms = [s.strip().upper() for s in args.symbols.split(",") if s.strip()] or None
    record = run_one_cycle(symbols=syms, dry_run=args.dry_run)
    if record.get("status") in ("no_data", "no_api_key", "llm_error"):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
