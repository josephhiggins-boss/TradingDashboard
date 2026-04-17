"""Phase 2: SQLite-backed position tracker for agent-originated paper trades.

Every approved proposal is opened here as an agent position. The price monitor
(Phase 6) resolves stops and targets each cycle; the agent itself can close
or adjust via the `manage_positions` tool. Nothing here touches a real broker.

The schema is append/update-in-place keyed on auto-increment `id`. Opens, closes,
and adjustments all mutate the same row — we rely on the audit log in
`agent_proposals.jsonl` for the "who did what when" narrative.
"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .trading_agent import asset_class_of, _pip_size

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[3]
DB_PATH = ROOT / "data" / "agent_positions.db"

# Paper-mode implicit account size, in EUR to match the Vantage demo
# (demo starts at 100k EUR). All P&L is sized off the actual SL distance:
# risk_eur = DEMO_BALANCE_EUR * risk_pct/100, and one SL-pip move equals
# that risk_eur. Keeps numbers sane across equities / metals / forex.
# The `pnl_usd` column in agent_positions.db is a legacy name — it now
# holds EUR amounts. Schema rename deferred to MT5 cutover.
DEMO_BALANCE_EUR = 100_000.0


_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_positions (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol             TEXT    NOT NULL,
    direction          TEXT    NOT NULL,
    entry_price        REAL    NOT NULL,
    stop_loss          REAL    NOT NULL,
    take_profit        REAL    NOT NULL,
    risk_pct           REAL    NOT NULL,
    confidence         TEXT    NOT NULL,
    thesis             TEXT,
    hold_horizon       TEXT,
    invalidation       TEXT,
    status             TEXT    NOT NULL DEFAULT 'open',
    entry_time         TEXT    NOT NULL,
    exit_time          TEXT,
    exit_price         REAL,
    pnl_pips           REAL,
    pnl_usd            REAL,
    cycle_id           TEXT,
    close_cycle_id     TEXT,
    close_reason       TEXT,
    market_asset_class TEXT,
    broker_ticket      INTEGER
);

CREATE INDEX IF NOT EXISTS idx_agent_positions_status ON agent_positions(status);
CREATE INDEX IF NOT EXISTS idx_agent_positions_symbol ON agent_positions(symbol);
CREATE INDEX IF NOT EXISTS idx_agent_positions_cycle  ON agent_positions(cycle_id);
"""


_VALID_CLOSE_REASONS = {
    "stop_loss", "take_profit", "agent_exit",
    "drawdown_breaker", "expired", "manual_close",
    "paper_migration",
}


@dataclass
class OpenPosition:
    id: int
    symbol: str
    direction: str
    entry_price: float
    stop_loss: float
    take_profit: float
    risk_pct: float
    confidence: str
    thesis: str | None
    hold_horizon: str | None
    invalidation: str | None
    entry_time: str
    cycle_id: str | None
    market_asset_class: str | None


