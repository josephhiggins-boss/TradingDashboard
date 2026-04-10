"""Daily loss limit and consecutive-SL guard."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger(__name__)


class RiskGuard:
    """
    Tracks consecutive stop-loss hits within a trading session.
    After `max_consecutive_sl` losses, blocks new signals until the next session.
    Resets at `session_start_utc` each day.
    """

    def __init__(
        self,
        max_consecutive_sl: int = 2,
        session_start_utc: int = 7,
    ) -> None:
        self._max_sl = max_consecutive_sl
        self._session_start = session_start_utc
        self._consecutive_sl = 0
        self._paused = False
        self._pause_reason = ""
        self._today_wins = 0
        self._today_losses = 0
        self._today_pnl_pips = 0.0
        self._last_reset_date: str = ""
        self._maybe_reset()

    def _maybe_reset(self) -> None:
        """Reset counters if we've crossed into a new trading session."""
        now = datetime.now(timezone.utc)
        today = now.strftime("%Y-%m-%d")
        if today != self._last_reset_date and now.hour >= self._session_start:
            self._consecutive_sl = 0
            self._paused = False
            self._pause_reason = ""
            self._today_wins = 0
            self._today_losses = 0
            self._today_pnl_pips = 0.0
            self._last_reset_date = today
            log.debug("RiskGuard reset for new session %s", today)

    def record_close(self, pnl_pips: float, outcome: str) -> None:
        """Called when a paper/live position closes. outcome is 'tp' or 'sl'."""
        self._maybe_reset()
        self._today_pnl_pips += pnl_pips

        if outcome == "sl":
            self._today_losses += 1
            self._consecutive_sl += 1
            log.info(
                "RiskGuard: SL hit #%d/%d (daily P&L: %+.1f pips)",
                self._consecutive_sl, self._max_sl, self._today_pnl_pips,
            )
            if self._consecutive_sl >= self._max_sl and not self._paused:
                self._paused = True
                self._pause_reason = (
                    f"{self._consecutive_sl} consecutive SL hits "
                    f"(daily P&L: {self._today_pnl_pips:+.1f} pips)"
                )
                log.warning("RiskGuard PAUSED: %s", self._pause_reason)
        else:
            self._today_wins += 1
            self._consecutive_sl = 0

    def can_trade(self) -> bool:
        """Returns False if the guard has paused trading for this session."""
        self._maybe_reset()
        return not self._paused

    @property
    def daily_stats(self) -> dict[str, Any]:
        self._maybe_reset()
        return {
            "paused": self._paused,
            "pause_reason": self._pause_reason,
            "consecutive_sl": self._consecutive_sl,
            "max_consecutive_sl": self._max_sl,
            "today_wins": self._today_wins,
            "today_losses": self._today_losses,
            "today_pnl_pips": round(self._today_pnl_pips, 1),
            "session_date": self._last_reset_date,
        }
