"""Track 1 loop: fire the trading agent every N minutes.

Runs as a foreground Python process in a shell that stays open (or under a
process supervisor like Windows Task Scheduler / nssm). Each cycle is
independent — if one fails, the next still fires.

Usage:
    python -u scripts/run_trading_agent_loop.py [--interval-min 15] [--max-cycles N]

Default: 15-minute interval, no max (runs forever until Ctrl-C).
Heartbeat written to `data/agent_loop_heartbeat.txt` each cycle so an external
monitor can detect if the loop has died.
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

# Re-use the one-shot runner's cycle logic.
from run_trading_agent import run_one_cycle  # type: ignore  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s loop: %(message)s",
)
log = logging.getLogger("agent_loop")

HEARTBEAT = ROOT / "data" / "agent_loop_heartbeat.txt"


def _snapshot_state() -> dict[str, int | str]:
    """Count open positions + report drawdown breaker state. Best-effort — any
    exception means we just write the minimum heartbeat."""
    state: dict[str, int | str] = {"open_positions": 0, "breaker": "unknown"}
    try:
        from forextrader.agents.position_tracker import AgentPositionTracker
        tracker = AgentPositionTracker()
        state["open_positions"] = len(tracker.open_positions())
    except Exception:
        pass
    try:
        from forextrader.drawdown_breaker import DrawdownBreaker
        b = DrawdownBreaker()
        state["breaker"] = "tripped" if b.is_tripped() else "ok"
    except Exception:
        pass
    return state


def write_heartbeat(cycle_id: str, status: str) -> None:
    HEARTBEAT.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).isoformat()
    state = _snapshot_state()
    line = (
        f"{ts}\tcycle={cycle_id}\tstatus={status}"
        f"\topen_positions={state['open_positions']}"
        f"\tbreaker={state['breaker']}\n"
    )
    HEARTBEAT.write_text(line)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval-min", type=int, default=30,
                    help="Minutes between agent cycles (default: 30 — "
                         "15-min resolution rarely changes a decision and doubles cost)")
    ap.add_argument("--max-cycles", type=int, default=0,
                    help="Stop after N cycles (0 = run forever)")
    ap.add_argument("--symbols", type=str, default="",
                    help="Optional comma-separated universe override")
    args = ap.parse_args()

    interval_sec = max(60, args.interval_min * 60)
    syms = [s.strip().upper() for s in args.symbols.split(",") if s.strip()] or None
    log.info("starting loop: interval=%ds max_cycles=%s symbols=%s",
             interval_sec, args.max_cycles or "∞", syms or "universe")

    cycles = 0
    while True:
        cycles += 1
        start = time.time()
        try:
            rec = run_one_cycle(symbols=syms, dry_run=False)
            status = rec.get("status", "ok")
            cycle_id = rec.get("cycle_id", "unknown")
            approved = len(rec.get("approved", []))
            rejected = len(rec.get("rejected", []))
            log.info("cycle %d done: %s (approved=%d rejected=%d)",
                     cycles, cycle_id, approved, rejected)
            write_heartbeat(cycle_id, status)
        except KeyboardInterrupt:
            log.info("interrupted — exiting")
            return 0
        except Exception:
            log.error("cycle %d failed:\n%s", cycles, traceback.format_exc())
            write_heartbeat(f"cycle_{cycles}", "exception")

        if args.max_cycles and cycles >= args.max_cycles:
            log.info("reached max_cycles=%d — exiting", args.max_cycles)
            return 0

        elapsed = time.time() - start
        sleep_for = max(0, interval_sec - int(elapsed))
        if sleep_for > 0:
            log.info("sleeping %ds until next cycle", sleep_for)
            time.sleep(sleep_for)


if __name__ == "__main__":
    sys.exit(main())
