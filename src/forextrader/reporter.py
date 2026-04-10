"""Weekly performance report -- compares live results against backtest benchmarks."""

from __future__ import annotations

import logging
from typing import Any

from forextrader.ledger import Ledger

log = logging.getLogger(__name__)

BACKTEST_BENCHMARKS: dict[str, dict[str, float]] = {
    "EURUSD": {"pnl_6m": 267.6, "trades_6m": 143, "win_rate": 27.0, "profit_factor": 1.44},
    "GBPUSD": {"pnl_6m": 217.0, "trades_6m": 144, "win_rate": 32.0, "profit_factor": 1.18},
    "USDJPY": {"pnl_6m": 21.0,  "trades_6m": 117, "win_rate": 25.0, "profit_factor": 1.02},
    "XAUUSD": {"pnl_6m": 1107.5,"trades_6m": 105, "win_rate": 41.0, "profit_factor": 1.09},
    "AUDUSD": {"pnl_6m": 84.9,  "trades_6m": 139, "win_rate": 25.0, "profit_factor": 1.15},
}

TOTAL_BACKTEST_PNL_WEEKLY = sum(b["pnl_6m"] for b in BACKTEST_BENCHMARKS.values()) / 26


def generate_weekly_report(
    ledger: Ledger,
    paper_stats: dict[str, Any] | None = None,
) -> str:
    """Build an HTML-formatted weekly performance report."""
    ws = ledger.weekly_stats(weeks=1)
    by_sym = ledger.weekly_by_symbol(weeks=1)

    total = ws.get("total") or 0
    wins = ws.get("wins") or 0
    losses = ws.get("losses") or 0
    total_pnl = ws.get("total_pnl") or 0.0
    avg_pnl = ws.get("avg_pnl") or 0.0
    best = ws.get("best_trade") or 0.0
    worst = ws.get("worst_trade") or 0.0
    wr = (wins / max(total, 1)) * 100

    expected_weekly = TOTAL_BACKTEST_PNL_WEEKLY
    pct_of_expected = (total_pnl / expected_weekly * 100) if expected_weekly > 0 else 0

    health = "ON TRACK" if pct_of_expected >= 70 else ("BELOW TARGET" if pct_of_expected >= 30 else "UNDERPERFORMING")
    health_icon = "\u2705" if pct_of_expected >= 70 else ("\u26a0\ufe0f" if pct_of_expected >= 30 else "\u274c")

    lines = [
        "<b>\U0001f4ca WEEKLY PERFORMANCE REPORT</b>",
        "",
        f"<b>Overall:</b>",
        f"  Trades: <b>{total}</b> (W:{wins} / L:{losses})",
        f"  Win Rate: <b>{wr:.0f}%</b>",
        f"  P&amp;L: <b>{total_pnl:+.1f} pips</b>",
        f"  Avg trade: {avg_pnl:+.1f} pips",
        f"  Best: {best:+.1f} | Worst: {worst:+.1f}",
        "",
        f"<b>vs Backtest:</b>",
        f"  Expected weekly: ~{expected_weekly:+.1f} pips",
        f"  Actual: {total_pnl:+.1f} pips ({pct_of_expected:.0f}%)",
        f"  {health_icon} <b>{health}</b>",
    ]

    if by_sym:
        lines.append("")
        lines.append("<b>Per Symbol:</b>")
        for s in by_sym:
            sym = s["symbol"]
            bt = BACKTEST_BENCHMARKS.get(sym, {})
            bt_weekly = bt.get("pnl_6m", 0) / 26 if bt else 0
            sym_pnl = s["pnl"] or 0
            sym_trades = s["trades"] or 0
            sym_wins = s["wins"] or 0
            sym_wr = (sym_wins / max(sym_trades, 1)) * 100
            delta = sym_pnl - bt_weekly
            icon = "\u2705" if delta >= 0 else "\u274c"
            lines.append(
                f"  {icon} <b>{sym}</b>: {sym_pnl:+.1f} pips "
                f"({sym_trades} trades, {sym_wr:.0f}% WR) "
                f"[expect ~{bt_weekly:+.1f}]"
            )

    if paper_stats:
        lines.append("")
        lines.append("<b>Cumulative (all time):</b>")
        lines.append(
            f"  {paper_stats.get('total_trades', 0)} trades | "
            f"{paper_stats.get('realized_pnl_pips', 0):+.1f} pips realized"
        )

    if total == 0:
        lines = [
            "<b>\U0001f4ca WEEKLY PERFORMANCE REPORT</b>",
            "",
            "No closed trades this week.",
            "The bot is monitoring 5 symbols and waiting for EMA crossover signals.",
            f"Expected: ~{expected_weekly:.1f} pips/week based on backtests.",
        ]

    return "\n".join(lines)
