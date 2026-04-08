"""Position sizing and risk management."""

from __future__ import annotations

import logging

from forextrader import mt5_bridge
from forextrader.config import Config
from forextrader.strategies import Signal

log = logging.getLogger(__name__)


def calculate_lot_size(signal: Signal, cfg: Config) -> float:
    """
    Calculate lot size based on risk per trade.

    Risk amount = account_balance * risk_per_trade
    Lot size = risk_amount / (SL distance in points * point value)

    Falls back to cfg.lot_size if calculation fails.
    """
    try:
        account = mt5_bridge.account_info()
        balance = account.get("balance", 0)
        if balance <= 0:
            return cfg.lot_size

        risk_amount = balance * cfg.risk_per_trade

        sl_distance = abs(signal.price - signal.sl)
        if sl_distance <= 0:
            return cfg.lot_size

        info = mt5_bridge.symbol_info(signal.symbol)
        if info is None:
            return cfg.lot_size

        point = info.get("point", 0.00001)
        trade_contract_size = info.get("trade_contract_size", 100000)

        sl_points = sl_distance / point
        point_value = trade_contract_size * point

        lot = risk_amount / (sl_points * point_value)

        lot_min = info.get("volume_min", 0.01)
        lot_max = info.get("volume_max", 100.0)
        lot_step = info.get("volume_step", 0.01)

        lot = max(lot_min, min(lot_max, lot))
        lot = round(lot / lot_step) * lot_step
        lot = round(lot, 2)

        log.info(
            "Risk calc: balance=%.2f risk=%.2f sl_dist=%.5f -> lot=%.2f",
            balance, risk_amount, sl_distance, lot,
        )
        return lot
    except Exception:
        log.warning("Risk calculation failed, using default lot size", exc_info=True)
        return cfg.lot_size


def check_max_positions(cfg: Config, max_per_symbol: int = 1) -> dict[str, int]:
    """Return count of open positions per symbol."""
    positions = mt5_bridge.positions_get()
    counts: dict[str, int] = {}
    for p in positions:
        sym = p.get("symbol", "")
        counts[sym] = counts.get(sym, 0) + 1
    return counts
