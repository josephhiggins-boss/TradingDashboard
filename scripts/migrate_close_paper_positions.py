"""One-off: close the legacy SQLite-only paper positions for Pass 3 cutover.

Context: Before Pass 3, `agent_positions` rows had no MT5 counterpart — they
were pure SQLite marks against the parquet bars. Post-Pass-3 the demo IS paper
(CLAUDE.md §2), and MT5 is the source of truth for fills. To get SQLite and
MT5 to agree before the first post-cutover cycle, we close every open row
that has no `broker_ticket`.

Idempotent: re-running is a no-op once every legacy row has been closed. Only
touches rows where `status='open' AND broker_ticket IS NULL`.

Usage:
    python scripts/migrate_close_paper_positions.py           # live run
    python scripts/migrate_close_paper_positions.py --dry-run # print plan, no writes
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

try:
    from dotenv import load_dotenv  # type: ignore
    load_dotenv(ROOT / ".env")
except Exception:
    pass

from forextrader.agents.position_tracker import AgentPositionTracker  # type: ignore  # noqa: E402
from forextrader.agents.trading_agent import _load_bars  # type: ignore  # noqa: E402


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("migrate_close_paper")


def _latest_h1_close(symbol: str) -> float | None:
    """Close of the most recent H1 bar, falling back to H4 then D1."""
    for tf in ("H1", "H4", "D1"):
        df = _load_bars(symbol, tf)
        if df is not None and not df.empty:
            return float(df["close"].iloc[-1])
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true",
                    help="Print what would be closed, don't modify DB")
    args = ap.parse_args()

    tracker = AgentPositionTracker()

    with tracker._connect() as conn:
        rows = conn.execute(
            "SELECT id, symbol, direction, entry_price, stop_loss, take_profit "
            "  FROM agent_positions "
            " WHERE status='open' AND broker_ticket IS NULL "
            " ORDER BY id"
        ).fetchall()

    if not rows:
        log.info("no legacy open positions to close (broker_ticket IS NULL AND status='open'); nothing to do")
        return 0

    log.info("found %d legacy open position(s) to close:", len(rows))
    plan: list[tuple[int, str, float]] = []
    for r in rows:
        pid = int(r["id"])
        sym = r["symbol"]
        price = _latest_h1_close(sym)
        if price is None:
            log.warning("  id=%d %s — no H1/H4/D1 bars available; skipping", pid, sym)
            continue
        log.info("  id=%d %s %s entry=%.5f → close @ %.5f (latest bar)",
                 pid, sym, r["direction"], float(r["entry_price"]), price)
        plan.append((pid, sym, price))

    if args.dry_run:
        log.info("dry-run: would close %d row(s); no changes made", len(plan))
        return 0

    closed = 0
    for pid, _sym, price in plan:
        ok = tracker.close_position(pid, price, "paper_migration", close_cycle_id=None)
        if ok:
            closed += 1
        else:
            log.warning("close_position returned False for id=%d", pid)

    log.info("migration complete: closed %d/%d rows with close_reason='paper_migration'",
             closed, len(plan))
    return 0 if closed == len(plan) else 1


if __name__ == "__main__":
    sys.exit(main())
