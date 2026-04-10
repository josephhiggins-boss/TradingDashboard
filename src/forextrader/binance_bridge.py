"""Thin wrapper around ccxt for Binance Futures (USDT-margined perpetuals)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import pandas as pd

log = logging.getLogger(__name__)

_exchange: Any = None


def _get_exchange() -> Any:
    if _exchange is None:
        raise RuntimeError("Binance bridge not connected — call connect() first")
    return _exchange


# ── Timeframe mapping ────────────────────────────────────────────────
_TF_MAP = {
    "M1": "1m", "M5": "5m", "M15": "15m", "M30": "30m",
    "H1": "1h", "H4": "4h", "D1": "1d", "W1": "1w",
}


def _ccxt_tf(timeframe: str) -> str:
    return _TF_MAP.get(timeframe.upper(), "15m")


# ── Symbol mapping ───────────────────────────────────────────────────
# Maps internal names (SOLUSD) → ccxt unified symbol for Binance Futures
_SYMBOL_MAP: dict[str, str] = {
    "SOLUSD": "SOL/USDT:USDT",
    "BTCUSD": "BTC/USDT:USDT",
    "ETHUSD": "ETH/USDT:USDT",
}
_REVERSE_MAP: dict[str, str] = {v: k for k, v in _SYMBOL_MAP.items()}


def to_ccxt_symbol(symbol: str) -> str:
    """Convert internal symbol name to ccxt unified symbol."""
    return _SYMBOL_MAP.get(symbol.upper(), symbol)


def from_ccxt_symbol(ccxt_sym: str) -> str:
    """Convert ccxt unified symbol back to internal name."""
    return _REVERSE_MAP.get(ccxt_sym, ccxt_sym)


# ── Connection ───────────────────────────────────────────────────────

def connect(api_key: str, secret: str, testnet: bool = True) -> bool:
    """Initialize ccxt Binance Futures exchange."""
    global _exchange
    try:
        import ccxt
        _exchange = ccxt.binanceusdm({
            "apiKey": api_key,
            "secret": secret,
            "enableRateLimit": True,
            "options": {
                "defaultType": "future",
                "adjustForTimeDifference": True,
            },
        })
        if testnet:
            _exchange.set_sandbox_mode(True)
            log.info("Binance Futures TESTNET mode enabled")

        _exchange.load_markets()
        balance = _exchange.fetch_balance()
        usdt = balance.get("USDT", {})
        log.info(
            "Connected to Binance Futures | Balance: %.2f USDT (free: %.2f)",
            usdt.get("total", 0), usdt.get("free", 0),
        )
        return True
    except Exception:
        log.error("Binance Futures connect failed", exc_info=True)
        _exchange = None
        return False


def disconnect() -> None:
    global _exchange
    _exchange = None
    log.info("Binance bridge disconnected")


def is_connected() -> bool:
    return _exchange is not None


# ── Market data ──────────────────────────────────────────────────────

def get_rates(
    symbol: str,
    timeframe: str = "M15",
    count: int = 500,
) -> pd.DataFrame:
    """Fetch OHLCV candles as a DataFrame (same shape as mt5_bridge)."""
    ex = _get_exchange()
    ccxt_sym = to_ccxt_symbol(symbol)
    tf = _ccxt_tf(timeframe)

    try:
        ohlcv = ex.fetch_ohlcv(ccxt_sym, tf, limit=count)
    except Exception:
        log.warning("No rates returned for %s %s", symbol, timeframe, exc_info=True)
        return pd.DataFrame()

    if not ohlcv:
        return pd.DataFrame()

    df = pd.DataFrame(ohlcv, columns=["time", "open", "high", "low", "close", "tick_volume"])
    df["time"] = pd.to_datetime(df["time"], unit="ms")
    df.set_index("time", inplace=True)
    # Add spread/real_volume columns to match MT5 shape (zeros — not available)
    df["spread"] = 0
    df["real_volume"] = 0
    return df


def get_rates_range(
    symbol: str,
    timeframe: str,
    date_from: datetime,
    date_to: datetime,
) -> pd.DataFrame:
    """Fetch OHLCV candles for a date range."""
    ex = _get_exchange()
    ccxt_sym = to_ccxt_symbol(symbol)
    tf = _ccxt_tf(timeframe)
    since_ms = int(date_from.timestamp() * 1000)
    end_ms = int(date_to.timestamp() * 1000)

    all_ohlcv: list = []
    cursor = since_ms
    while cursor < end_ms:
        try:
            batch = ex.fetch_ohlcv(ccxt_sym, tf, since=cursor, limit=1000)
        except Exception:
            log.warning("get_rates_range failed at cursor=%d", cursor, exc_info=True)
            break
        if not batch:
            break
        all_ohlcv.extend(batch)
        last_ts = batch[-1][0]
        if last_ts >= end_ms:
            break
        cursor = last_ts + 1

    if not all_ohlcv:
        return pd.DataFrame()

    df = pd.DataFrame(all_ohlcv, columns=["time", "open", "high", "low", "close", "tick_volume"])
    df["time"] = pd.to_datetime(df["time"], unit="ms")
    df.set_index("time", inplace=True)
    df = df[df.index <= pd.Timestamp(date_to, tz=None)]
    df["spread"] = 0
    df["real_volume"] = 0
    return df


def symbol_select(symbol: str) -> bool:
    """No-op for Binance (all listed symbols are available)."""
    return True


def symbol_info(symbol: str) -> dict[str, Any] | None:
    """Get symbol info matching MT5 shape (point, digits, volume constraints)."""
    ex = _get_exchange()
    ccxt_sym = to_ccxt_symbol(symbol)
    try:
        market = ex.market(ccxt_sym)
    except Exception:
        log.warning("symbol_info failed for %s", symbol, exc_info=True)
        return None

    precision = market.get("precision", {})
    limits = market.get("limits", {})
    amount_limits = limits.get("amount", {})

    # Derive MT5-compatible fields
    price_precision = precision.get("price", 2)
    digits = int(price_precision) if isinstance(price_precision, (int, float)) else 2
    point = 10 ** -digits

    return {
        "point": point,
        "digits": digits,
        "trade_contract_size": 1.0,  # perpetual futures: 1 contract = 1 unit
        "volume_min": float(amount_limits.get("min", 0.001)),
        "volume_max": float(amount_limits.get("max", 1000.0)),
        "volume_step": float(precision.get("amount", 0.001)),
    }


def get_tick(symbol: str) -> dict[str, float] | None:
    """Get latest bid/ask for a symbol."""
    ex = _get_exchange()
    ccxt_sym = to_ccxt_symbol(symbol)
    try:
        ticker = ex.fetch_ticker(ccxt_sym)
        return {
            "bid": float(ticker.get("bid") or ticker["last"]),
            "ask": float(ticker.get("ask") or ticker["last"]),
            "time": int(ticker.get("timestamp", 0) / 1000),
        }
    except Exception:
        log.warning("get_tick failed for %s", symbol, exc_info=True)
        return None


def account_info() -> dict[str, Any]:
    """Return account info matching MT5 shape."""
    ex = _get_exchange()
    try:
        balance = ex.fetch_balance()
        usdt = balance.get("USDT", {})
        total = usdt.get("total", 0)
        free = usdt.get("free", 0)
        return {
            "balance": float(total),
            "equity": float(total),
            "margin_free": float(free),
            "currency": "USDT",
            "server": "Binance Futures",
            "login": 0,
            "leverage": 1,
        }
    except Exception:
        log.warning("account_info failed", exc_info=True)
        return {}


def positions_get(symbol: str | None = None) -> list[dict[str, Any]]:
    """Get open positions (matching MT5 result shape)."""
    ex = _get_exchange()
    try:
        positions = ex.fetch_positions()
    except Exception:
        log.warning("positions_get failed", exc_info=True)
        return []

    out: list[dict[str, Any]] = []
    for pos in positions:
        amt = float(pos.get("contracts") or 0)
        if amt == 0:
            continue
        ccxt_sym = pos.get("symbol", "")
        internal_sym = from_ccxt_symbol(ccxt_sym)

        if symbol and internal_sym.upper() != symbol.upper():
            continue

        side_str = pos.get("side", "long")
        # Map to MT5-style type: 0=BUY, 1=SELL
        pos_type = 0 if side_str == "long" else 1

        entry = float(pos.get("entryPrice") or 0)
        sl = float(pos.get("stopLoss") or 0) if pos.get("stopLoss") else 0.0
        tp = float(pos.get("takeProfit") or 0) if pos.get("takeProfit") else 0.0
        ts = pos.get("timestamp") or 0

        out.append({
            "ticket": int(pos.get("id", 0) or hash(ccxt_sym) & 0x7FFFFFFF),
            "symbol": internal_sym,
            "type": pos_type,
            "volume": amt,
            "price_open": entry,
            "sl": sl,
            "tp": tp,
            "magic": 123456,
            "comment": f"ForexTrader|binance",
            "time": int(ts / 1000) if ts else 0,
        })
    return out


def order_send(request: dict[str, Any]) -> dict[str, Any] | None:
    """Send a trade order to Binance Futures. Accepts MT5-style request dict."""
    ex = _get_exchange()

    symbol = request.get("symbol", "")
    ccxt_sym = to_ccxt_symbol(symbol)
    volume = request.get("volume", 0)
    order_type_val = request.get("type", 0)

    # MT5 convention: 0=BUY, 1=SELL
    side = "buy" if order_type_val == 0 else "sell"

    # Check if this is a close (position ticket provided)
    is_close = "position" in request

    try:
        # Market order
        order = ex.create_order(
            symbol=ccxt_sym,
            type="market",
            side=side,
            amount=volume,
            params={"reduceOnly": is_close},
        )

        order_id = order.get("id", "")
        filled = float(order.get("filled") or volume)
        avg_price = float(order.get("average") or order.get("price") or 0)

        # Set SL/TP via separate stop orders if provided
        sl = request.get("sl", 0)
        tp = request.get("tp", 0)
        if sl and not is_close:
            _set_stop_loss(ccxt_sym, side, volume, sl)
        if tp and not is_close:
            _set_take_profit(ccxt_sym, side, volume, tp)

        log.info(
            "Binance order filled: id=%s side=%s amount=%.4f avg_price=%.2f",
            order_id, side, filled, avg_price,
        )

        return {
            "retcode": 10009,  # MT5 TRADE_RETCODE_DONE equivalent
            "order": order_id,
            "deal": order_id,
            "volume": filled,
            "price": avg_price,
            "comment": "Binance Futures",
        }
    except Exception:
        log.error("Binance order_send failed", exc_info=True)
        return None


def _set_stop_loss(ccxt_sym: str, entry_side: str, amount: float, price: float) -> None:
    """Place a stop-market order as SL."""
    ex = _get_exchange()
    sl_side = "sell" if entry_side == "buy" else "buy"
    try:
        ex.create_order(
            symbol=ccxt_sym,
            type="stop_market",
            side=sl_side,
            amount=amount,
            params={
                "stopPrice": price,
                "reduceOnly": True,
                "closePosition": False,
            },
        )
    except Exception:
        log.warning("Failed to set SL at %.2f for %s", price, ccxt_sym, exc_info=True)


def _set_take_profit(ccxt_sym: str, entry_side: str, amount: float, price: float) -> None:
    """Place a take-profit-market order as TP."""
    ex = _get_exchange()
    tp_side = "sell" if entry_side == "buy" else "buy"
    try:
        ex.create_order(
            symbol=ccxt_sym,
            type="take_profit_market",
            side=tp_side,
            amount=amount,
            params={
                "stopPrice": price,
                "reduceOnly": True,
                "closePosition": False,
            },
        )
    except Exception:
        log.warning("Failed to set TP at %.2f for %s", price, ccxt_sym, exc_info=True)


def position_modify_sltp(symbol: str, ticket: int, sl: float, tp: float) -> dict[str, Any] | None:
    """Cancel existing SL/TP orders and replace them."""
    ex = _get_exchange()
    ccxt_sym = to_ccxt_symbol(symbol)

    try:
        # Cancel all open stop orders for this symbol
        open_orders = ex.fetch_open_orders(ccxt_sym)
        for o in open_orders:
            otype = (o.get("type") or "").lower()
            if "stop" in otype or "take_profit" in otype:
                ex.cancel_order(o["id"], ccxt_sym)

        # Determine position side from current position
        positions = ex.fetch_positions([ccxt_sym])
        entry_side = "buy"
        amount = 0.0
        for pos in positions:
            amt = float(pos.get("contracts") or 0)
            if amt > 0:
                entry_side = pos.get("side", "long")
                entry_side = "buy" if entry_side == "long" else "sell"
                amount = amt
                break

        if amount <= 0:
            log.warning("No open position to modify SL/TP for %s", symbol)
            return None

        if sl:
            _set_stop_loss(ccxt_sym, entry_side, amount, sl)
        if tp:
            _set_take_profit(ccxt_sym, entry_side, amount, tp)

        return {"retcode": 10009, "comment": "SL/TP modified"}
    except Exception:
        log.error("position_modify_sltp failed for %s", symbol, exc_info=True)
        return None
