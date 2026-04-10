"""Telegram command handler -- polls for /commands and responds."""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from forextrader.ledger import Ledger
from forextrader.reporter import generate_weekly_report

if TYPE_CHECKING:
    from forextrader.paper_tracker import PaperTracker
    from forextrader.risk_guard import RiskGuard
    from forextrader.sentiment import SentimentEngine

log = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org"


class CommandHandler:
    """Polls Telegram for incoming commands and replies with ledger data."""

    COMMANDS = {
        "/trades": "Show last 10 trades",
        "/today": "Show today's trades",
        "/stats": "Show overall statistics",
        "/pnl": "Show profit & loss summary",
        "/open": "Show open positions with unrealized P&L",
        "/pair": "Show trades for a symbol (e.g. /pair EURUSD)",
        "/risk": "Show risk guard status & daily limits",
        "/report": "Weekly performance report vs backtest",
        "/sentiment": "Current market sentiment analysis",
        "/analyze": "Run LLM analysis now (on-demand)",
        "/ask": "Ask the AI anything (e.g. /ask Why not trading XAUUSD?)",
        "/help": "Show available commands",
    }

    def __init__(
        self,
        bot_token: str,
        chat_id: str,
        ledger: Ledger,
        *,
        prefix: str = "[FOREX]",
        poll_interval: int = 3,
        data_dir: Path | None = None,
        openai_api_key: str = "",
    ) -> None:
        self._token = bot_token
        self._chat_id = chat_id
        self._ledger = ledger
        self._prefix = prefix
        self._poll_interval = poll_interval
        self._base = f"{TELEGRAM_API}/bot{self._token}"
        self._http = httpx.Client(timeout=httpx.Timeout(30.0))
        self._offset = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._paper: PaperTracker | None = None
        self._risk_guard: RiskGuard | None = None
        self._sentiment: SentimentEngine | None = None
        self._data_dir = data_dir or Path("data")
        self._openai_api_key = openai_api_key

    def set_paper_tracker(self, paper: PaperTracker) -> None:
        self._paper = paper

    def set_risk_guard(self, guard: RiskGuard) -> None:
        self._risk_guard = guard

    def set_sentiment(self, engine: SentimentEngine) -> None:
        self._sentiment = engine

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True, name="tg-commands")
        self._thread.start()
        log.info("Telegram command handler started")

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self._http.close()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._poll()
            except Exception:
                log.debug("Command poll error", exc_info=True)
            self._stop.wait(self._poll_interval)

    def _poll(self) -> None:
        r = self._http.get(
            f"{self._base}/getUpdates",
            params={"offset": self._offset, "timeout": 10, "allowed_updates": '["message"]'},
        )
        if r.status_code != 200:
            return
        data = r.json()
        for update in data.get("result", []):
            self._offset = update["update_id"] + 1
            msg = update.get("message", {})
            if str(msg.get("chat", {}).get("id")) != self._chat_id:
                continue
            text = (msg.get("text") or "").strip()
            self._handle(text)

    def _handle(self, text: str) -> None:
        lower = text.lower().split("@")[0]
        if lower == "/trades":
            self._cmd_trades()
        elif lower == "/today":
            self._cmd_today()
        elif lower == "/stats":
            self._cmd_stats()
        elif lower == "/pnl":
            self._cmd_pnl()
        elif lower == "/open":
            self._cmd_open()
        elif lower.startswith("/pair"):
            parts = text.upper().split()
            sym = parts[1] if len(parts) > 1 else ""
            self._cmd_pair(sym)
        elif lower == "/risk":
            self._cmd_risk()
        elif lower == "/report":
            self._cmd_report()
        elif lower == "/sentiment":
            self._cmd_sentiment()
        elif lower == "/analyze":
            self._cmd_analyze()
        elif lower.startswith("/ask"):
            question = text[4:].strip() if len(text) > 4 else ""
            self._cmd_ask(question)
        elif lower == "/help":
            self._cmd_help()

    def _cmd_trades(self) -> None:
        rows = self._ledger.recent(10)
        if not rows:
            self._reply("No trades recorded yet.")
            return
        lines = [f"<b>Last {len(rows)} trades:</b>\n"]
        for t in rows:
            icon = "\U0001f7e2" if t["side"] == "BUY" else "\U0001f534"
            ts_short = t["ts"][:16].replace("T", " ")
            mode_tag = f"[{t['mode']}]"
            strat = t["strategy"] or "?"
            lines.append(
                f"{icon} {t['side']} <b>{t['symbol']}</b> @ {t['price']:.5f}\n"
                f"   SL={t['sl']:.5f} TP={t['tp']:.5f} ({strat})\n"
                f"   {ts_short} {mode_tag} {t['status']}"
            )
        self._reply("\n".join(lines))

    def _cmd_today(self) -> None:
        rows = self._ledger.today()
        if not rows:
            self._reply("No trades today.")
            return
        lines = [f"<b>Today's trades ({len(rows)}):</b>\n"]
        for t in rows:
            icon = "\U0001f7e2" if t["side"] == "BUY" else "\U0001f534"
            ts_short = t["ts"][11:16]
            strat = t["strategy"] or "?"
            lines.append(
                f"{icon} {ts_short} {t['side']} <b>{t['symbol']}</b> "
                f"@ {t['price']:.5f} ({strat})"
            )
        self._reply("\n".join(lines))

    def _cmd_stats(self) -> None:
        s = self._ledger.stats()
        if not s or s.get("total", 0) == 0:
            self._reply("No trades recorded yet.")
            return
        wl = self._ledger.wins_losses()
        pnl = s.get("total_pnl")
        pnl_str = f"${pnl:+.2f}" if pnl is not None else "N/A"
        self._reply(
            f"<b>Trade Statistics</b>\n\n"
            f"Total signals: <b>{s['total']}</b>\n"
            f"Buys: {s['buys']}  |  Sells: {s['sells']}\n"
            f"Filled: {s['filled']}\n"
            f"Wins: {wl['wins']}  |  Losses: {wl['losses']}\n"
            f"P&amp;L: <b>{pnl_str}</b>\n"
            f"First: {(s['first_trade'] or '')[:16]}\n"
            f"Last: {(s['last_trade'] or '')[:16]}"
        )

    def _cmd_pair(self, symbol: str) -> None:
        if not symbol:
            self._reply("Usage: /pair EURUSD")
            return
        rows = self._ledger.by_symbol(symbol, limit=10)
        if not rows:
            self._reply(f"No trades for {symbol}.")
            return
        lines = [f"<b>{symbol} — last {len(rows)} trades:</b>\n"]
        for t in rows:
            icon = "\U0001f7e2" if t["side"] == "BUY" else "\U0001f534"
            ts_short = t["ts"][:16].replace("T", " ")
            lines.append(
                f"{icon} {t['side']} @ {t['price']:.5f} ({t['strategy']})\n"
                f"   {ts_short} {t['status']}"
            )
        self._reply("\n".join(lines))

    def _cmd_pnl(self) -> None:
        if not self._paper:
            self._reply("P&L tracking not available (live mode).")
            return
        s = self._paper.stats
        if s["total_trades"] == 0 and s["open_count"] == 0:
            self._reply("No trades yet. Waiting for signals...")
            return

        unrealized = self._paper.unrealized_pnl()
        ur_total = sum(p["pnl_pips"] for p in unrealized)

        wr = f"{s['win_rate']:.0f}%" if s["total_trades"] > 0 else "N/A"
        self._reply(
            f"<b>P&amp;L Summary</b>\n\n"
            f"Closed: <b>{s['total_trades']}</b> trades\n"
            f"Wins: {s['wins']}  |  Losses: {s['losses']}\n"
            f"Win rate: <b>{wr}</b>\n"
            f"Realized P&amp;L: <b>{s['realized_pnl_pips']:+.1f} pips</b>\n\n"
            f"Open: <b>{s['open_count']}</b> positions\n"
            f"Unrealized P&amp;L: <b>{ur_total:+.1f} pips</b>\n\n"
            f"Total: <b>{s['realized_pnl_pips'] + ur_total:+.1f} pips</b>"
        )

    def _cmd_open(self) -> None:
        if not self._paper:
            self._reply("Position tracking not available (live mode).")
            return
        positions = self._paper.unrealized_pnl()
        if not positions:
            self._reply("No open positions.")
            return
        lines = [f"<b>Open Positions ({len(positions)}):</b>\n"]
        for p in positions:
            icon = "\U0001f7e2" if p["side"] == "BUY" else "\U0001f534"
            pnl = p["pnl_pips"]
            pnl_icon = "\U0001f4c8" if pnl >= 0 else "\U0001f4c9"
            lines.append(
                f"{icon} <b>{p['side']} {p['symbol']}</b>\n"
                f"   Entry: {p['entry']:.5f} → Now: {p['current']:.5f}\n"
                f"   SL: {p['sl']:.5f} | TP: {p['tp']:.5f}\n"
                f"   {pnl_icon} P&amp;L: <b>{pnl:+.1f} pips</b> ({p['strategy']})"
            )
        self._reply("\n".join(lines))

    def _cmd_risk(self) -> None:
        if not self._risk_guard:
            self._reply("Risk guard not available.")
            return
        s = self._risk_guard.daily_stats
        status = "\U0001f6d1 PAUSED" if s["paused"] else "\u2705 ACTIVE"
        self._reply(
            f"<b>Risk Guard Status</b>\n\n"
            f"Status: <b>{status}</b>\n"
            + (f"Reason: {_esc(s['pause_reason'])}\n" if s["paused"] else "")
            + f"\nToday ({s['session_date']}):\n"
            f"  Wins: {s['today_wins']}  |  Losses: {s['today_losses']}\n"
            f"  P&amp;L: <b>{s['today_pnl_pips']:+.1f} pips</b>\n"
            f"  Consecutive SL: {s['consecutive_sl']}/{s['max_consecutive_sl']}"
        )

    def _cmd_report(self) -> None:
        paper_stats = self._paper.stats if self._paper else None
        report = generate_weekly_report(self._ledger, paper_stats)
        self._reply(report)

    def _cmd_sentiment(self) -> None:
        if not self._sentiment:
            self._reply("Sentiment engine not available.")
            return
        try:
            snapshot = self._sentiment.snapshot()
            lines = [
                "<b>\U0001f9e0 MARKET SENTIMENT</b>",
                "",
                f"Fear &amp; Greed: <b>{snapshot['fear_greed_label']}</b> ({snapshot['fear_greed_value']})",
                f"Signal: <b>{snapshot['fear_greed_signal']}</b>",
            ]

            llm = snapshot.get("llm_analysis")
            if llm:
                ts = llm["timestamp"][:16].replace("T", " ")
                lines.append("")
                lines.append(f"<b>\U0001f916 LLM Analysis</b> ({ts} UTC)")
                lines.append(f"  {_esc(llm['summary'])}")
                lines.append("")
                lines.append("<b>Per-Asset Bias:</b>")
                for sym, b in llm.get("asset_biases", {}).items():
                    conf = b["confidence"]
                    icon = "\U0001f7e2" if b["bias"] == "bullish" else ("\U0001f534" if b["bias"] == "bearish" else "\u26aa")
                    bar = "\u2588" * (conf // 20) + "\u2591" * (5 - conf // 20)
                    lines.append(
                        f"  {icon} <b>{sym}</b>: {b['bias']} {bar} {conf}%"
                        f"\n     {_esc(b['reasoning'])}"
                    )
                if llm.get("risk_events"):
                    lines.append("")
                    lines.append("<b>Risk Events:</b>")
                    for ev in llm["risk_events"]:
                        lines.append(f"  \u26a0\ufe0f {_esc(ev)}")
            else:
                if snapshot.get("news_headlines"):
                    lines.append("")
                    lines.append("<b>Top Headlines:</b>")
                    for h in snapshot["news_headlines"][:5]:
                        sent = h.get("sentiment", "neutral")
                        icon = "\U0001f7e2" if sent == "bullish" else ("\U0001f534" if sent == "bearish" else "\u26aa")
                        lines.append(f"  {icon} {_esc(h['title'][:80])}")
                if snapshot.get("asset_sentiments"):
                    lines.append("")
                    lines.append("<b>Asset Sentiment (keyword):</b>")
                    for sym, s in snapshot["asset_sentiments"].items():
                        icon = "\U0001f7e2" if s["bias"] == "bullish" else ("\U0001f534" if s["bias"] == "bearish" else "\u26aa")
                        lines.append(f"  {icon} <b>{sym}</b>: {s['bias']} (score: {s['score']:+.2f})")
                lines.append("")
                lines.append("<i>LLM analysis not yet available. Runs at 07:00 &amp; 13:00 UTC, or use /analyze.</i>")

            self._reply("\n".join(lines))
        except Exception:
            log.debug("Sentiment command error", exc_info=True)
            self._reply("Failed to fetch sentiment data.")

    def _cmd_analyze(self) -> None:
        if not self._sentiment:
            self._reply("Sentiment engine not available.")
            return
        self._reply("\U0001f916 Running LLM analysis... (10-20 seconds)")
        try:
            result = self._sentiment.run_llm_analysis()
            if result is None:
                self._reply("LLM not configured. Set OPENAI_API_KEY in .env.")
                return
            lines = [
                "<b>\U0001f916 LLM Analysis Complete</b>",
                "",
                f"{_esc(result.summary)}",
                "",
                "<b>Asset Biases:</b>",
            ]
            for sym, b in result.asset_biases.items():
                icon = "\U0001f7e2" if b.bias == "bullish" else ("\U0001f534" if b.bias == "bearish" else "\u26aa")
                lines.append(f"  {icon} <b>{sym}</b>: {b.bias} ({b.confidence}%) - {_esc(b.reasoning)}")
            if result.risk_events:
                lines.append("")
                lines.append("<b>Risk Events:</b>")
                for ev in result.risk_events:
                    lines.append(f"  \u26a0\ufe0f {_esc(ev)}")
            self._reply("\n".join(lines))
        except Exception:
            log.error("On-demand LLM analysis failed", exc_info=True)
            self._reply("LLM analysis failed. Check logs.")

    def _cmd_ask(self, question: str) -> None:
        if not question:
            self._reply("Usage: /ask Why aren't you trading XAUUSD?")
            return
        if not self._openai_api_key:
            self._reply("OpenAI API key not configured.")
            return

        self._reply("\U0001f916 Thinking...")
        try:
            context_parts = []

            conditions_path = self._data_dir / "conditions.json"
            if conditions_path.exists():
                cond = json.loads(conditions_path.read_text(encoding="utf-8"))
                context_parts.append(f"Market conditions: {json.dumps(cond.get('regimes', {}))}")
                fg = cond.get("fear_greed", {})
                context_parts.append(f"Fear & Greed: {fg.get('value', '?')} ({fg.get('label', '?')})")
                cal = cond.get("calendar_events", [])
                if cal:
                    context_parts.append(f"Calendar blocks: {json.dumps(cal)}")
                setups = cond.get("setups", [])
                for s in setups[:10]:
                    context_parts.append(
                        f"Setup {s['strategy']} {s['symbol']}: {s['readiness']}% ready - {json.dumps(s['conditions'])}"
                    )

            open_path = self._data_dir / "open_positions.json"
            if open_path.exists():
                positions = json.loads(open_path.read_text(encoding="utf-8"))
                if positions:
                    context_parts.append(f"Open positions: {json.dumps(positions)}")
                else:
                    context_parts.append("No open positions.")

            decisions_path = self._data_dir / "decision_log.json"
            if decisions_path.exists():
                decisions = json.loads(decisions_path.read_text(encoding="utf-8"))
                recent = decisions[-10:] if decisions else []
                if recent:
                    context_parts.append(f"Recent decisions: {json.dumps(recent)}")

            if self._paper:
                stats = self._paper.stats
                context_parts.append(
                    f"Trading stats: {stats['total_trades']} trades, "
                    f"{stats['wins']}W/{stats['losses']}L, "
                    f"realized P&L: {stats['realized_pnl_pips']:+.1f} pips"
                )

            import openai
            client = openai.OpenAI(api_key=self._openai_api_key, timeout=30.0)
            resp = client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[
                    {"role": "system", "content": (
                        "You are an AI trading assistant for a Forex bot running on MetaTrader 5. "
                        "Answer concisely (max 300 words). Use the provided market context. "
                        "If asked why the bot isn't trading, explain based on regime, sentiment, "
                        "setup proximity, and recent decisions."
                    )},
                    {"role": "user", "content": f"Context:\n{chr(10).join(context_parts)}\n\nQuestion: {question}"},
                ],
                max_tokens=500,
                temperature=0.3,
            )
            answer = resp.choices[0].message.content or "No response."
            self._reply(f"\U0001f916 <b>AI Answer:</b>\n\n{_esc(answer)}")
        except Exception:
            log.error("Ask command failed", exc_info=True)
            self._reply("Failed to get AI response. Check logs.")

    def _cmd_help(self) -> None:
        lines = [f"<b>Available commands:</b>\n"]
        for cmd, desc in self.COMMANDS.items():
            lines.append(f"  {cmd} — {desc}")
        self._reply("\n".join(lines))

    def _reply(self, text: str) -> None:
        try:
            self._http.post(
                f"{self._base}/sendMessage",
                json={
                    "chat_id": self._chat_id,
                    "text": f"{self._prefix} {text}",
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
            )
        except Exception:
            log.debug("Failed to reply to command", exc_info=True)


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
