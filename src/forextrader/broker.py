"""Unified broker routing layer — dispatches to mt5_bridge or binance_bridge by symbol.

Every module that previously imported mt5_bridge should import broker instead.
The public API mirrors mt5_bridge exactly so callers need only change the import.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

import pandas as pd

from forextrader import mt5_bridge, binance_bridge

log = logging.getLogger(__name__)

# Symbols routed to Binance Futures (everything else goes to MT5).
# Updated at startup by configure() from Config.binance_symbols.
_BINANCE_SYMBOLS: set[str] = {"SOLUSD"}


def configure(binance_symbols: list[str]) -> None:
    """Set which symbols route to Binance. Called once from runner.py."""
    global _BINANCE_SYMBOLS
    _BINANCE_SYMBOLS = {s.upper() for s in binance_symbols}
    log.info("Broker routing Binance symbols: %s", _BINANCE_SYMBOLS)


def is_binance_symbol(symbol: str) -> bool:
    """True if this symbol should be routed through Binance."""
    return symbol.upper() in _BINANCE_SYMBOLS


def _bridge(symbol: str) -> Any:
    """Return the correct bridge module for a symbol."""
    if is_binance_symbol(symbol):
        return binance_bridge
    return mt5_bridge


# ── Connection (call both in runner.py) ──────────────────────────────
# connect/disconnect are NOT routed — call mt5_bridge.connect() and
# binance_bridge.connect() explicitly in runner.py startup.


# ── Market data ──────────────────────────────────────────────────────

def get_rates(symbol: str, timeframe: str = "M15", count: int = 500) -> pd.DataFrame:
    return _bridge(symbol).get_rates(symbol, timeframe, count)


def get_rates_range(
    symbol: str, timeframe: str, date_from: datetime, date_to: datetime,
) -> pd.DataFrame:
    return _bridge(symbol).get_rates_range(symbol, timeframe, date_from, date_to)


def symbol_select(symbol: str) -> bool:
    return _bridge(symbol).symbol_select(symbol)


def symbol_info(symbol: str) -> dict[str, Any] | None:
    return _bridge(symbol).symbol_info(symbol)


def get_tick(symbol: str) -> dict[str, float] | None:
    return _bridge(symbol).get_tick(symbol)


# ── Account (always use MT5 for forex account, Binance for Binance) ─

def account_info(symbol: str | None = None) -> dict[str, Any]:
    """Account info. If symbol given, routes to correct broker; otherwise MT5."""
    if symbol and is_binance_symbol(symbol):
        return binance_bridge.account_info()
    return mt5_bridge.account_info()


# ── Positions ────────────────────────────────────────────────────────

def positions_get(symbol: str | None = None) -> list[dict[str, Any]]:
    """Get open positions from the appropriate broker(s).

    If symbol is given, queries only the relevant broker.
    If symbol is None, merges positions from both brokers.
    """
    if symbol:
        return _bridge(symbol).positions_get(symbol=symbol)

    # Merge from both
    result = mt5_bridge.positions_get()
    if binance_bridge.is_connected():
        result.extend(binance_bridge.positions_get())
    return result


# ── Order execution ──────────────────────────────────────────────────

def order_send(request: dict[str, Any]) -> dict[str, Any] | None:
    symbol = request.get("symbol", "")
    return _bridge(symbol).order_send(request)


def position_modify_sltp(
    symbol: str, ticket: int, sl: float, tp: float,
) -> dict[str, Any] | None:
    return _bridge(symbol).position_modify_sltp(symbol, ticket, sl, tp)


# ── MT5-specific helpers (for executor.py which needs mt5 constants) ─

def _get_mt5() -> Any:
    """Access raw MT5 module — only use for order type constants etc."""
    return mt5_bridge._get_mt5()
