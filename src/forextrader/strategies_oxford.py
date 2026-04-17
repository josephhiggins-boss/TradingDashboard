"""Oxford-style strategy wrappers: ALPHA20 fractal breakout + DELTA20 ER regime.

Promoted from scripts/sweep_oxford.py after bootstrap passed (n>=40, p5>=1.0).
Wraps the pure-pandas generators in forextrader.oxford_signals so they plug
into the live runner and backtester.

Semantics match the sweep: no session filter, no volatility filter, no regime
filter. The edge comes from raw price structure (fractals) or efficiency-ratio
regime, not from hand-tuned blackout windows.

Both wrappers are edge-triggered: analyze() emits a Signal only when the prev
bar's signal was HOLD and the current bar's signal is BUY/SELL. This mirrors
the sweep's behaviour where the next-bar entry fires once per signal flip.
"""

from __future__ import annotations

import logging

import numpy as np
import pandas as pd

from forextrader.oxford_signals import (
    compute_alpha20_signals,
    compute_delta20_signals,
)
from forextrader.strategies import Side, Signal, Strategy

log = logging.getLogger(__name__)


def _atr14(df: pd.DataFrame) -> pd.Series:
    hi_lo = df["high"] - df["low"]
    hi_cp = (df["high"] - df["close"].shift()).abs()
    lo_cp = (df["low"] - df["close"].shift()).abs()
    return pd.concat([hi_lo, hi_cp, lo_cp], axis=1).max(axis=1).rolling(14).mean()


def _ensure_base_indicators(df: pd.DataFrame, adapt_w: int = 50) -> pd.DataFrame:
    """Add ATR14 + ATR_med columns if missing. Does NOT dropna (leaves caller to guard)."""
    if "ATR14" not in df.columns:
        df = df.copy()
        if "atr" in df.columns:
            df["ATR14"] = df["atr"]
        else:
            df["ATR14"] = _atr14(df)
    if "ATR_med" not in df.columns:
        df["ATR_med"] = df["ATR14"].rolling(adapt_w).median()
    return df


class AlphaFractal(Strategy):
    """ALPHA20 — adaptive Bill Williams fractal breakout on H1.

    Close above the last confirmed fractal high -> BUY.
    Close below the last confirmed fractal low -> SELL.
    Fractal lookback adapts to ATR14 / ATR_med(50) so stops scale with regime.

    SL/TP sized in ATR14 multiples. No session or volatility gating.
    """

    name = "ALPHA20_Fractal"
    timeframe = "H1"

    def __init__(
        self,
        base_n: int = 2,
        adapt_w: int = 50,
        sl_atr: float = 2.0,
        tp_atr: float = 3.0,
        allowed_symbols: list[str] | None = None,
    ) -> None:
        self.base_n = base_n
        self.adapt_w = adapt_w
        self.sl_atr = sl_atr
        self.tp_atr = tp_atr
        self.allowed_symbols = allowed_symbols

    def analyze(self, df: pd.DataFrame, symbol: str) -> Signal | None:
        if not self.should_trade(symbol):
            return None
        if len(df) < max(210, self.adapt_w + 20):
            return None

        base = _ensure_base_indicators(df, adapt_w=self.adapt_w)
        sig_df = compute_alpha20_signals(base, base_n=self.base_n, adapt_w=self.adapt_w)

        cur_sig = sig_df["alpha_signal"].iloc[-1]
        prev_sig = sig_df["alpha_signal"].iloc[-2]
        if cur_sig == "HOLD" or prev_sig != "HOLD":
            return None

        price = float(sig_df["close"].iloc[-1])
        atr_val = float(sig_df["ATR14"].iloc[-1])
        if not np.isfinite(atr_val) or atr_val <= 0:
            return None

        if cur_sig == "BUY":
            return Signal(
                symbol, Side.BUY, self.name, price,
                price - self.sl_atr * atr_val,
                price + self.tp_atr * atr_val,
                f"ALPHA20 fractal break UP base_n={self.base_n}",
                atr=atr_val,
            )
        if cur_sig == "SELL":
            return Signal(
                symbol, Side.SELL, self.name, price,
                price + self.sl_atr * atr_val,
                price - self.tp_atr * atr_val,
                f"ALPHA20 fractal break DOWN base_n={self.base_n}",
                atr=atr_val,
            )
        return None


class DeltaER(Strategy):
    """DELTA20 — Kaufman Efficiency Ratio regime on H1.

    ER = |net move over er_w bars| / sum(|bar-to-bar moves|).
    High ER (>er_high) -> trend-follow the net direction.
    Low ER (<er_low) -> fade the 20-bar extreme (mean-revert).

    SL/TP sized in ATR14 multiples. No session or volatility gating.
    """

    name = "DELTA20_ER"
    timeframe = "H1"

    def __init__(
        self,
        er_w: int = 10,
        er_high: float = 0.30,
        er_low: float = 0.10,
        mr_w: int = 20,
        sl_atr: float = 1.5,
        tp_atr: float = 3.0,
        allowed_symbols: list[str] | None = None,
    ) -> None:
        self.er_w = er_w
        self.er_high = er_high
        self.er_low = er_low
        self.mr_w = mr_w
        self.sl_atr = sl_atr
        self.tp_atr = tp_atr
        self.allowed_symbols = allowed_symbols

    def analyze(self, df: pd.DataFrame, symbol: str) -> Signal | None:
        if not self.should_trade(symbol):
            return None
        if len(df) < max(210, self.er_w + self.mr_w + 5):
            return None

        base = _ensure_base_indicators(df)
        sig_df = compute_delta20_signals(
            base, er_w=self.er_w, er_high=self.er_high,
            er_low=self.er_low, mr_w=self.mr_w,
        )

        cur_sig = sig_df["delta_signal"].iloc[-1]
        prev_sig = sig_df["delta_signal"].iloc[-2]
        if cur_sig == "HOLD" or prev_sig != "HOLD":
            return None

        price = float(sig_df["close"].iloc[-1])
        atr_val = float(sig_df["ATR14"].iloc[-1])
        er_val = float(sig_df["ER"].iloc[-1])
        if not np.isfinite(atr_val) or atr_val <= 0:
            return None

        if cur_sig == "BUY":
            return Signal(
                symbol, Side.BUY, self.name, price,
                price - self.sl_atr * atr_val,
                price + self.tp_atr * atr_val,
                f"DELTA20 ER={er_val:.2f} regime BUY",
                atr=atr_val,
            )
        if cur_sig == "SELL":
            return Signal(
                symbol, Side.SELL, self.name, price,
                price + self.sl_atr * atr_val,
                price - self.tp_atr * atr_val,
                f"DELTA20 ER={er_val:.2f} regime SELL",
                atr=atr_val,
            )
        return None
