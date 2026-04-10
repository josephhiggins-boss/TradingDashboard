"""Market regime detection using ADX, ATR, and trend indicators."""

from __future__ import annotations

import logging
from enum import Enum

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)


class Regime(str, Enum):
    TRENDING_UP = "TRENDING_UP"
    TRENDING_DOWN = "TRENDING_DOWN"
    RANGING = "RANGING"
    VOLATILE = "VOLATILE"


# Strategy compatibility matrix
# EMA_Crossover: only trade in trending markets
# RSI_MeanReversion: trade in ranging + trending, skip only VOLATILE (news spikes)
_STRATEGY_REGIME_COMPAT: dict[str, set[Regime]] = {
    "EMA_Crossover": {Regime.TRENDING_UP, Regime.TRENDING_DOWN},
    "RSI_MeanReversion": {Regime.RANGING, Regime.TRENDING_UP, Regime.TRENDING_DOWN},
    "MTF_Pullback": {Regime.TRENDING_UP, Regime.TRENDING_DOWN},
    "Session_Breakout": {Regime.RANGING, Regime.TRENDING_UP, Regime.TRENDING_DOWN},
}


def _adx(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Average Directional Index -- measures trend strength regardless of direction."""
    high = df["high"]
    low = df["low"]
    close = df["close"]

    plus_dm = high.diff()
    minus_dm = -low.diff()

    plus_dm = plus_dm.where((plus_dm > minus_dm) & (plus_dm > 0), 0.0)
    minus_dm = minus_dm.where((minus_dm > plus_dm) & (minus_dm > 0), 0.0)

    tr_h = high - low
    tr_hc = (high - close.shift()).abs()
    tr_lc = (low - close.shift()).abs()
    tr = pd.concat([tr_h, tr_hc, tr_lc], axis=1).max(axis=1)

    atr = tr.ewm(span=period, adjust=False).mean()
    plus_di = 100 * (plus_dm.ewm(span=period, adjust=False).mean() / atr)
    minus_di = 100 * (minus_dm.ewm(span=period, adjust=False).mean() / atr)

    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    adx = dx.ewm(span=period, adjust=False).mean()
    return adx


class RegimeDetector:
    """Classifies the current market regime from an OHLC DataFrame."""

    def __init__(
        self,
        adx_trend_threshold: float = 25.0,
        adx_range_threshold: float = 20.0,
        atr_volatile_ratio: float = 2.5,
        ema_period: int = 200,
        adx_period: int = 14,
        atr_avg_window: int = 100,
    ) -> None:
        self._adx_trend = adx_trend_threshold
        self._adx_range = adx_range_threshold
        self._atr_volatile = atr_volatile_ratio
        self._ema_period = ema_period
        self._adx_period = adx_period
        self._atr_avg_window = atr_avg_window

    def detect(self, df: pd.DataFrame) -> Regime:
        """Classify the current bar's market regime.

        Requires at least 200 bars of data.
        """
        if len(df) < self._ema_period + 20:
            return Regime.RANGING

        adx_series = _adx(df, self._adx_period)
        adx_val = adx_series.iloc[-1]

        from ta.trend import EMAIndicator
        ema200 = EMAIndicator(df["close"], window=self._ema_period).ema_indicator()

        high_low = df["high"] - df["low"]
        high_close = (df["high"] - df["close"].shift()).abs()
        low_close = (df["low"] - df["close"].shift()).abs()
        tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
        atr = tr.rolling(14).mean()
        atr_avg = atr.rolling(self._atr_avg_window).mean()

        atr_val = atr.iloc[-1]
        atr_avg_val = atr_avg.iloc[-1]
        price = df["close"].iloc[-1]
        ema_val = ema200.iloc[-1]

        if pd.isna(adx_val) or pd.isna(atr_val) or pd.isna(atr_avg_val) or pd.isna(ema_val):
            return Regime.RANGING

        # Volatile: ATR spike well above average (news event in progress)
        if atr_avg_val > 0 and (atr_val / atr_avg_val) > self._atr_volatile:
            return Regime.VOLATILE

        # Trending: ADX above threshold + price clearly on one side of EMA
        if adx_val >= self._adx_trend:
            if price > ema_val:
                return Regime.TRENDING_UP
            else:
                return Regime.TRENDING_DOWN

        # Ranging: ADX below range threshold
        if adx_val < self._adx_range:
            return Regime.RANGING

        # Middle ground: weak trend, still classify by EMA direction
        if price > ema_val:
            return Regime.TRENDING_UP
        return Regime.TRENDING_DOWN

    def is_compatible(self, strategy_name: str, regime: Regime) -> bool:
        """Check if a strategy should trade in the given regime."""
        allowed = _STRATEGY_REGIME_COMPAT.get(strategy_name)
        if allowed is None:
            return True
        return regime in allowed

    def detect_from_precomputed(
        self,
        adx_val: float,
        atr_val: float,
        atr_avg_val: float,
        price: float,
        ema200_val: float,
    ) -> Regime:
        """Classify regime from pre-calculated indicator values (for backtesting)."""
        if np.isnan(adx_val) or np.isnan(atr_val) or np.isnan(atr_avg_val) or np.isnan(ema200_val):
            return Regime.RANGING

        if atr_avg_val > 0 and (atr_val / atr_avg_val) > self._atr_volatile:
            return Regime.VOLATILE

        if adx_val >= self._adx_trend:
            return Regime.TRENDING_UP if price > ema200_val else Regime.TRENDING_DOWN

        if adx_val < self._adx_range:
            return Regime.RANGING

        return Regime.TRENDING_UP if price > ema200_val else Regime.TRENDING_DOWN
