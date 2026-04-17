"""SQLite trade ledger for persistent signal/trade history."""

from __future__ import annotations

import sqlite3
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


class Ledger:
    """Append-only trade ledger backed by SQLite."""

    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._create_tables()

    def _create_tables(self) -> None:
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS trades (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                ts          TEXT NOT NULL,
                side        TEXT NOT NULL,
                symbol      TEXT NOT NULL,
                strategy    TEXT NOT NULL DEFAULT '',
                price       REAL NOT NULL,
                sl          REAL NOT NULL DEFAULT 0,
                tp          REAL NOT NULL DEFAULT 0,
                lot_size    REAL NOT NULL DEFAULT 0,
                reason      TEXT NOT NULL DEFAULT '',
                mode        TEXT NOT NULL DEFAULT 'DEMO',
                order_id    TEXT,
                deal_id     TEXT,
                status      TEXT NOT NULL DEFAULT 'signal',
                pnl         REAL
            );
        """)
        self._conn.commit()
        for col in ("realized_partial_pnl",):
            try:
                self._conn.execute(f"ALTER TABLE trades ADD COLUMN {col} REAL DEFAULT 0")
                self._conn.commit()
            except sqlite3.OperationalError:
                pass

    def record(
        self,
        *,
        side: str,
        symbol: str,
        strategy: str = "",
        price: float,
        sl: float = 0,
        tp: float = 0,
        lot_size: float = 0,
        reason: str = "",
        mode: str = "DEMO",
        order_id: str | None = None,
        deal_id: str | None = None,
        status: str = "signal",
        pnl: float | None = None,
    ) -> int:
        cur = self._conn.execute(
            """INSERT INTO trades
               (ts, side, symbol, strategy, price, sl, tp, lot_size, reason, mode, order_id, deal_id, status, pnl)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                datetime.now(timezone.utc).isoformat(),
                side,
                symbol,
                strategy,
                price,
                sl,
                tp,
                lot_size,
                reason,
                mode,
                order_id,
                deal_id,
                status,
                pnl,
            ),
        )
        self._conn.commit()
        return cur.lastrowid or 0

    def recent(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM trades ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def stats(self) -> dict[str, Any]:
        row = self._conn.execute("""
            SELECT
                COUNT(*)                                      AS total,
                SUM(CASE WHEN side='BUY'  THEN 1 ELSE 0 END) AS buys,
                SUM(CASE WHEN side='SELL' THEN 1 ELSE 0 END) AS sells,
                SUM(CASE WHEN status='filled' THEN 1 ELSE 0 END) AS filled,
                SUM(pnl)                                      AS total_pnl,
                MIN(ts)                                       AS first_trade,
                MAX(ts)                                       AS last_trade
            FROM trades
        """).fetchone()
        return dict(row) if row else {}

    def by_symbol(self, symbol: str, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM trades WHERE symbol=? ORDER BY id DESC LIMIT ?",
            (symbol, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def today(self) -> list[dict[str, Any]]:
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        rows = self._conn.execute(
            "SELECT * FROM trades WHERE ts LIKE ? ORDER BY id DESC",
            (f"{today_str}%",),
        ).fetchall()
        return [dict(r) for r in rows]

    def wins_losses(self) -> dict[str, int]:
        row = self._conn.execute("""
            SELECT
                SUM(CASE WHEN pnl > 0  THEN 1 ELSE 0 END) AS wins,
                SUM(CASE WHEN pnl < 0  THEN 1 ELSE 0 END) AS losses,
                SUM(CASE WHEN pnl = 0 OR pnl IS NULL THEN 1 ELSE 0 END) AS neutral
            FROM trades WHERE status='filled'
        """).fetchone()
        return dict(row) if row else {"wins": 0, "losses": 0, "neutral": 0}

    def weekly_stats(self, weeks: int = 1) -> dict[str, Any]:
        """Stats for the last N weeks of closed trades."""
        row = self._conn.execute(
            """
            SELECT
                COUNT(*)                                        AS total,
                SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END)      AS wins,
                SUM(CASE WHEN pnl < 0 THEN 1 ELSE 0 END)      AS losses,
                SUM(pnl)                                        AS total_pnl,
                AVG(pnl)                                        AS avg_pnl,
                MAX(pnl)                                        AS best_trade,
                MIN(pnl)                                        AS worst_trade
            FROM trades
            WHERE status = 'closed'
              AND ts >= datetime('now', ?)
            """,
            (f"-{weeks * 7} days",),
        ).fetchone()
        return dict(row) if row else {}

    def weekly_by_symbol(self, weeks: int = 1) -> list[dict[str, Any]]:
        """Per-symbol breakdown for the last N weeks of closed trades."""
        rows = self._conn.execute(
            """
            SELECT
                symbol,
                COUNT(*)                                        AS trades,
                SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END)      AS wins,
                SUM(CASE WHEN pnl < 0 THEN 1 ELSE 0 END)      AS losses,
                SUM(pnl)                                        AS pnl,
                MIN(pnl)                                        AS worst
            FROM trades
            WHERE status = 'closed'
              AND ts >= datetime('now', ?)
            GROUP BY symbol
            ORDER BY pnl DESC
            """,
            (f"-{weeks * 7} days",),
        ).fetchall()
        return [dict(r) for r in rows]

    def update_open_levels(self, trade_id: int, sl: float, tp: float) -> None:
        """Update SL/TP for an open demo trade (position management)."""
        self._conn.execute(
            "UPDATE trades SET sl = ?, tp = ? WHERE id = ? AND status = 'open'",
            (sl, tp, trade_id),
        )
        self._conn.commit()

    def add_partial_realization(self, trade_id: int, new_lot: float, partial_pnl_pips: float) -> None:
        """Reduce lot on an open trade after a partial close; accumulate partial P&L in pips."""
        self._conn.execute(
            """
            UPDATE trades
            SET lot_size = ?,
                realized_partial_pnl = COALESCE(realized_partial_pnl, 0) + ?
            WHERE id = ? AND status = 'open'
            """,
            (new_lot, partial_pnl_pips, trade_id),
        )
        self._conn.commit()

    def update_status(self, trade_id: int, status: str, pnl: float | None = None) -> None:
        if pnl is not None:
            self._conn.execute(
                "UPDATE trades SET status = ?, pnl = ? WHERE id = ?",
                (status, pnl, trade_id),
            )
        else:
            self._conn.execute(
                "UPDATE trades SET status = ? WHERE id = ?",
                (status, trade_id),
            )
        self._conn.commit()

    def closed_trades_for_equity(self) -> list[dict[str, Any]]:
        """Closed trades with the fields needed to convert pnl_pips -> USD.

        Used by PaperTracker.mark_to_market_usd() for circuit-breaker
        equity calculation. Returns only closed trades with a realized pnl.
        """
        rows = self._conn.execute(
            "SELECT symbol, lot_size, pnl, realized_partial_pnl "
            "FROM trades WHERE status = 'closed' AND pnl IS NOT NULL"
        ).fetchall()
        return [dict(r) for r in rows]

    def open_positions(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM trades WHERE status = 'open' AND side != 'CLOSE' ORDER BY id ASC"
        ).fetchall()
        return [dict(r) for r in rows]

    def close(self) -> None:
        self._conn.close()
