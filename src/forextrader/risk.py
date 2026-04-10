"""Position sizing and risk management."""

from __future__ import annotations

import logging
from typing import Any

from forextrader import mt5_bridge
from forextrader.config import Config
from forextrader.instruments import get_pip_size, get_contract_size, is_crypto_symbol, pip_value_per_lot
from forextrader.strategies import Signal

log = logging.getLogger(__name__)

DEMO_STARTING_EQUITY = 100_000.0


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


def calculate_demo_lot_size(
    signal: Signal,
    cfg: Config,
    realized_pnl_pips: float = 0.0,
) -> float:
    """
    Percentage-based position sizing for demo/paper mode.

    Uses a virtual equity that shrinks with realized losses,
    so lot size automatically decreases during drawdowns.
    Works for forex, gold, and indices.
    """
    try:
        pip_sz = get_pip_size(signal.symbol)
        pv_per_lot = pip_value_per_lot(signal.symbol)

        virtual_equity = DEMO_STARTING_EQUITY + (realized_pnl_pips * pv_per_lot * cfg.lot_size)
        virtual_equity = max(virtual_equity, 1000.0)

        risk_amount = virtual_equity * cfg.risk_per_trade

        sl_distance = abs(signal.price - signal.sl)
        if sl_distance <= 0:
            return cfg.lot_size

        sl_pips = sl_distance / pip_sz
        risk_per_pip = sl_pips * pv_per_lot

        lot = risk_amount / risk_per_pip if risk_per_pip > 0 else cfg.lot_size

        lot = max(0.01, min(1.0, lot))
        lot = round(lot / 0.01) * 0.01
        lot = round(lot, 2)

        log.info(
            "Demo risk calc: equity=%.0f risk=%.2f sl=%.1f pips -> lot=%.2f",
            virtual_equity, risk_amount, sl_pips, lot,
        )
        return lot
    except Exception:
        log.warning("Demo risk calc failed, using default lot", exc_info=True)
        return cfg.lot_size


def count_open_crypto_positions(cfg: Config, paper: Any | None) -> int:
    """Count open MT5 or paper positions on crypto symbols (BTC/ETH CFDs)."""
    n = 0
    if cfg.demo and paper is not None:
        for p in paper.open_positions:
            if is_crypto_symbol(p.symbol):
                n += 1
        return n
    for p in mt5_bridge.positions_get():
        if is_crypto_symbol(str(p.get("symbol", ""))):
            n += 1
    return n


def check_max_positions(cfg: Config, max_per_symbol: int = 1) -> dict[str, int]:
    """Return count of open positions per symbol."""
    positions = mt5_bridge.positions_get()
    counts: dict[str, int] = {}
    for p in positions:
        sym = p.get("symbol", "")
        counts[sym] = counts.get(sym, 0) + 1
    return counts
