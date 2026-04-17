"""Thin wrapper around MetaTrader5 Python package."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

import pandas as pd

log = logging.getLogger(__name__)

_mt5: Any = None


def _get_mt5() -> Any:
    global _mt5
    if _mt5 is None:
        import MetaTrader5 as mt5
        _mt5 = mt5
    return _mt5


def connect(login: int, password: str, server: str, path: str | None = None) -> bool:
    """Initialize and login to MetaTrader 5."""
    mt5 = _get_mt5()

    kwargs: dict[str, Any] = {}
    if path:
        kwargs["path"] = path

    if not mt5.initialize(**kwargs):
        log.error("MT5 initialize() failed: %s", mt5.last_error())
        return False

    if not mt5.login(login, password=password, server=server):
        log.error("MT5 login() failed: %s", mt5.last_error())
        mt5.shutdown()
        return False

    info = mt5.account_info()
    log.info(
        "Connected to %s | Account: %d | Balance: %.2f %s | Leverage: 1:%d",
        info.server, info.login, info.balance, info.currency, info.leverage,
    )
    return True


def disconnect() -> None:
    mt5 = _get_mt5()
    mt5.shutdown()
    log.info("MT5 disconnected")


def get_rates(
    symbol: str,
    timeframe: str = "M15",
    count: int = 500,
) -> pd.DataFrame:
    """Fetch OHLCV candles as a DataFrame."""
    mt5 = _get_mt5()

    tf_map = {
        "M1": mt5.TIMEFRAME_M1, "M5": mt5.TIMEFRAME_M5,
        "M15": mt5.TIMEFRAME_M15, "M30": mt5.TIMEFRAME_M30,
        "H1": mt5.TIMEFRAME_H1, "H4": mt5.TIMEFRAME_H4,
        "D1": mt5.TIMEFRAME_D1, "W1": mt5.TIMEFRAME_W1,
    }
    tf = tf_map.get(timeframe.upper(), mt5.TIMEFRAME_M15)

    rates = mt5.copy_rates_from_pos(symbol, tf, 0, count)
    if rates is None or len(rates) == 0:
        log.warning("No rates returned for %s %s", symbol, timeframe)
        return pd.DataFrame()

    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df["time"], unit="s")
    df.set_index("time", inplace=True)
    return df


def get_rates_range(
    symbol: str,
    timeframe: str,
    date_from: datetime,
    date_to: datetime,
) -> pd.DataFrame:
    """Fetch OHLCV candles for a date range (for backtesting)."""
    mt5 = _get_mt5()

    tf_map = {
        "M1": mt5.TIMEFRAME_M1, "M5": mt5.TIMEFRAME_M5,
        "M15": mt5.TIMEFRAME_M15, "M30": mt5.TIMEFRAME_M30,
        "H1": mt5.TIMEFRAME_H1, "H4": mt5.TIMEFRAME_H4,
        "D1": mt5.TIMEFRAME_D1, "W1": mt5.TIMEFRAME_W1,
    }
    tf = tf_map.get(timeframe.upper(), mt5.TIMEFRAME_M15)

    rates = mt5.copy_rates_range(symbol, tf, date_from, date_to)
    if rates is None or len(rates) == 0:
        return pd.DataFrame()

    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df["time"], unit="s")
    df.set_index("time", inplace=True)
    return df


def symbol_select(symbol: str) -> bool:
    """Enable a symbol in Market Watch so data can be fetched."""
    mt5 = _get_mt5()
    ok = mt5.symbol_select(symbol, True)
    if ok:
        log.debug("Symbol %s enabled in Market Watch", symbol)
    else:
        log.warning("Failed to select symbol %s: %s", symbol, mt5.last_error())
    return bool(ok)


def symbol_info(symbol: str) -> dict[str, Any] | None:
    """Get symbol info (point, digits, trade contract size, etc.)."""
    mt5 = _get_mt5()
    info = mt5.symbol_info(symbol)
    if info is None:
        return None
    return info._asdict()


def symbols_get(group: str | None = None) -> list[dict[str, Any]]:
    """List every broker-side symbol (Market Watch). Used for symbol discovery.

    `group` accepts an MT5 pattern (e.g. `"*USD*"`). None returns all symbols.
    """
    mt5 = _get_mt5()
    syms = mt5.symbols_get(group) if group else mt5.symbols_get()
    return [s._asdict() for s in syms] if syms else []


def terminal_info() -> dict[str, Any]:
    """Terminal metadata (connected, company, name, path, ...)."""
    mt5 = _get_mt5()
    info = mt5.terminal_info()
    return info._asdict() if info else {}


def get_tick(symbol: str) -> dict[str, float] | None:
    """Get the latest bid/ask for a symbol."""
    mt5 = _get_mt5()
    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        return None
    return {"bid": tick.bid, "ask": tick.ask, "time": tick.time}


def account_info() -> dict[str, Any]:
    mt5 = _get_mt5()
    info = mt5.account_info()
    return info._asdict() if info else {}


def positions_get(symbol: str | None = None) -> list[dict[str, Any]]:
    mt5 = _get_mt5()
    if symbol:
        pos = mt5.positions_get(symbol=symbol)
    else:
        pos = mt5.positions_get()
    return [p._asdict() for p in pos] if pos else []


def order_send(request: dict[str, Any]) -> dict[str, Any] | None:
    """Send a trade order to MT5. Returns result dict or None on failure."""
    mt5 = _get_mt5()
    result = mt5.order_send(request)
    if result is None:
        log.error("order_send returned None: %s", mt5.last_error())
        return None
    res = result._asdict()
    if res.get("retcode") != mt5.TRADE_RETCODE_DONE:
        log.error("Order failed: retcode=%s comment=%s", res.get("retcode"), res.get("comment"))
    return res


def position_modify_sltp(symbol: str, ticket: int, sl: float, tp: float) -> dict[str, Any] | None:
    """Modify stop loss and take profit on an open position (TRADE_ACTION_SLTP)."""
    mt5 = _get_mt5()
    request = {
        "action": mt5.TRADE_ACTION_SLTP,
        "symbol": symbol,
        "position": ticket,
        "sl": sl,
        "tp": tp,
    }
    return order_send(request)