class AgentPositionTracker:
    def __init__(self, db_path: Path | str = DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_SCHEMA)
            # Idempotent migration: add broker_ticket to pre-Pass-3 databases.
            # CREATE TABLE IF NOT EXISTS above won't touch an existing table, so
            # old rows are missing the column; PRAGMA + ALTER patches them.
            cols = {row["name"] for row in conn.execute(
                "PRAGMA table_info(agent_positions)"
            ).fetchall()}
            if "broker_ticket" not in cols:
                conn.execute(
                    "ALTER TABLE agent_positions ADD COLUMN broker_ticket INTEGER"
                )
                log.info("migrated agent_positions: added broker_ticket column")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    # ── Lifecycle ───────────────────────────────────────────────

    def open_position(
        self,
        proposal: dict,
        cycle_id: str,
        broker_ticket: int | None = None,
    ) -> int:
        """Insert a new position row for an approved proposal. Returns the row id.

        `broker_ticket` is the MT5 position ticket for Pass-3+ demo-executed
        trades. None is valid for legacy/test callers that haven't migrated.
        """
        now = datetime.now(timezone.utc).isoformat()
        symbol = str(proposal["symbol"]).upper()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO agent_positions (
                    symbol, direction, entry_price, stop_loss, take_profit,
                    risk_pct, confidence, thesis, hold_horizon, invalidation,
                    status, entry_time, cycle_id, market_asset_class, broker_ticket
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    symbol,
                    str(proposal["direction"]).lower(),
                    float(proposal["entry_price"]),
                    float(proposal["stop_loss"]),
                    float(proposal["take_profit"]),
                    float(proposal["risk_pct"]),
                    str(proposal.get("confidence", "medium")).lower(),
                    proposal.get("thesis"),
                    proposal.get("hold_horizon"),
                    proposal.get("invalidation"),
                    "open",
                    now,
                    cycle_id,
                    asset_class_of(symbol),
                    int(broker_ticket) if broker_ticket is not None else None,
                ),
            )
            pid = int(cur.lastrowid)
            log.info("opened position id=%d %s %s entry=%s sl=%s tp=%s ticket=%s",
                     pid, symbol, proposal["direction"],
                     proposal["entry_price"], proposal["stop_loss"],
                     proposal["take_profit"], broker_ticket)
            return pid

    def close_position(
        self,
        position_id: int,
        exit_price: float,
        close_reason: str,
        close_cycle_id: str | None = None,
    ) -> bool:
        """Mark position closed with exit price and P&L. Returns True on success."""
        if close_reason not in _VALID_CLOSE_REASONS:
            raise ValueError(f"invalid close_reason: {close_reason}")
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM agent_positions WHERE id=? AND status='open'",
                (position_id,),
            ).fetchone()
            if row is None:
                log.warning("close_position: id=%d not open", position_id)
                return False
            pnl_pips, pnl_usd = self._pnl(
                row["symbol"], row["direction"], row["entry_price"], exit_price,
                float(row["stop_loss"]), float(row["risk_pct"]),
            )
            status = {
                "stop_loss": "stopped_out",
                "take_profit": "target_hit",
                "agent_exit": "closed",
                "drawdown_breaker": "closed",
                "expired": "expired",
                "manual_close": "closed",
                "paper_migration": "closed",
            }[close_reason]
            conn.execute(
                """
                UPDATE agent_positions
                   SET status=?, exit_price=?, exit_time=?, pnl_pips=?, pnl_usd=?,
                       close_reason=?, close_cycle_id=?
                 WHERE id=?
                """,
                (status, exit_price, now, pnl_pips, pnl_usd,
                 close_reason, close_cycle_id, position_id),
            )
            log.info("closed position id=%d %s @ %.5f reason=%s pnl_pips=%.1f pnl_usd=%.2f",
                     position_id, row["symbol"], exit_price, close_reason, pnl_pips, pnl_usd)
            return True

    def adjust_stop(self, position_id: int, new_stop: float) -> bool:
        """Tighten a stop. Refuses to widen (distance from entry must shrink)."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM agent_positions WHERE id=? AND status='open'",
                (position_id,),
            ).fetchone()
            if row is None:
                return False
            entry = float(row["entry_price"])
            old_stop = float(row["stop_loss"])
            side = row["direction"]
            # Tighten = stop moves closer to entry
            if side == "long":
                if new_stop <= old_stop:
                    log.info("adjust_stop id=%d rejected — not a tighten (long %.5f→%.5f)",
                             position_id, old_stop, new_stop)
                    return False
                if new_stop >= entry:
                    log.info("adjust_stop id=%d rejected — stop would cross entry", position_id)
                    return False
            else:
                if new_stop >= old_stop:
                    log.info("adjust_stop id=%d rejected — not a tighten (short %.5f→%.5f)",
                             position_id, old_stop, new_stop)
                    return False
                if new_stop <= entry:
                    log.info("adjust_stop id=%d rejected — stop would cross entry", position_id)
                    return False
            conn.execute(
                "UPDATE agent_positions SET stop_loss=? WHERE id=?",
                (new_stop, position_id),
            )
            return True

    def adjust_target(self, position_id: int, new_target: float) -> bool:
        """Trail the take-profit (must remain on the profit side of entry)."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM agent_positions WHERE id=? AND status='open'",
                (position_id,),
            ).fetchone()
            if row is None:
                return False
            entry = float(row["entry_price"])
            side = row["direction"]
            if side == "long" and new_target <= entry:
                return False
            if side == "short" and new_target >= entry:
                return False
            conn.execute(
                "UPDATE agent_positions SET take_profit=? WHERE id=?",
                (new_target, position_id),
            )
            return True

    # ── Queries ─────────────────────────────────────────────────

    def open_positions(self) -> list[OpenPosition]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM agent_positions WHERE status='open' ORDER BY id"
            ).fetchall()
        return [OpenPosition(
            id=int(r["id"]),
            symbol=r["symbol"],
            direction=r["direction"],
            entry_price=float(r["entry_price"]),
            stop_loss=float(r["stop_loss"]),
            take_profit=float(r["take_profit"]),
            risk_pct=float(r["risk_pct"]),
            confidence=r["confidence"],
            thesis=r["thesis"],
            hold_horizon=r["hold_horizon"],
            invalidation=r["invalidation"],
            entry_time=r["entry_time"],
            cycle_id=r["cycle_id"],
            market_asset_class=r["market_asset_class"],
        ) for r in rows]

    def open_count_by_asset_class(self) -> dict[str, int]:
        out = {"forex": 0, "metals": 0, "crypto": 0, "equities": 0, "indices": 0}
        for pos in self.open_positions():
            cls = pos.market_asset_class or asset_class_of(pos.symbol)
            out[cls] = out.get(cls, 0) + 1
        return out

    def fetch_all(self, limit: int | None = None) -> list[dict[str, Any]]:
        q = "SELECT * FROM agent_positions ORDER BY id DESC"
        if limit:
            q += f" LIMIT {int(limit)}"
        with self._connect() as conn:
            rows = conn.execute(q).fetchall()
        return [dict(r) for r in rows]

    # ── P&L math ────────────────────────────────────────────────

    @staticmethod
    def _pnl(symbol: str, direction: str, entry: float, exit_: float,
             stop_loss: float, risk_pct: float) -> tuple[float, float]:
        """Return (pnl_pips, pnl_eur), sized off the trade's own SL distance
        against `DEMO_BALANCE_EUR`. At SL the loss equals risk_eur exactly.
        Second tuple element is named `pnl_usd` by the caller/schema for
        legacy reasons but carries EUR."""
        pip = _pip_size(symbol)
        raw = (exit_ - entry) if direction == "long" else (entry - exit_)
        pnl_pips = raw / pip if pip else 0.0
        sl_pips = abs(float(entry) - float(stop_loss)) / pip if pip else 0.0
        if sl_pips <= 0:
            return round(pnl_pips, 2), 0.0
        risk_eur = DEMO_BALANCE_EUR * float(risk_pct) / 100.0
        pnl_eur = pnl_pips * risk_eur / sl_pips
        return round(pnl_pips, 2), round(pnl_eur, 2)


__all__ = ["AgentPositionTracker", "OpenPosition", "DB_PATH"]
