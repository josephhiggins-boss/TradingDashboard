"""Forex trading strategies using the ta library for indicators."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum

import pandas as pd
from ta.momentum import RSIIndicator
from ta.trend import EMAIndicator, MACD
from ta.volatility import BollingerBands

log = logging.getLogger(__name__)


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


@dataclass
class Signal:
    symbol: str
    side: Side
    strategy: str
    price: float
    sl: float
    tp: float
    reason: str


class Strategy(ABC):
    name: str
    timeframe: str

    @abstractmethod
    def analyze(self, df: pd.DataFrame, symbol: str) -> Signal | None:
        """Return a Signal if conditions are met, else None."""
        ...


class EMACrossover(Strategy):
    """
    8/21 EMA crossover on M15.
    BUY when fast EMA crosses above slow EMA with RSI confirmation.
    SELL when fast EMA crosses below slow EMA.
    SL: 1.5x ATR. TP: 2x SL (1:2 risk-reward).
    """

    name = "EMA_Crossover"
    timeframe = "M15"

    def __init__(self, fast: int = 8, slow: int = 21, rsi_period: int = 14) -> None:
        self.fast = fast
        self.slow = slow
        self.rsi_period = rsi_period

    def analyze(self, df: pd.DataFrame, symbol: str) -> Signal | None:
        if len(df) < self.slow + 5:
            return None

        df = df.copy()
        df["ema_fast"] = EMAIndicator(df["close"], window=self.fast).ema_indicator()
        df["ema_slow"] = EMAIndicator(df["close"], window=self.slow).ema_indicator()
        df["rsi"] = RSIIndicator(df["close"], window=self.rsi_period).rsi()
        df["atr"] = _atr(df, 14)

        cur = df.iloc[-1]
        prev = df.iloc[-2]
        atr = cur["atr"]
        price = cur["close"]

        if prev["ema_fast"] <= prev["ema_slow"] and cur["ema_fast"] > cur["ema_slow"]:
            if cur["rsi"] < 70:
                sl = price - 1.5 * atr
                tp = price + 3.0 * atr
                return Signal(symbol, Side.BUY, self.name, price, sl, tp,
                              f"EMA {self.fast}/{self.slow} bullish cross, RSI={cur['rsi']:.0f}")

        if prev["ema_fast"] >= prev["ema_slow"] and cur["ema_fast"] < cur["ema_slow"]:
            if cur["rsi"] > 30:
                sl = price + 1.5 * atr
                tp = price - 3.0 * atr
                return Signal(symbol, Side.SELL, self.name, price, sl, tp,
                              f"EMA {self.fast}/{self.slow} bearish cross, RSI={cur['rsi']:.0f}")

        return None


class RSIMeanReversion(Strategy):
    """
    RSI oversold/overbought on H1 with Bollinger Band confirmation.
    BUY when RSI < 30 and price below lower BB.
    SELL when RSI > 70 and price above upper BB.
    SL: beyond the opposite BB. TP: middle BB.
    """

    name = "RSI_MeanReversion"
    timeframe = "H1"

    def __init__(self, rsi_period: int = 14, bb_period: int = 20) -> None:
        self.rsi_period = rsi_period
        self.bb_period = bb_period

    def analyze(self, df: pd.DataFrame, symbol: str) -> Signal | None:
        if len(df) < self.bb_period + 5:
            return None

        df = df.copy()
        df["rsi"] = RSIIndicator(df["close"], window=self.rsi_period).rsi()
        bb = BollingerBands(df["close"], window=self.bb_period, window_dev=2)
        df["bb_upper"] = bb.bollinger_hband()
        df["bb_lower"] = bb.bollinger_lband()
        df["bb_mid"] = bb.bollinger_mavg()

        cur = df.iloc[-1]
        price = cur["close"]

        if cur["rsi"] < 30 and price < cur["bb_lower"]:
            sl = cur["bb_lower"] - (cur["bb_mid"] - cur["bb_lower"])
            tp = cur["bb_mid"]
            return Signal(symbol, Side.BUY, self.name, price, sl, tp,
                          f"RSI={cur['rsi']:.0f} oversold + below lower BB")

        if cur["rsi"] > 70 and price > cur["bb_upper"]:
            sl = cur["bb_upper"] + (cur["bb_upper"] - cur["bb_mid"])
            tp = cur["bb_mid"]
            return Signal(symbol, Side.SELL, self.name, price, sl, tp,
                          f"RSI={cur['rsi']:.0f} overbought + above upper BB")

        return None


class LondonBreakout(Strategy):
    """
    Range breakout at London session open.
    Measures the Asian session range (00:00-07:00 GMT) and trades the
    breakout of that range during London open (07:00-08:00 GMT).
    SL: opposite side of Asian range. TP: 1.5x range width.
    """

    name = "London_Breakout"
    timeframe = "M15"

    def analyze(self, df: pd.DataFrame, symbol: str) -> Signal | None:
        if len(df) < 50:
            return None

        df = df.copy()
        now = df.index[-1]

        if not (7 <= now.hour <= 8):
            return None

        today = now.normalize()
        asian = df[(df.index >= today) & (df.index.hour < 7)]
        if len(asian) < 4:
            return None

        range_high = asian["high"].max()
        range_low = asian["low"].min()
        range_width = range_high - range_low

        if range_width <= 0:
            return None

        price = df.iloc[-1]["close"]

        if price > range_high:
            sl = range_low
            tp = price + 1.5 * range_width
            return Signal(symbol, Side.BUY, self.name, price, sl, tp,
                          f"London breakout above Asian range ({range_low:.5f}-{range_high:.5f})")

        if price < range_low:
            sl = range_high
            tp = price - 1.5 * range_width
            return Signal(symbol, Side.SELL, self.name, price, sl, tp,
                          f"London breakout below Asian range ({range_low:.5f}-{range_high:.5f})")

        return None


ALL_STRATEGIES: list[Strategy] = [
    EMACrossover(),
    RSIMeanReversion(),
    LondonBreakout(),
]


def _atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Average True Range."""
    high_low = df["high"] - df["low"]
    high_close = (df["high"] - df["close"].shift()).abs()
    low_close = (df["low"] - df["close"].shift()).abs()
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    return tr.rolling(window=period).mean()
