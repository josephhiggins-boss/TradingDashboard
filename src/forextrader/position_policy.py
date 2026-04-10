"""Validate LLM position-management suggestions against broker rules."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from forextrader import mt5_bridge
from forextrader.strategies import Side

log = logging.getLogger(__name__)


@dataclass
class ValidatedAction:
    action: str  # hold | close_full | close_partial | set_levels
    close_fraction: float
    sl: float | None
    tp: float | None
    reason: str


def clamp_price(symbol: str, price: float) -> float:
    info = mt5_bridge.symbol_info(symbol)
    if not info:
        return round(price, 5)
    d = int(info["digits"])
    return round(price, d)


def _stops_distance(symbol: str) -> float:
    info = mt5_bridge.symbol_info(symbol)
    if not info:
        return 0.0
    pt = float(info["point"])
    lvl = int(info.get("trade_stops_level") or 0)
    return lvl * pt


def validate_sl_tp(
    symbol: str,
    side: str,
    bid: float,
    ask: float,
    sl: float | None,
    tp: float | None,
    *,
    allow_widen_sl: bool = False,
    original_sl: float = 0.0,
) -> tuple[float | None, float | None, str]:
    """Return (sl, tp) or reject. Broker min distance + optional no-widen-SL."""
    if sl is None and tp is None:
        return None, None, ""

    info = mt5_bridge.symbol_info(symbol)
    if not info:
        return sl, tp, ""

    dist = _stops_distance(symbol)
    digits = int(info["digits"])

    new_sl = sl
    new_tp = tp

    if side == Side.BUY.value:
        if new_sl is not None:
            new_sl = round(new_sl, digits)
            # SL must be below bid by at least broker min distance
            if new_sl > bid - dist:
                log.warning("Policy: BUY SL too close to bid (need <= bid - dist)")
                return None, None, "SL too close to market"
            if not allow_widen_sl and original_sl > 0 and new_sl < original_sl:
                log.warning("Policy: BUY SL widen blocked (%.5f -> %.5f)", original_sl, new_sl)
                return None, None, "widening SL not allowed"
        if new_tp is not None:
            new_tp = round(new_tp, digits)
            if new_tp < bid + dist:
                log.warning("Policy: BUY TP too close to bid")
                return None, None, "TP too close to market"
    else:
        if new_sl is not None:
            new_sl = round(new_sl, digits)
            if new_sl < ask + dist:
                return None, None, "SL too close to market"
            if not allow_widen_sl and original_sl > 0 and new_sl > original_sl:
                return None, None, "widening SL not allowed"
        if new_tp is not None:
            new_tp = round(new_tp, digits)
            if new_tp > ask - dist:
                return None, None, "TP too close to market"

    return new_sl, new_tp, ""


def validate_advice(
    raw: dict[str, Any],
    *,
    symbol: str,
    side: str,
    bid: float,
    ask: float,
    current_sl: float,
    current_tp: float,
    volume: float,
    allow_widen_sl: bool = False,
) -> ValidatedAction:
    """Map raw LLM JSON to a validated action."""
    action = (raw.get("action") or "hold").lower().strip()
    if action not in ("hold", "close_full", "close_partial", "set_levels"):
        action = "hold"

    if action == "hold":
        return ValidatedAction("hold", 0.0, None, None, "hold")

    if action == "close_full":
        return ValidatedAction("close_full", 0.0, None, None, "close_full")

    if action == "close_partial":
        try:
            frac = float(raw.get("close_fraction") or 0.25)
        except (TypeError, ValueError):
            frac = 0.25
        frac = max(0.1, min(0.9, frac))
        if volume * frac < 0.01:
            return ValidatedAction("hold", 0.0, None, None, "partial too small")
        return ValidatedAction("close_partial", frac, None, None, "close_partial")

    # set_levels
    sl_raw = raw.get("new_sl")
    tp_raw = raw.get("new_tp")
    try:
        sl_f = float(sl_raw) if sl_raw is not None else None
    except (TypeError, ValueError):
        sl_f = None
    try:
        tp_f = float(tp_raw) if tp_raw is not None else None
    except (TypeError, ValueError):
        tp_f = None

    sl_v, tp_v, err = validate_sl_tp(
        symbol, side, bid, ask, sl_f, tp_f,
        allow_widen_sl=allow_widen_sl,
        original_sl=current_sl,
    )
    if err:
        log.info("Policy rejected set_levels: %s", err)
        return ValidatedAction("hold", 0.0, None, None, err)

    if sl_v is None and tp_v is None:
        return ValidatedAction("hold", 0.0, None, None, "hold")

    final_sl = sl_v if sl_v is not None else current_sl
    final_tp = tp_v if tp_v is not None else current_tp
    return ValidatedAction("set_levels", 0.0, final_sl, final_tp, "set_levels")
