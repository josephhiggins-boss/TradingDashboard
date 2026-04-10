"""Cap SL/TP using recent range so targets are not far beyond plausible historical extremes."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pandas as pd

if TYPE_CHECKING:
    from forextrader.strategies import Signal, Side

log = logging.getLogger(__name__)

DEFAULT_LOOKBACK = 400
DEFAULT_MAX_ATR_BEYOND = 1.5


def history_range_stats(df: pd.DataFrame, lookback: int = DEFAULT_LOOKBACK) -> tuple[float, float, int]:
    """Return (max_high, min_low, bars_used) over last `lookback` rows."""
    n = min(max(1, lookback), len(df))
    sl = df.iloc[-n:]
    hi = float(sl["high"].max())
    lo = float(sl["low"].min())
    return hi, lo, n


def clamp_tp_price(
    side: Side,
    tp: float,
    df: pd.DataFrame,
    *,
    lookback: int = DEFAULT_LOOKBACK,
    max_atr_beyond: float = DEFAULT_MAX_ATR_BEYOND,
    atr: float | None = None,
) -> tuple[float, bool]:
    """
    Single TP price vs recent range (open positions or post-LLM validation).
    BUY: cap at N-bar high + max_atr_beyond*ATR. SELL: floor at N-bar low - same.
    """
    from forextrader.strategies import Side, _atr

    if len(df) < 30:
        return tp, False

    hi, lo, n = history_range_stats(df, lookback)
    if atr is None or atr <= 0:
        atr_series = _atr(df, 14)
        atr = float(atr_series.iloc[-1]) if len(atr_series) and not pd.isna(atr_series.iloc[-1]) else 1e-9
    if atr <= 0:
        atr = 1e-9
    ext = max_atr_beyond * atr

    if side == Side.BUY:
        cap = hi + ext
        if tp > cap:
            log.info(
                "TP capped (BUY): %.5f -> %.5f (%d-bar high %.5f + %.2f ATR)",
                tp, cap, n, hi, max_atr_beyond,
            )
            return cap, True
    elif side == Side.SELL:
        floor = lo - ext
        if tp < floor:
            log.info(
                "TP capped (SELL): %.5f -> %.5f (%d-bar low %.5f - %.2f ATR)",
                tp, floor, n, lo, max_atr_beyond,
            )
            return floor, True
    return tp, False


def open_position_tp_history_context(
    side: str,
    tp: float,
    df: pd.DataFrame,
    *,
    lookback: int = DEFAULT_LOOKBACK,
    max_atr_beyond: float = DEFAULT_MAX_ATR_BEYOND,
) -> str:
    """Human-readable block for LLM position monitor: TP vs range + warning if unrealistic."""
    from forextrader.strategies import _atr

    if len(df) < 30:
        return ""
    hi, lo, n = history_range_stats(df, lookback)
    atr_series = _atr(df, 14)
    atr = float(atr_series.iloc[-1]) if len(atr_series) and not pd.isna(atr_series.iloc[-1]) else 0.0
    if atr <= 0:
        return ""
    ext = max_atr_beyond * atr
    lines = [
        f"=== TP vs {n}-bar H1 range (same logic as entry TP clamp) ===",
        f"Range high {hi:.5f}  low {lo:.5f}  (soft limit ±{max_atr_beyond:.2f} ATR beyond extreme)",
    ]
    if side == "BUY":
        beyond = (tp - hi) / atr
        cap = hi + ext
        lines.append(f"Current TP {tp:.5f}: {beyond:+.2f} ATR vs range high; sanity cap ≈ {cap:.5f}")
        if beyond > max_atr_beyond + 0.25:
            lines.append(
                "NOTE: TP sits beyond typical recent range — consider set_levels to move TP closer "
                f"unless you explicitly target a major breakout (cap ≈ {cap:.5f})."
            )
    elif side == "SELL":
        beyond = (lo - tp) / atr
        floor = lo - ext
        lines.append(f"Current TP {tp:.5f}: {beyond:+.2f} ATR vs range low; sanity floor ≈ {floor:.5f}")
        if beyond > max_atr_beyond + 0.25:
            lines.append(
                "NOTE: TP sits beyond typical recent range — consider set_levels to move TP closer "
                f"unless breakout thesis (floor ≈ {floor:.5f})."
            )
    return "\n".join(lines)


def clamp_signal_to_history(
    signal: "Signal",
    df: pd.DataFrame,
    lookback: int = DEFAULT_LOOKBACK,
    max_atr_beyond: float = DEFAULT_MAX_ATR_BEYOND,
) -> "Signal":
    """
    Limit TP so it does not sit far beyond the recent range high (BUY) or low (SELL).

    ATR-based extension beyond N-bar extremes allows small breakouts; raw ATR*mult TP
    alone can otherwise land at prices not traded in months on pairs like USDJPY.
    """
    from forextrader.strategies import Side

    if len(df) < 30:
        return signal

    atr = signal.atr if signal.atr and signal.atr > 0 else None
    new_tp, changed = clamp_tp_price(
        signal.side,
        signal.tp,
        df,
        lookback=lookback,
        max_atr_beyond=max_atr_beyond,
        atr=atr,
    )
    if changed:
        signal.tp = new_tp
        _, _, n = history_range_stats(df, lookback)
        signal.reason = f"{signal.reason} | TP capped vs {n}-bar range"

    return signal
