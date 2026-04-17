"""Daily/weekly drawdown circuit breaker for the strategy book.

Armed at runner start; consulted before any order submission. Baseline
equity is snapshotted at the start of each UTC day / ISO week; halts
trip when drawdown from the baseline exceeds the cap, and clear at the
next UTC-day (daily) / UTC-Monday 00:00 (weekly) rollover.

State persists in the existing SQLite ledger so a runner restart during
a halt does NOT clear the halt — the stored baseline + halt flag are
reloaded and re-evaluated on next update_equity().
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger(__name__)


DAILY_DD_CAP = 0.02   # 2% of baseline_day_equity
WEEKLY_DD_CAP = 0.05  # 5% of baseline_week_equity


@dataclass
class BreakerState:
    baseline_day_equity: float
    baseline_day_date: str          # ISO date "YYYY-MM-DD" (UTC)
    halt_day: bool
    baseline_week_equity: float
    baseline_week_iso: str          # ISO week "YYYY-Www"
    halt_week: bool
    last_equity: float


def _utc_today() -> date:
    return datetime.now(timezone.utc).date()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_week_key(d: date) -> str:
    iso_year, iso_week, _ = d.isocalendar()
    return f"{iso_year:04d}-W{iso_week:02d}"


class DrawdownBreaker:
    """Tracks daily and weekly equity drawdown; blocks entries when tripped."""

    def __init__(
        self,
        db_path: Path,
        daily_dd_cap: float = DAILY_DD_CAP,
        weekly_dd_cap: float = WEEKLY_DD_CAP,
        *,
        now: datetime | None = None,
    ) -> None:
        self._db_path = db_path
        self._daily_cap = daily_dd_cap
        self._weekly_cap = weekly_dd_cap
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._create_table()
        self._now = now  # injectable for tests; None = wall clock
        self._state: BreakerState | None = None
        self._load()

    def _clock(self) -> datetime:
        return self._now if self._now is not None else _utc_now()

    def _create_table(self) -> None:
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS drawdown_state (
                id                     INTEGER PRIMARY KEY CHECK (id = 1),
                baseline_day_equity    REAL NOT NULL,
                baseline_day_date      TEXT NOT NULL,
                halt_day               INTEGER NOT NULL DEFAULT 0,
                baseline_week_equity   REAL NOT NULL,
                baseline_week_iso      TEXT NOT NULL,
                halt_week              INTEGER NOT NULL DEFAULT 0,
                last_equity            REAL NOT NULL,
                updated_at             TEXT NOT NULL
            )
        """)
        self._conn.commit()

    def _load(self) -> None:
        row = self._conn.execute(
            "SELECT * FROM drawdown_state WHERE id = 1"
        ).fetchone()
        if row is None:
            self._state = None
            return
        self._state = BreakerState(
            baseline_day_equity=float(row["baseline_day_equity"]),
            baseline_day_date=str(row["baseline_day_date"]),
            halt_day=bool(row["halt_day"]),
            baseline_week_equity=float(row["baseline_week_equity"]),
            baseline_week_iso=str(row["baseline_week_iso"]),
            halt_week=bool(row["halt_week"]),
            last_equity=float(row["last_equity"]),
        )

    def _save(self) -> None:
        assert self._state is not None
        s = self._state
        self._conn.execute(
            """
            INSERT INTO drawdown_state
              (id, baseline_day_equity, baseline_day_date, halt_day,
               baseline_week_equity, baseline_week_iso, halt_week,
               last_equity, updated_at)
            VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
              baseline_day_equity  = excluded.baseline_day_equity,
              baseline_day_date    = excluded.baseline_day_date,
              halt_day             = excluded.halt_day,
              baseline_week_equity = excluded.baseline_week_equity,
              baseline_week_iso    = excluded.baseline_week_iso,
              halt_week            = excluded.halt_week,
              last_equity          = excluded.last_equity,
              updated_at           = excluded.updated_at
            """,
            (
                s.baseline_day_equity, s.baseline_day_date, int(s.halt_day),
                s.baseline_week_equity, s.baseline_week_iso, int(s.halt_week),
                s.last_equity, self._clock().isoformat(),
            ),
        )
        self._conn.commit()

    def update_equity(self, current_equity: float) -> None:
        """Snapshot baselines at period rollover; evaluate breakers; persist."""
        now = self._clock()
        today_iso = now.date().isoformat()
        week_iso = _iso_week_key(now.date())

        if self._state is None:
            self._state = BreakerState(
                baseline_day_equity=current_equity,
                baseline_day_date=today_iso,
                halt_day=False,
                baseline_week_equity=current_equity,
                baseline_week_iso=week_iso,
                halt_week=False,
                last_equity=current_equity,
            )
            log.info(
                "DrawdownBreaker ARMED: day_baseline=%.2f (%s) week_baseline=%.2f (%s) "
                "caps: daily=%.1f%% weekly=%.1f%%",
                current_equity, today_iso, current_equity, week_iso,
                self._daily_cap * 100, self._weekly_cap * 100,
            )
            self._save()
            return

        s = self._state

        # Daily rollover: new UTC day -> re-baseline + clear halt.
        if s.baseline_day_date != today_iso:
            was_halted = s.halt_day
            s.baseline_day_equity = current_equity
            s.baseline_day_date = today_iso
            s.halt_day = False
            if was_halted:
                log.info(
                    "DrawdownBreaker DAILY HALT CLEARED: new UTC day %s, "
                    "new day_baseline=%.2f", today_iso, current_equity,
                )
            else:
                log.info(
                    "DrawdownBreaker daily rollover: day_baseline=%.2f (%s)",
                    current_equity, today_iso,
                )

        # Weekly rollover: new ISO week -> re-baseline + clear halt.
        if s.baseline_week_iso != week_iso:
            was_halted = s.halt_week
            s.baseline_week_equity = current_equity
            s.baseline_week_iso = week_iso
            s.halt_week = False
            if was_halted:
                log.info(
                    "DrawdownBreaker WEEKLY HALT CLEARED: new ISO week %s, "
                    "new week_baseline=%.2f", week_iso, current_equity,
                )
            else:
                log.info(
                    "DrawdownBreaker weekly rollover: week_baseline=%.2f (%s)",
                    current_equity, week_iso,
                )

        s.last_equity = current_equity

        # Evaluate trips (only if not already halted this period).
        if not s.halt_day and s.baseline_day_equity > 0:
            daily_dd = (s.baseline_day_equity - current_equity) / s.baseline_day_equity
            if daily_dd > self._daily_cap:
                s.halt_day = True
                log.warning(
                    "DrawdownBreaker DAILY TRIPPED: equity=%.2f baseline=%.2f "
                    "dd=%.2f%% > cap=%.2f%% — halting new entries until UTC day %s",
                    current_equity, s.baseline_day_equity,
                    daily_dd * 100, self._daily_cap * 100,
                    (now.date() + timedelta(days=1)).isoformat(),
                )

        if not s.halt_week and s.baseline_week_equity > 0:
            weekly_dd = (s.baseline_week_equity - current_equity) / s.baseline_week_equity
            if weekly_dd > self._weekly_cap:
                s.halt_week = True
                log.warning(
                    "DrawdownBreaker WEEKLY TRIPPED: equity=%.2f baseline=%.2f "
                    "dd=%.2f%% > cap=%.2f%% — halting new entries until next UTC Monday",
                    current_equity, s.baseline_week_equity,
                    weekly_dd * 100, self._weekly_cap * 100,
                )

        self._save()

    def can_trade(self) -> bool:
        if self._state is None:
            return True
        return not (self._state.halt_day or self._state.halt_week)

    def state(self) -> BreakerState | None:
        return self._state

    def reason(self) -> str:
        """Human-readable reason when can_trade() is False."""
        if self._state is None:
            return ""
        parts = []
        if self._state.halt_day:
            parts.append(f"daily DD halt (baseline={self._state.baseline_day_equity:.2f})")
        if self._state.halt_week:
            parts.append(f"weekly DD halt (baseline={self._state.baseline_week_equity:.2f})")
        return "; ".join(parts)

    def close(self) -> None:
        self._conn.close()
