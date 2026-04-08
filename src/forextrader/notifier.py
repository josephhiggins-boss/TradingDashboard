"""Send trade signals and status updates to Telegram."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from forextrader.strategies import Signal

log = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org"
PREFIX = "[FOREX]"


class TelegramNotifier:
    def __init__(self, bot_token: str, chat_id: str) -> None:
        self._token = bot_token
        self._chat_id = chat_id
        self._http = httpx.Client(timeout=httpx.Timeout(15.0))
        self._base = f"{TELEGRAM_API}/bot{self._token}"

    def close(self) -> None:
        self._http.close()

    def send(self, text: str, *, parse_mode: str = "HTML") -> bool:
        try:
            r = self._http.post(
                f"{self._base}/sendMessage",
                json={
                    "chat_id": self._chat_id,
                    "text": f"{PREFIX} {text}",
                    "parse_mode": parse_mode,
                    "disable_web_page_preview": True,
                },
            )
            if r.status_code != 200:
                log.warning("Telegram send failed (%s): %s", r.status_code, r.text[:200])
                return False
            return True
        except Exception:
            log.warning("Telegram send error", exc_info=True)
            return False

    def notify_startup(self, *, symbols: list[str], lot_size: float, demo: bool) -> None:
        mode = "🟢 DEMO" if demo else "🔴 LIVE"
        syms = ", ".join(symbols)
        self.send(
            f"<b>Forex Trader Started</b>\n\n"
            f"Mode: {mode}\n"
            f"Symbols: {syms}\n"
            f"Lot size: {lot_size}"
        )

    def notify_signal(self, signal: Signal, *, demo: bool) -> None:
        icon = "🟢" if signal.side.value == "BUY" else "🔴"
        mode = "LIVE" if not demo else "DEMO"
        self.send(
            f"{icon} <b>[{mode}] {signal.side.value} {signal.symbol}</b>\n\n"
            f"Strategy: {signal.strategy}\n"
            f"Price: {signal.price:.5f}\n"
            f"SL: {signal.sl:.5f} | TP: {signal.tp:.5f}\n"
            f"Reason: {_esc(signal.reason)}"
        )

    def notify_fill(self, signal: Signal, result: dict[str, Any]) -> None:
        order_id = result.get("order", "?")
        self.send(
            f"✅ <b>Order filled</b> {signal.symbol}\n"
            f"Order: <code>{order_id}</code>"
        )

    def notify_error(self, message: str) -> None:
        self.send(f"⚠️ <b>Error</b>\n{_esc(message)}")

    def notify_shutdown(self) -> None:
        self.send("⏹ <b>Forex Trader stopped</b>")


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
