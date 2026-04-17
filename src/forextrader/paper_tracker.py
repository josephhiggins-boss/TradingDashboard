"""Paper trading engine -- tracks demo positions and checks SL/TP each tick."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from forextrader import broker
from forextrader.instruments import get_pip_size, pip_value_per_lot
from forextrader.ledger import Ledger
from forextrader.strategies import Side, Signal

log = logging.getLogger(__name__)


@dataclass
class PaperPosition:
    id: int
    symbol: str
    side: Side
    entry_price: float
    sl: float
    tp: float
    lot_size: float
    strategy: str
    opened_at: str
    reason: str
    atr: float = 0.0
    trailing: bool = False
    trail_activation_atr: float = 1.0
    trail_distance_atr: float = 1.0
    _extreme: float = 0.0

    @property
    def is_buy(self) -> bool:
        return self.side == Side.BUY

    def update_trailing(self, bid: float, ask: float) -> None:
        """Move the stop loss if trailing is enabled and activation met."""
        if not self.trailing or self.atr <= 0:
            return

        if self.is_buy:
            self._extreme = max(self._extreme, bid)
            if self._extreme - self.entry_price >= self.trail_activation_atr * self.atr:
                new_sl = max(self.entry_price, self._extreme - self.trail_distance_atr * self.atr)
                if new_sl > self.sl:
                    self.sl = new_sl
        else:
            self._extreme = min(self._extreme, ask) if self._extreme > 0 else ask
            if self.entry_price - self._extreme >= self.trail_activation_atr * self.atr:
                new_sl = min(self.entry_price, self._extreme + self.trail_distance_atr * self.atr)
                if new_sl < self.sl:
                    self.sl = new_sl

    def check(self, bid: float, ask: float) -> str | None:
        """Update trailing stop, then check TP/SL. Returns 'tp', 'sl', or None."""
        self.update_trailing(bid, ask)
        if self.is_buy:
            if bid >= self.tp:
                return "tp"
            if bid <= self.sl:
                return "sl"
        else:
            if ask <= self.tp:
                return "tp"
            if ask >= self.sl:
                return "sl"
        return None

    def pnl_at(self, bid: float, ask: float) -> float:
        """Calculate P&L in price points."""
        if self.is_buy:
            return bid - self.entry_price
        else:
            return self.entry_price - ask

    def pnl_pips(self, bid: float, ask: float) -> float:
        """P&L in pips -- works for forex, gold, and indices."""
        raw = self.pnl_at(bid, ask)
        return raw / get_pip_size(self.symbol)


class PaperTracker:
    """Manages simulated positions for demo mode."""

    def __init__(self, ledger: Ledger) -> None:
        self._ledger = ledger
        self._positions: dict[int, PaperPosition] = {}
        self._next_id = 1
        self._total_realized_pnl = 0.0
        self._wins = 0
        self._losses = 0
        self._restore_from_db()

    def _restore_from_db(self) -> None:
        """Reload any positions that were open when the bot last stopped."""
        rows = self._ledger.open_positions()
        for row in rows:
            try:
                pos = PaperPosition(
                    id=row["id"],
                    symbol=row["symbol"],
                    side=Side(row["side"]),
                    entry_price=row["price"],
                    sl=row["sl"],
                    tp=row["tp"],
                    lot_size=row["lot_size"],
                    strategy=row["strategy"],
                    opened_at=row["ts"],
                    reason=row["reason"],
                )
                self._positions[pos.id] = pos
                self._next_id = max(self._next_id, pos.id + 1)
            except Exception:
                log.warning("Skipping corrupt DB position id=%s", row.get("id"), exc_info=True)
        if rows:
            log.info("Restored %d open positions from DB", len(self._positions))

    def open(self, sig: Signal, lot_size: float, db_id: int | None = None) -> PaperPosition:
        pid = db_id if db_id is not None else self._next_id
        pos = PaperPosition(
            id=pid,
            symbol=sig.symbol,
            side=sig.side,
            entry_price=sig.price,
            sl=sig.sl,
            tp=sig.tp,
            lot_size=lot_size,
            strategy=sig.strategy,
            opened_at=datetime.now(timezone.utc).isoformat(),
            reason=sig.reason,
            atr=sig.atr,
            trailing=sig.trailing,
            trail_activation_atr=sig.trail_activation_atr,
            trail_distance_atr=sig.trail_distance_atr,
            _extreme=sig.price,
        )
        self._positions[pos.id] = pos
        if db_id is None:
            self._next_id = max(self._next_id + 1, pos.id + 1)
        log.info("Paper OPEN #%d: %s %s @ %.5f", pos.id, pos.side.value, pos.symbol, pos.entry_price)
        return pos

    def check_all(self) -> list[tuple[PaperPosition, str, float]]:
        """Check all open positions against current prices.
        Returns list of (position, outcome, pnl_pips) for closed positions."""
        closed: list[tuple[PaperPosition, str, float]] = []

        for pos in list(self._positions.values()):
            tick = broker.get_tick(pos.symbol)
            if tick is None:
                continue

            bid, ask = tick["bid"], tick["ask"]
            outcome = pos.check(bid, ask)
            if outcome is None:
                continue

            pnl = pos.pnl_pips(bid, ask)
            exit_price = bid if pos.is_buy else ask

            if outcome == "tp":
                self._wins += 1
            else:
                self._losses += 1
            self._total_realized_pnl += pnl

            self._ledger.update_status(pos.id, "closed", pnl=round(pnl, 1))

            log.info(
                "Paper CLOSE #%d: %s %s @ %.5f -> %.5f  %s  P&L=%.1f pips",
                pos.id, pos.side.value, pos.symbol, pos.entry_price,
                exit_price, outcome.upper(), pnl,
            )

            del self._positions[pos.id]
            closed.append((pos, outcome, pnl))

        return closed

    def apply_sltp(self, pos_id: int, sl: float, tp: float) -> bool:
        """Set SL/TP from position manager (LLM). Disables auto-trailing to avoid fighting."""
        pos = self._positions.get(pos_id)
        if pos is None:
            return False
        pos.sl = sl
        pos.tp = tp
        pos.trailing = False
        self._ledger.update_open_levels(pos_id, sl, tp)
        log.info("Paper SL/TP update #%d: sl=%.5f tp=%.5f", pos_id, sl, tp)
        return True

    def close_partial(self, pos_id: int, fraction: float) -> tuple[float, float] | None:
        """Close a fraction (0-1) of the position at current price. Returns (pnl_pips_slice, closed_volume) or None."""
        pos = self._positions.get(pos_id)
        if pos is None or fraction <= 0 or fraction >= 1:
            return None

        tick = broker.get_tick(pos.symbol)
        if tick is None:
            return None
        bid, ask = tick["bid"], tick["ask"]

        step = 0.01
        raw_close = pos.lot_size * fraction
        closed_vol = round(raw_close / step) * step
        closed_vol = min(closed_vol, pos.lot_size - step)
        if closed_vol < step:
            return None

        pnl_full = pos.pnl_pips(bid, ask)
        slice_pnl = pnl_full * (closed_vol / pos.lot_size)

        new_lot = round(pos.lot_size - closed_vol, 2)
        if new_lot < step - 1e-9:
            return None

        self._ledger.add_partial_realization(pos_id, new_lot, slice_pnl)
        pos.lot_size = new_lot
        log.info(
            "Paper PARTIAL #%d: closed %.2f lot, slice_pnl=%.1f pips, remaining=%.2f",
            pos_id, closed_vol, slice_pnl, new_lot,
        )
        return (slice_pnl, closed_vol)

    def close_market(self, pos_id: int) -> float | None:
        """Close entire position at current bid/ask. Returns realized pnl in pips or None."""
        pos = self._positions.get(pos_id)
        if pos is None:
            return None
        tick = broker.get_tick(pos.symbol)
        if tick is None:
            return None
        bid, ask = tick["bid"], tick["ask"]
        pnl = pos.pnl_pips(bid, ask)
        exit_price = bid if pos.is_buy else ask
        if pnl > 0:
            self._wins += 1
        else:
            self._losses += 1
        self._total_realized_pnl += pnl
        self._ledger.update_status(pos_id, "closed", pnl=round(pnl, 1))
        del self._positions[pos_id]
        log.info(
            "Paper MARKET CLOSE #%d: %s %s entry=%.5f exit=%.5f P&L=%.1f pips",
            pos_id, pos.side.value, pos.symbol, pos.entry_price, exit_price, pnl,
        )
        return pnl

    @property
    def open_positions(self) -> list[PaperPosition]:
        return list(self._positions.values())

    @property
    def stats(self) -> dict[str, Any]:
        return {
            "open_count": len(self._positions),
            "wins": self._wins,
            "losses": self._losses,
            "total_trades": self._wins + self._losses,
            "win_rate": (self._wins / max(self._wins + self._losses, 1)) * 100,
            "realized_pnl_pips": round(self._total_realized_pnl, 1),
        }

    def mark_to_market_usd(self, starting_equity: float) -> float:
        """Current book equity in USD: starting + realized + unrealized.

        Realized USD is reconstructed from the ledger's closed trades using
        each trade's stored lot_size and pnl-in-pips, then converted via
        pip_value_per_lot(symbol). Unrealized USD is computed from the
        tracker's open positions marked to the current bid/ask.
        """
        equity = float(starting_equity)

        for row in self._ledger.closed_trades_for_equity():
            sym = str(row["symbol"])
            lot = float(row["lot_size"] or 0.0)
            pnl_pips = float(row["pnl"] or 0.0)
            partial_pips = float(row["realized_partial_pnl"] or 0.0)
            pv = pip_value_per_lot(sym)
            equity += pnl_pips * pv * lot
            equity += partial_pips * pv  # partial_pips already lot-weighted at close-time

        for pos in self._positions.values():
            tick = broker.get_tick(pos.symbol)
            if tick is None:
                continue
            bid, ask = tick["bid"], tick["ask"]
            pnl_pips = pos.pnl_pips(bid, ask)
            equity += pnl_pips * pip_value_per_lot(pos.symbol) * pos.lot_size

        return equity

    @property
    def realized_pnl_pips(self) -> float:
        return self._total_realized_pnl

    def unrealized_pnl(self) -> list[dict[str, Any]]:
        """Get unrealized P&L for all open positions."""
        result = []
        for pos in self._positions.values():
            tick = broker.get_tick(pos.symbol)
            if tick is None:
                continue
            bid, ask = tick["bid"], tick["ask"]
            pnl = pos.pnl_pips(bid, ask)
            current = bid if pos.is_buy else ask
            result.append({
                "id": pos.id,
                "symbol": pos.symbol,
                "side": pos.side.value,
                "entry": pos.entry_price,
                "current": current,
                "sl": pos.sl,
                "tp": pos.tp,
                "pnl_pips": round(pnl, 1),
                "strategy": pos.strategy,
            })
        return result
