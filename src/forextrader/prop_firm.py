"""Prop firm challenge guard -- enforces daily/total drawdown limits and profit targets."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

log = logging.getLogger(__name__)


@dataclass
class PropFirmConfig:
    """Configuration for a specific prop firm challenge."""
    firm_name: str = "IC Funded"
    account_size: float = 10_000.0
    phase: int = 1

    # Phase 1 defaults (IC Funded)
    profit_target_pct: float = 10.0
    daily_dd_pct: float = 4.0
    total_dd_pct: float = 8.0
    min_trading_days: int = 3
    risk_per_trade_pct: float = 1.5

    @property
    def profit_target(self) -> float:
        return self.account_size * self.profit_target_pct / 100

    @property
    def daily_dd_limit(self) -> float:
        return self.account_size * self.daily_dd_pct / 100

    @property
    def total_dd_limit(self) -> float:
        return self.account_size * self.total_dd_pct / 100

    @property
    def risk_per_trade(self) -> float:
        return self.account_size * self.risk_per_trade_pct / 100


@dataclass
class DailyRecord:
    date: str
    starting_balance: float
    current_pnl: float = 0.0
    trades: int = 0
    wins: int = 0
    losses: int = 0


class PropFirmGuard:
    """Enforces prop firm drawdown rules in real-time.

    Tracks daily P&L, total drawdown, and profit target progress.
    Auto-pauses trading before hitting hard limits with a safety buffer.
    """

    SAFETY_BUFFER_PCT = 0.7  # pause at 70% of limit (e.g., 2.8% of 4%)

    def __init__(self, config: PropFirmConfig | None = None) -> None:
        self._config = config or PropFirmConfig()
        self._starting_balance = self._config.account_size
        self._current_balance = self._starting_balance
        self._today: DailyRecord | None = None
        self._daily_history: list[DailyRecord] = []
        self._total_pnl = 0.0
        self._high_water_mark = self._starting_balance
        self._paused = False
        self._pause_reason = ""

    @property
    def config(self) -> PropFirmConfig:
        return self._config

    def _ensure_today(self) -> DailyRecord:
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if self._today is None or self._today.date != today_str:
            if self._today is not None:
                self._daily_history.append(self._today)
            self._today = DailyRecord(
                date=today_str,
                starting_balance=self._current_balance,
            )
        return self._today

    def record_trade(self, pnl_usd: float, won: bool) -> None:
        """Record a closed trade's P&L."""
        day = self._ensure_today()
        day.current_pnl += pnl_usd
        day.trades += 1
        if won:
            day.wins += 1
        else:
            day.losses += 1

        self._total_pnl += pnl_usd
        self._current_balance += pnl_usd
        self._high_water_mark = max(self._high_water_mark, self._current_balance)

        self._check_limits()

    def can_trade(self) -> tuple[bool, str]:
        """Check if trading is allowed right now."""
        self._ensure_today()
        self._check_limits()

        if self._paused:
            return False, self._pause_reason

        # Check if profit target reached
        if self._total_pnl >= self._config.profit_target:
            return False, (
                f"PROFIT TARGET REACHED! +${self._total_pnl:,.0f} "
                f"(target: ${self._config.profit_target:,.0f})"
            )

        return True, "OK"

    def _check_limits(self) -> None:
        """Check daily and total drawdown limits."""
        day = self._ensure_today()

        # Daily drawdown check (with safety buffer)
        daily_soft_limit = self._config.daily_dd_limit * self.SAFETY_BUFFER_PCT
        if day.current_pnl < 0 and abs(day.current_pnl) >= daily_soft_limit:
            self._paused = True
            self._pause_reason = (
                f"DAILY DD LIMIT: today's loss ${abs(day.current_pnl):,.0f} "
                f"approaching ${self._config.daily_dd_limit:,.0f} limit "
                f"(paused at {self.SAFETY_BUFFER_PCT*100:.0f}% threshold)"
            )
            log.warning("PropFirmGuard: %s", self._pause_reason)
            return

        # Total drawdown check (with safety buffer)
        total_dd = self._starting_balance - self._current_balance
        total_soft_limit = self._config.total_dd_limit * self.SAFETY_BUFFER_PCT
        if total_dd > 0 and total_dd >= total_soft_limit:
            self._paused = True
            self._pause_reason = (
                f"TOTAL DD LIMIT: drawdown ${total_dd:,.0f} "
                f"approaching ${self._config.total_dd_limit:,.0f} limit "
                f"(paused at {self.SAFETY_BUFFER_PCT*100:.0f}% threshold)"
            )
            log.warning("PropFirmGuard: %s", self._pause_reason)
            return

        # Reset pause if new day and within limits
        if self._paused and day.current_pnl >= 0:
            remaining_dd = self._config.total_dd_limit - max(0, self._starting_balance - self._current_balance)
            if remaining_dd > total_soft_limit:
                self._paused = False
                self._pause_reason = ""
                log.info("PropFirmGuard: trading resumed (new day, within limits)")

    def max_risk_per_trade(self) -> float:
        """Calculate maximum risk per trade based on remaining daily headroom."""
        day = self._ensure_today()

        daily_headroom = self._config.daily_dd_limit - abs(min(0, day.current_pnl))
        total_dd = max(0, self._starting_balance - self._current_balance)
        total_headroom = self._config.total_dd_limit - total_dd

        headroom = min(daily_headroom, total_headroom)
        # Never risk more than half the remaining headroom
        safe_risk = headroom * 0.5
        # Also cap at configured risk per trade
        return min(safe_risk, self._config.risk_per_trade)

    def status(self) -> dict:
        """Current challenge status for logging/Telegram."""
        day = self._ensure_today()
        total_dd = max(0, self._starting_balance - self._current_balance)
        trading_days = len(self._daily_history) + (1 if day.trades > 0 else 0)

        return {
            "balance": self._current_balance,
            "total_pnl": self._total_pnl,
            "progress_pct": (self._total_pnl / self._config.profit_target * 100)
                           if self._config.profit_target > 0 else 0,
            "daily_pnl": day.current_pnl,
            "daily_dd_used_pct": (abs(min(0, day.current_pnl)) / self._config.daily_dd_limit * 100)
                                if self._config.daily_dd_limit > 0 else 0,
            "total_dd": total_dd,
            "total_dd_used_pct": (total_dd / self._config.total_dd_limit * 100)
                                if self._config.total_dd_limit > 0 else 0,
            "trading_days": trading_days,
            "min_days_needed": self._config.min_trading_days,
            "paused": self._paused,
            "pause_reason": self._pause_reason,
            "today_trades": day.trades,
            "today_wins": day.wins,
        }

    def status_str(self) -> str:
        """Human-readable status string."""
        s = self.status()
        lines = [
            f"Challenge: {self._config.firm_name} Phase {self._config.phase}",
            f"Balance: ${s['balance']:,.0f} (P&L: ${s['total_pnl']:+,.0f})",
            f"Progress: {s['progress_pct']:.1f}% of ${self._config.profit_target:,.0f} target",
            f"Daily DD: {s['daily_dd_used_pct']:.1f}% used (today: ${s['daily_pnl']:+,.0f})",
            f"Total DD: {s['total_dd_used_pct']:.1f}% used (${s['total_dd']:,.0f} / ${self._config.total_dd_limit:,.0f})",
            f"Trading days: {s['trading_days']} / {s['min_days_needed']} min",
        ]
        if s["paused"]:
            lines.append(f"STATUS: PAUSED -- {s['pause_reason']}")
        else:
            lines.append("STATUS: ACTIVE")
        return "\n".join(lines)
