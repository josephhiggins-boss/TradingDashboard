"""Unified view of open positions for demo (paper) and live (MT5)."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from forextrader import broker
from forextrader import mt5_bridge  # snapshots_from_mt5 needs raw MT5 constants
from forextrader.instruments import get_pip_size
from forextrader.strategies import Side

log = logging.getLogger(__name__)

MAGIC = 123456
COMMENT_PREFIX = "ForexTrader"


@dataclass
class PositionView:
    """Normalized open position for the LLM position monitor."""

    ticket: int
    ledger_id: int | None
    symbol: str
    side: str
    volume: float
    entry: float
    sl: float
    tp: float
    strategy: str
    is_demo: bool
    magic: int = MAGIC
    comment: str = ""
    opened_at: str = ""

    def pnl_pips(self, bid: float, ask: float) -> float:
        pip = get_pip_size(self.symbol)
        if self.side == Side.BUY.value:
            return (bid - self.entry) / pip
        return (self.entry - ask) / pip


def _strategy_from_comment(comment: str) -> str:
    if "|" in comment:
        return comment.split("|", 1)[-1].strip() or "unknown"
    m = re.search(r"ForexTrader\|(\S+)", comment)
    return m.group(1) if m else "unknown"


def _is_managed_position(magic: int, comment: str) -> bool:
    if magic == MAGIC:
        return True
    c = (comment or "").strip()
    return c.startswith(COMMENT_PREFIX)


def snapshots_from_paper(paper: Any) -> list[PositionView]:
    """Build views from in-memory demo positions."""
    out: list[PositionView] = []
    for pos in paper.open_positions:
        out.append(
            PositionView(
                ticket=int(pos.id),
                ledger_id=int(pos.id),
                symbol=pos.symbol,
                side=pos.side.value,
                volume=float(pos.lot_size),
                entry=float(pos.entry_price),
                sl=float(pos.sl),
                tp=float(pos.tp),
                strategy=pos.strategy or "unknown",
                is_demo=True,
                magic=MAGIC,
                comment=f"{COMMENT_PREFIX}|{pos.strategy}",
                opened_at=str(pos.opened_at),
            )
        )
    return out


def snapshots_from_mt5() -> list[PositionView]:
    """Build views from MT5 positions (live). Only ForexTrader-managed tickets."""
    mt5 = mt5_bridge._get_mt5()
    raw = mt5_bridge.positions_get()
    out: list[PositionView] = []
    for p in raw:
        magic = int(p.get("magic") or 0)
        comment = str(p.get("comment") or "")
        if not _is_managed_position(magic, comment):
            continue
        typ = int(p.get("type") or 0)
        side = Side.BUY.value if typ == mt5.POSITION_TYPE_BUY else Side.SELL.value
        t_open = p.get("time") or p.get("time_update") or 0
        opened = ""
        if t_open:
            opened = datetime.fromtimestamp(int(t_open), tz=timezone.utc).isoformat()
        out.append(
            PositionView(
                ticket=int(p["ticket"]),
                ledger_id=None,
                symbol=str(p["symbol"]),
                side=side,
                volume=float(p["volume"]),
                entry=float(p["price_open"]),
                sl=float(p["sl"]),
                tp=float(p["tp"]),
                strategy=_strategy_from_comment(comment),
                is_demo=False,
                magic=magic,
                comment=comment,
                opened_at=opened,
            )
        )
    return out


def snapshots_from_binance() -> list[PositionView]:
    """Build views from Binance Futures positions."""
    from forextrader import binance_bridge
    if not binance_bridge.is_connected():
        return []
    raw = binance_bridge.positions_get()
    out: list[PositionView] = []
    for p in raw:
        typ = int(p.get("type") or 0)
        side = Side.BUY.value if typ == 0 else Side.SELL.value
        t_open = p.get("time") or 0
        opened = ""
        if t_open:
            opened = datetime.fromtimestamp(int(t_open), tz=timezone.utc).isoformat()
        comment = str(p.get("comment") or "")
        out.append(
            PositionView(
                ticket=int(p.get("ticket") or 0),
                ledger_id=None,
                symbol=str(p["symbol"]),
                side=side,
                volume=float(p["volume"]),
                entry=float(p["price_open"]),
                sl=float(p.get("sl") or 0),
                tp=float(p.get("tp") or 0),
                strategy=_strategy_from_comment(comment),
                is_demo=False,
                magic=int(p.get("magic") or MAGIC),
                comment=comment,
                opened_at=opened,
            )
        )
    return out


def snapshots_for_runner(demo: bool, paper: Any | None) -> list[PositionView]:
    if demo and paper is not None:
        return snapshots_from_paper(paper)
    # Merge MT5 + Binance live positions
    result = snapshots_from_mt5()
    result.extend(snapshots_from_binance())
    return result


def open_positions_for_dashboard(demo: bool, paper: Any | None) -> list[dict[str, Any]]:
    """Same shape as legacy open_positions.json for the Trading Dashboard."""
    views = snapshots_for_runner(demo, paper)
    out: list[dict[str, Any]] = []
    for v in views:
        tick = broker.get_tick(v.symbol)
        if tick is None:
            continue
        bid, ask = tick["bid"], tick["ask"]
        current = bid if v.side == Side.BUY.value else ask
        pnl_pips = round(v.pnl_pips(bid, ask), 1)
        pip_size = get_pip_size(v.symbol)
        sl_pips = abs(v.entry - v.sl) / pip_size
        tp_pips = abs(v.tp - v.entry) / pip_size
        rr = round(tp_pips / sl_pips, 1) if sl_pips > 0 else 0.0
        pnl_pct = (pnl_pips / sl_pips * 100) if sl_pips > 0 else 0.0
        if v.side == Side.BUY.value:
            denom = v.tp - v.sl
            progress = (
                (current - v.sl) / denom * 100 if denom != 0 else 50.0
            )
        else:
            denom = v.sl - v.tp
            progress = (
                (v.sl - current) / denom * 100 if denom != 0 else 50.0
            )
        out.append({
            "id": v.ticket,
            "symbol": v.symbol,
            "side": v.side,
            "entry": v.entry,
            "current": current,
            "sl": v.sl,
            "tp": v.tp,
            "pnl_pips": pnl_pips,
            "strategy": v.strategy,
            "sl_pips": round(sl_pips, 1),
            "tp_pips": round(tp_pips, 1),
            "rr": rr,
            "pnl_pct": round(pnl_pct, 1),
            "progress": round(max(0, min(100, progress)), 1),
            "opened_at": v.opened_at,
            "ticket": v.ticket,
            "is_live": not v.is_demo,
        })
    return out


def h1_bar_time(symbol: str) -> Any:
    """Latest closed H1 bar open time (index), or None."""
    df = broker.get_rates(symbol, "H1", 3)
    if df is None or df.empty:
        return None
    return df.index[-1]
