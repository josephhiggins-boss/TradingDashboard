"""Position sizing and risk management."""

from __future__ import annotations

import logging
from typing import Any

from forextrader import broker
from forextrader.config import Config
from forextrader.instruments import get_pip_size, get_contract_size, is_crypto_symbol, pip_value_per_lot
from forextrader.strategies import Signal, Strategy

log = logging.getLogger(__name__)

DEMO_STARTING_EQUITY = 100_000.0
HALF_KELLY_CAP = 0.005  # Never risk >0.5% of account on a single trade


def _half_kelly_from_floor(pf_floor: float, avg_win: float, avg_loss: float) -> float:
    """Half-Kelly fraction derived from a lower-CI-floor profit factor.

    Given PF_floor = avg_win * p_win / (avg_loss * p_loss), we solve for the
    implied win probability W consistent with the floor PF at the observed
    avg_win / avg_loss ratio (both positive, in pips), then apply the
    standard Kelly formula f* = W - (1-W)/(avg_win/avg_loss), and halve it.
    Result is clamped to [0, HALF_KELLY_CAP].

    Returns 0 if inputs are degenerate (floor<=1 or bad win/loss ratios).
    """
    if pf_floor <= 1.0 or avg_win <= 0 or avg_loss <= 0:
        return 0.0
    r = avg_win / avg_loss
    # W from PF_floor = r * W / (1 - W)  ->  W = PF_floor / (r + PF_floor)
    w = pf_floor / (r + pf_floor)
    f_kelly = w - (1.0 - w) / r
    if f_kelly <= 0:
        return 0.0
    half = f_kelly / 2.0
    return min(HALF_KELLY_CAP, half)


def _effective_risk_per_trade(cfg: Config, strat: Strategy | None) -> tuple[float, str]:
    """Return (risk_fraction, source_label). Half-Kelly off the strategy's
    lower CI floor when available; else cfg.risk_per_trade."""
    floor = float(getattr(strat, "kelly_floor_pf", 0.0) or 0.0) if strat else 0.0
    avg_w = float(getattr(strat, "avg_win_pips", 0.0) or 0.0) if strat else 0.0
    avg_l = float(getattr(strat, "avg_loss_pips", 0.0) or 0.0) if strat else 0.0
    if floor > 1.0 and avg_w > 0 and avg_l > 0:
        f = _half_kelly_from_floor(floor, avg_w, avg_l)
        if f > 0:
            return f, f"half-Kelly(floor={floor:.2f},R={avg_w/avg_l:.2f})"
    return float(cfg.risk_per_trade), "cfg.risk_per_trade"


def calculate_lot_size(signal: Signal, cfg: Config, strat: Strategy | None = None) -> float:
    """
    Calculate lot size based on risk per trade.

    Risk amount = account_balance * risk_per_trade
    Lot size = risk_amount / (SL distance in points * point value)

    If `strat` carries `kelly_floor_pf`, `avg_win_pips`, `avg_loss_pips`,
    half-Kelly (capped at 0.5%) is used instead of cfg.risk_per_trade.

    Falls back to cfg.lot_size if calculation fails.
    """
    try:
        account = broker.account_info(signal.symbol)
        balance = account.get("balance", 0)
        if balance <= 0:
            return cfg.lot_size

        risk_frac, risk_source = _effective_risk_per_trade(cfg, strat)
        risk_amount = balance * risk_frac

        sl_distance = abs(signal.price - signal.sl)
        if sl_distance <= 0:
            return cfg.lot_size

        info = broker.symbol_info(signal.symbol)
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
            "Risk calc: balance=%.2f risk=%.4f (%s) sl_dist=%.5f -> lot=%.2f",
            balance, risk_frac, risk_source, sl_distance, lot,
        )
        return lot
    except Exception:
        log.warning("Risk calculation failed, using default lot size", exc_info=True)
        return cfg.lot_size


def calculate_demo_lot_size(
    signal: Signal,
    cfg: Config,
    realized_pnl_pips: float = 0.0,
    strat: Strategy | None = None,
) -> float:
    """
    Percentage-based position sizing for demo/paper mode.

    Uses a virtual equity that shrinks with realized losses,
    so lot size automatically decreases during drawdowns.
    Works for forex, gold, and indices.

    If `strat` carries `kelly_floor_pf`, `avg_win_pips`, `avg_loss_pips`,
    half-Kelly (capped at 0.5%) is used instead of cfg.risk_per_trade.
    """
    try:
        pip_sz = get_pip_size(signal.symbol)
        pv_per_lot = pip_value_per_lot(signal.symbol)

        virtual_equity = DEMO_STARTING_EQUITY + (realized_pnl_pips * pv_per_lot * cfg.lot_size)
        virtual_equity = max(virtual_equity, 1000.0)

        risk_frac, risk_source = _effective_risk_per_trade(cfg, strat)
        risk_amount = virtual_equity * risk_frac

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
            "Demo risk calc: equity=%.0f risk=%.4f (%s) sl=%.1f pips -> lot=%.2f",
            virtual_equity, risk_frac, risk_source, sl_pips, lot,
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
    for p in broker.positions_get():
        if is_crypto_symbol(str(p.get("symbol", ""))):
            n += 1
    return n


def check_max_positions(cfg: Config, max_per_symbol: int = 1) -> dict[str, int]:
    """Return count of open positions per symbol."""
    positions = broker.positions_get()
    counts: dict[str, int] = {}
    for p in positions:
        sym = p.get("symbol", "")
        counts[sym] = counts.get(sym, 0) + 1
    return counts
