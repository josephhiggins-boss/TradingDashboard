"""Economic calendar filter -- blocks trades near high-impact news events."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx

log = logging.getLogger(__name__)

CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
CACHE_TTL = 6 * 3600  # 6 hours

# Which currencies affect which symbols
_CURRENCY_TO_SYMBOLS: dict[str, list[str]] = {
    "USD": [
        "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "XAUUSD", "USDCAD", "USDCHF", "NZDUSD",
        "BTCUSD", "ETHUSD",
    ],
    "EUR": ["EURUSD"],
    "GBP": ["GBPUSD"],
    "JPY": ["USDJPY"],
    "AUD": ["AUDUSD"],
    "CAD": ["USDCAD"],
    "CHF": ["USDCHF"],
    "NZD": ["NZDUSD"],
    "CNY": ["XAUUSD"],
}


@dataclass
class EconomicEvent:
    title: str
    currency: str
    impact: str  # "High", "Medium", "Low", "Holiday"
    dt: datetime
    affected_symbols: list[str]


class CalendarFilter:
    """Fetches economic calendar data and blocks trades near high-impact events."""

    def __init__(
        self,
        buffer_before_hours: float = 4.0,
        buffer_after_hours: float = 1.0,
    ) -> None:
        self._buffer_before = timedelta(hours=buffer_before_hours)
        self._buffer_after = timedelta(hours=buffer_after_hours)
        self._events: list[EconomicEvent] = []
        self._last_fetch: float = 0.0
        self._http = httpx.Client(
            timeout=httpx.Timeout(10.0),
            headers={"User-Agent": "ForexTrader/1.0"},
            follow_redirects=True,
        )

    def close(self) -> None:
        self._http.close()

    def _is_stale(self) -> bool:
        return (time.time() - self._last_fetch) > CACHE_TTL

    def fetch_events(self) -> list[EconomicEvent]:
        """Fetch this week's economic events from Forex Factory feed."""
        try:
            resp = self._http.get(CALENDAR_URL)
            if resp.status_code != 200:
                log.warning("Calendar API returned %d", resp.status_code)
                return self._events

            data = resp.json()
            events: list[EconomicEvent] = []

            for item in data:
                impact = item.get("impact", "")
                if impact not in ("High", "Medium"):
                    continue

                title = item.get("title", "")
                currency = item.get("country", "").upper()
                date_str = item.get("date", "")

                if not date_str or not currency:
                    continue

                try:
                    dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                except (ValueError, TypeError):
                    continue

                affected = _CURRENCY_TO_SYMBOLS.get(currency, [])
                events.append(EconomicEvent(
                    title=title,
                    currency=currency,
                    impact=impact,
                    dt=dt,
                    affected_symbols=affected,
                ))

            self._events = events
            self._last_fetch = time.time()
            log.info("Calendar: fetched %d high/medium-impact events", len(events))
            return events

        except Exception:
            log.warning("Failed to fetch economic calendar", exc_info=True)
            return self._events

    def _ensure_fresh(self) -> None:
        if self._is_stale():
            self.fetch_events()

    def has_upcoming_event(self, symbol: str) -> tuple[bool, str]:
        """Check if a high-impact event is near for the given symbol.

        Returns (should_block, reason).
        """
        self._ensure_fresh()

        now = datetime.now(timezone.utc)
        sym = symbol.upper()

        for event in self._events:
            if event.impact != "High":
                continue
            if sym not in event.affected_symbols:
                continue

            window_start = event.dt - self._buffer_before
            window_end = event.dt + self._buffer_after

            if window_start <= now <= window_end:
                delta = event.dt - now
                if delta.total_seconds() > 0:
                    mins = int(delta.total_seconds() / 60)
                    when = f"in {mins}min"
                else:
                    mins = int(-delta.total_seconds() / 60)
                    when = f"{mins}min ago"

                reason = f"{event.currency} {event.title} ({event.impact}) {when}"
                log.info("Calendar BLOCK %s: %s", sym, reason)
                return True, reason

        return False, ""

    def upcoming_events_str(self, hours_ahead: float = 24.0) -> str:
        """Summary of upcoming events for logging/Telegram."""
        self._ensure_fresh()
        now = datetime.now(timezone.utc)
        cutoff = now + timedelta(hours=hours_ahead)
        upcoming = [
            e for e in self._events
            if e.impact == "High" and now <= e.dt <= cutoff
        ]
        if not upcoming:
            return "No high-impact events in next 24h"

        lines = []
        for e in sorted(upcoming, key=lambda x: x.dt):
            delta = e.dt - now
            hrs = int(delta.total_seconds() / 3600)
            mins = int((delta.total_seconds() % 3600) / 60)
            lines.append(f"  {e.currency} {e.title} in {hrs}h{mins}m")
        return "\n".join(lines)
