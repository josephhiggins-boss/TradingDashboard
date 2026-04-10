"""Send trade signals and status updates to Telegram."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import httpx

from forextrader.instruments import get_pip_size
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
        self._open_times: dict[str, str] = {}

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
        mode = "\U0001f7e2 DEMO" if demo else "\U0001f534 LIVE"
        syms = ", ".join(symbols)
        self.send(
            f"<b>Forex Trader Started</b>\n\n"
            f"Mode: {mode}\n"
            f"Symbols: {syms}\n"
            f"Lot size: {lot_size}"
        )

    def notify_signal(
        self, signal: Signal, *, demo: bool,
        regime: str = "", llm_score: int | None = None, llm_reasoning: str = "",
    ) -> None:
        icon = "\U0001f7e2" if signal.side.value == "BUY" else "\U0001f534"
        mode = "LIVE" if not demo else "DEMO"
        pip_size = get_pip_size(signal.symbol)
        sl_pips = abs(signal.price - signal.sl) / pip_size
        tp_pips = abs(signal.tp - signal.price) / pip_size
        rr = tp_pips / sl_pips if sl_pips > 0 else 0

        lines = [
            f"{icon} <b>[{mode}] {signal.side.value} {signal.symbol}</b>",
            "",
            f"\U0001f4ca Strategy: <b>{signal.strategy}</b>",
            f"\U0001f4b0 Entry: <code>{signal.price:.5f}</code>",
            f"\U0001f6d1 SL: <code>{signal.sl:.5f}</code> ({sl_pips:.0f} pips)",
            f"\U0001f3af TP: <code>{signal.tp:.5f}</code> ({tp_pips:.0f} pips)",
            f"\u2696\ufe0f R:R = <b>1:{rr:.1f}</b>",
        ]
        if regime:
            lines.append(f"\U0001f30d Regime: <b>{regime}</b>")
        if llm_score is not None:
            lines.append(f"\U0001f916 LLM: <b>{llm_score}/10</b>")
            if llm_reasoning:
                lines.append(f"   {_esc(llm_reasoning[:100])}")
        lines.append(f"\U0001f4dd {_esc(signal.reason)}")

        self._open_times[signal.symbol] = datetime.now(timezone.utc).isoformat()
        self.send("\n".join(lines))

    def notify_fill(self, signal: Signal, result: dict[str, Any]) -> None:
        order_id = result.get("order", "?")
        self.send(
            f"\u2705 <b>Order filled</b> {signal.symbol}\n"
            f"Order: <code>{order_id}</code>"
        )

    def notify_close(
        self, pos: Any, outcome: str, pnl_pips: float,
        balance: float = 0.0,
    ) -> None:
        icon = "\u2705" if outcome == "tp" else "\u274c"
        label = "TP HIT" if outcome == "tp" else "SL HIT"
        pnl_sign = f"{pnl_pips:+.1f}"

        pip_size = get_pip_size(pos.symbol)
        sl_pips = abs(pos.entry_price - pos.sl) / pip_size
        tp_pips = abs(pos.tp - pos.entry_price) / pip_size

        from forextrader.instruments import pip_value_per_lot
        pnl_money = pnl_pips * pip_value_per_lot(pos.symbol) * pos.lot_size
        pnl_pct = (pnl_money / balance * 100) if balance > 0 else 0

        duration = ""
        opened = self._open_times.pop(pos.symbol, "")
        if opened:
            try:
                dt_open = datetime.fromisoformat(opened)
                dt_now = datetime.now(timezone.utc)
                delta = dt_now - dt_open
                hours = int(delta.total_seconds() // 3600)
                mins = int((delta.total_seconds() % 3600) // 60)
                duration = f"\n\u23f1 Duration: {hours}h {mins}m"
            except Exception:
                pass

        self.send(
            f"{icon} <b>{label}: {pos.side.value} {pos.symbol}</b>\n\n"
            f"Strategy: {pos.strategy}\n"
            f"Entry: {pos.entry_price:.5f}\n"
            f"SL: {pos.sl:.5f} ({sl_pips:.0f}p) | TP: {pos.tp:.5f} ({tp_pips:.0f}p)\n"
            f"P&amp;L: <b>{pnl_sign} pips</b> (${pnl_money:+.2f} / {pnl_pct:+.1f}%)"
            f"{duration}"
        )

    def notify_error(self, message: str) -> None:
        self.send(f"\u26a0\ufe0f <b>Error</b>\n{_esc(message)}")

    def notify_shutdown(self) -> None:
        self.send("\u23f9 <b>Forex Trader stopped</b>")


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
