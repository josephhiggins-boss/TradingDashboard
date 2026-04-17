"""MT5 demo market-order executor for the Track 1 agent loop.

Placed under `agents/` deliberately — the top-level `forextrader.executor`
module already belongs to the legacy strategy runner and must not be
disturbed. This module is the agent-subsystem's sole path to submitting
orders.

Wraps `mt5_bridge.order_send` with:
  - risk-scaled volume sizing off `trade_tick_value_loss` × SL distance
  - volume snapping to `volume_step`, clamping to `[volume_min, volume_max]`
  - `symbol_select` + fresh-tick price pickup
  - required-field fill-out (`type_filling`, `type_time`, `deviation`, `magic`)
  - crash-window mitigation via pending JSONL *before* the caller INSERTs

Returns `FillResult(ticket, fill_price, volume)` on success, `None` on any
rejection (unmapped, no tick, volume compute failure, MT5 retcode mismatch).
The caller is responsible for translating None into `log + skip + no SQLite
row`.

This module does NOT touch LIVE-money accounts — the deployment policy in
CLAUDE.md §2 Deployment policy gates that separately.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .. import mt5_bridge

log = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PENDING_LOG = _REPO_ROOT / "data" / "agent_pending_fills.jsonl"

_MAGIC = 314159  # stable ID for agent-originated deals in the MT5 terminal
_DEVIATION = 20  # max slippage in points vs requested price


@dataclass(frozen=True)
class FillResult:
    ticket: int
    fill_price: float
    volume: float


def _compute_volume(
    info: dict[str, Any],
    balance_eur: float,
    risk_pct: float,
    entry: float,
    stop_loss: float,
) -> float | None:
    """Size lots so a move from entry to SL loses exactly `risk_eur`.

    Uses `trade_tick_value_loss` (account-currency loss per 1-tick adverse
    move at 1 lot) — that is what MT5 actually debits, and on indirect
    quotes it differs from `trade_tick_value`.
    """
    tick_size = float(info.get("trade_tick_size") or info.get("point") or 0.0)
    tick_value_loss = float(info.get("trade_tick_value_loss") or 0.0)
    if tick_size <= 0.0 or tick_value_loss <= 0.0:
        log.warning("mt5_executor: missing tick data for %s", info.get("name"))
        return None

    sl_distance = abs(float(entry) - float(stop_loss))
    if sl_distance <= 0.0:
        return None
    sl_ticks = sl_distance / tick_size
    loss_per_lot_at_sl = sl_ticks * tick_value_loss
    if loss_per_lot_at_sl <= 0.0:
        return None

    risk_eur = balance_eur * float(risk_pct) / 100.0
    raw_volume = risk_eur / loss_per_lot_at_sl

    vol_min = float(info.get("volume_min") or 0.01)
    vol_max = float(info.get("volume_max") or 100.0)
    vol_step = float(info.get("volume_step") or 0.01)

    steps = round(raw_volume / vol_step)
    snapped = steps * vol_step
    snapped = max(vol_min, min(vol_max, snapped))
    return round(snapped, 2)


def _log_pending(entry: dict[str, Any]) -> None:
    """Append a pending-fill record BEFORE the caller writes to SQLite.

    If the process crashes between MT5 fill and SQLite INSERT, this file
    is the only trail back to the orphan position.
    """
    try:
        _PENDING_LOG.parent.mkdir(parents=True, exist_ok=True)
        with _PENDING_LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    except OSError:
        log.exception("mt5_executor: failed to append to %s", _PENDING_LOG)


def submit_market(
    proposal: dict[str, Any],
    broker_symbol: str,
    balance_eur: float,
) -> FillResult | None:
    """Submit a market order to MT5 demo with inline SL/TP.

    Args:
        proposal: Agent proposal dict — must have `direction`, `entry_price`,
            `stop_loss`, `take_profit`, `risk_pct`. `symbol` is the agent-
            universe symbol (used for `comment` only); the order goes to
            `broker_symbol`.
        broker_symbol: Vantage-side symbol (output of
            `broker_symbols.to_broker_symbol`). Caller must translate first —
            passing the agent-universe symbol here will almost certainly
            reject.
        balance_eur: Current account balance in EUR. Used for risk sizing.

    Returns:
        FillResult on success, None on any rejection path (log already
        emitted at the point of rejection).
    """
    if not mt5_bridge.symbol_select(broker_symbol):
        log.warning("mt5_executor: symbol_select failed for %s", broker_symbol)
        return None

    info = mt5_bridge.symbol_info(broker_symbol)
    if info is None:
        log.warning("mt5_executor: symbol_info missing for %s", broker_symbol)
        return None

    volume = _compute_volume(
        info,
        balance_eur,
        float(proposal["risk_pct"]),
        float(proposal["entry_price"]),
        float(proposal["stop_loss"]),
    )
    if volume is None:
        log.warning("mt5_executor: volume compute failed for %s", broker_symbol)
        return None

    tick = mt5_bridge.get_tick(broker_symbol)
    if tick is None:
        log.warning("mt5_executor: no tick for %s", broker_symbol)
        return None

    import MetaTrader5 as mt5  # local import to keep module load cheap

    direction = str(proposal["direction"]).lower()
    if direction == "long":
        order_type = mt5.ORDER_TYPE_BUY
        price = float(tick["ask"])
    elif direction == "short":
        order_type = mt5.ORDER_TYPE_SELL
        price = float(tick["bid"])
    else:
        log.warning("mt5_executor: unknown direction %r", direction)
        return None

    request = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": broker_symbol,
        "volume": volume,
        "type": order_type,
        "price": price,
        "sl": float(proposal["stop_loss"]),
        "tp": float(proposal["take_profit"]),
        "deviation": _DEVIATION,
        "magic": _MAGIC,
        "comment": f"agent:{proposal.get('symbol', '')}"[:31],  # MT5 caps comment at 31 chars
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": mt5.ORDER_FILLING_IOC,
    }

    result = mt5_bridge.order_send(request)
    if result is None:
        log.warning("mt5_executor: order_send returned None for %s", broker_symbol)
        return None

    retcode = int(result.get("retcode", 0))
    if retcode != mt5.TRADE_RETCODE_DONE:
        log.warning(
            "mt5_executor: order_send retcode=%s comment=%s symbol=%s",
            retcode, result.get("comment"), broker_symbol,
        )
        return None

    ticket = int(result.get("order") or result.get("deal") or 0)
    fill_price = float(result.get("price") or price)

    _log_pending({
        "ts": datetime.now(timezone.utc).isoformat(),
        "ticket": ticket,
        "broker_symbol": broker_symbol,
        "agent_symbol": proposal.get("symbol"),
        "direction": direction,
        "volume": volume,
        "fill_price": fill_price,
        "sl": float(proposal["stop_loss"]),
        "tp": float(proposal["take_profit"]),
    })

    log.info(
        "mt5_executor: filled %s %s vol=%s @ %.5f ticket=%s",
        broker_symbol, direction, volume, fill_price, ticket,
    )
    return FillResult(ticket=ticket, fill_price=fill_price, volume=volume)


__all__ = ["FillResult", "submit_market"]
