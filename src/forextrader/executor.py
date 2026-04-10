"""Execute trades on MetaTrader 5."""

from __future__ import annotations

import logging
from typing import Any

from forextrader import mt5_bridge
from forextrader.config import Config
from forextrader.strategies import Side, Signal

log = logging.getLogger(__name__)


class Executor:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg

    def execute(self, signal: Signal) -> dict[str, Any] | None:
        """Place an order for the given signal. Returns MT5 result or None."""
        info = mt5_bridge.symbol_info(signal.symbol)
        if info is None:
            log.error("Cannot get symbol info for %s", signal.symbol)
            return None

        tick = mt5_bridge.get_tick(signal.symbol)
        if tick is None:
            log.error("Cannot get tick for %s", signal.symbol)
            return None

        mt5 = mt5_bridge._get_mt5()
        point = info["point"]
        digits = info["digits"]

        if signal.side == Side.BUY:
            price = tick["ask"]
            order_type = mt5.ORDER_TYPE_BUY
        else:
            price = tick["bid"]
            order_type = mt5.ORDER_TYPE_SELL

        sl = round(signal.sl, digits)
        tp = round(signal.tp, digits)

        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": signal.symbol,
            "volume": self.cfg.lot_size,
            "type": order_type,
            "price": price,
            "sl": sl,
            "tp": tp,
            "deviation": 20,
            "magic": 123456,
            "comment": f"ForexTrader|{signal.strategy}",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }

        log.info(
            "Placing %s %s %.5f lot=%.2f sl=%.5f tp=%.5f (%s)",
            signal.side.value, signal.symbol, price,
            self.cfg.lot_size, sl, tp, signal.reason,
        )

        result = mt5_bridge.order_send(request)
        if result and result.get("retcode") == mt5.TRADE_RETCODE_DONE:
            log.info("Order filled: order=%s deal=%s", result.get("order"), result.get("deal"))
        return result

    def close_position(self, symbol: str, ticket: int, volume: float, side: Side) -> dict[str, Any] | None:
        """Close an existing position."""
        mt5 = mt5_bridge._get_mt5()
        tick = mt5_bridge.get_tick(symbol)
        if tick is None:
            return None

        if side == Side.BUY:
            close_type = mt5.ORDER_TYPE_SELL
            price = tick["bid"]
        else:
            close_type = mt5.ORDER_TYPE_BUY
            price = tick["ask"]

        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": volume,
            "type": close_type,
            "position": ticket,
            "price": price,
            "deviation": 20,
            "magic": 123456,
            "comment": "ForexTrader|close",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }
        return mt5_bridge.order_send(request)

    def modify_sltp(self, symbol: str, ticket: int, sl: float, tp: float) -> dict[str, Any] | None:
        """Update SL/TP on an open position."""
        info = mt5_bridge.symbol_info(symbol)
        if info is None:
            log.error("modify_sltp: no symbol info for %s", symbol)
            return None
        digits = int(info["digits"])
        sl_r = round(sl, digits)
        tp_r = round(tp, digits)
        log.info("Modify SL/TP %s #%d sl=%s tp=%s", symbol, ticket, sl_r, tp_r)
        return mt5_bridge.position_modify_sltp(symbol, ticket, sl_r, tp_r)
