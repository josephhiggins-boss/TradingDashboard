"""Forex trading strategies using the ta library for indicators."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum

import pandas as pd
from ta.momentum import RSIIndicator
from ta.trend import EMAIndicator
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
    atr: float = 0.0
    trailing: bool = False
    trail_activation_atr: float = 1.0
    trail_distance_atr: float = 1.0


class Strategy(ABC):
    name: str
    timeframe: str
    allowed_symbols: list[str] | None = None
    # Capital gating. `verified` means the strategy has passed the corrected
    # bootstrap framework (post commit 7846b41) at n>=30, 90% CI floor >=1.0,
    # post-cost. Unverified strategies still compute signals (logged for data
    # collection) but their orders are gated out by capital_weight==0.0.
    verified: bool = False
    capital_weight: float = 0.0
    # Half-Kelly sizing inputs. When kelly_floor_pf>1.0 and both avg-pip
    # stats are positive, risk.py uses half-Kelly off the lower CI floor
    # (capped at 0.5% of account) instead of cfg.risk_per_trade. Values
    # come from the K=5 walk-forward bootstrap (see bootstrap_pf_deep.py).
    kelly_floor_pf: float = 0.0
    avg_win_pips: float = 0.0
    avg_loss_pips: float = 0.0

    def should_trade(self, symbol: str) -> bool:
        """Check if this strategy is allowed to trade this symbol."""
        if self.allowed_symbols is None:
            return True
        return symbol.upper() in [s.upper() for s in self.allowed_symbols]

    @abstractmethod
    def analyze(self, df: pd.DataFrame, symbol: str) -> Signal | None:
        """Return a Signal if conditions are met, else None."""
        ...


class EMACrossover(Strategy):
    """
    8/21 EMA crossover on H4 with multi-layer filtering.

    On H4, each bar captures large price swings. Spread + slippage cost
    becomes negligible relative to the trade size (1-3% of move vs 10-20% on M15).

    Filters (all on by default):
      - Trend: only trade in the direction of the 200-period EMA
      - Session: only trade during London+NY hours (07:00-17:00 UTC)
      - Volatility: skip when ATR is too flat or too wild vs its 100-bar average
    """

    name = "EMA_Crossover"
    timeframe = "H4"

    def __init__(
        self,
        fast: int = 8,
        slow: int = 21,
        rsi_period: int = 14,
        sl_atr: float = 1.5,
        tp_atr: float = 3.0,
        trend_filter: bool = True,
        trend_ema: int = 200,
        session_filter: bool = True,
        session_start: int = 7,
        session_end: int = 17,
        volatility_filter: bool = True,
        atr_floor: float = 0.4,
        atr_ceil: float = 2.5,
        pair_params: dict[str, dict[str, float]] | None = None,
        trailing: bool = True,
        trail_activation_atr: float = 1.0,
        trail_distance_atr: float = 1.0,
        allowed_symbols: list[str] | None = None,
    ) -> None:
        self.fast = fast
        self.slow = slow
        self.rsi_period = rsi_period
        self.sl_atr = sl_atr
        self.tp_atr = tp_atr
        self.trend_filter = trend_filter
        self.trend_ema = trend_ema
        self.session_filter = session_filter
        self.session_start = session_start
        self.session_end = session_end
        self.volatility_filter = volatility_filter
        self.atr_floor = atr_floor
        self.atr_ceil = atr_ceil
        self.pair_params = pair_params or {}
        self.trailing = trailing
        self.trail_activation_atr = trail_activation_atr
        self.trail_distance_atr = trail_distance_atr
        self.allowed_symbols = allowed_symbols

    def _sl_tp(self, symbol: str) -> tuple[float, float]:
        pp = self.pair_params.get(symbol, {})
        return pp.get("sl_atr", self.sl_atr), pp.get("tp_atr", self.tp_atr)

    def analyze(self, df: pd.DataFrame, symbol: str) -> Signal | None:
        if not self.should_trade(symbol):
            return None
        if len(df) < max(self.trend_ema, 200) + 5:
            return None

        now = df.index[-1]

        if self.session_filter:
            h = now.hour
            if not (self.session_start <= h < self.session_end):
                return None

        df = df.copy()
        df["ema_fast"] = EMAIndicator(df["close"], window=self.fast).ema_indicator()
        df["ema_slow"] = EMAIndicator(df["close"], window=self.slow).ema_indicator()
        df["rsi"] = RSIIndicator(df["close"], window=self.rsi_period).rsi()
        df["atr"] = _atr(df, 14)

        cur = df.iloc[-1]
        prev = df.iloc[-2]
        atr_val = cur["atr"]
        price = cur["close"]

        if pd.isna(atr_val) or atr_val <= 0:
            return None

        if self.volatility_filter:
            atr_avg = df["atr"].rolling(100).mean().iloc[-1]
            if not pd.isna(atr_avg) and atr_avg > 0:
                ratio = atr_val / atr_avg
                if ratio < self.atr_floor or ratio > self.atr_ceil:
                    return None

        buy_cross = prev["ema_fast"] <= prev["ema_slow"] and cur["ema_fast"] > cur["ema_slow"]
        sell_cross = prev["ema_fast"] >= prev["ema_slow"] and cur["ema_fast"] < cur["ema_slow"]

        if not buy_cross and not sell_cross:
            return None

        if self.trend_filter:
            ema_trend = EMAIndicator(df["close"], window=self.trend_ema).ema_indicator().iloc[-1]
            if not pd.isna(ema_trend):
                if buy_cross and price < ema_trend:
                    return None
                if sell_cross and price > ema_trend:
                    return None

        sl_mult, tp_mult = self._sl_tp(symbol)

        if buy_cross and cur["rsi"] < 70:
            sl = price - sl_mult * atr_val
            tp = price + tp_mult * atr_val
            filters = []
            if self.trend_filter:
                filters.append("trend-aligned")
            if self.trailing:
                filters.append("trailing")
            return Signal(
                symbol, Side.BUY, self.name, price, sl, tp,
                f"EMA {self.fast}/{self.slow} bull cross, RSI={cur['rsi']:.0f}"
                + (f" [{', '.join(filters)}]" if filters else ""),
                atr=atr_val,
                trailing=self.trailing,
                trail_activation_atr=self.trail_activation_atr,
                trail_distance_atr=self.trail_distance_atr,
            )

        if sell_cross and cur["rsi"] > 30:
            sl = price + sl_mult * atr_val
            tp = price - tp_mult * atr_val
            filters = []
            if self.trend_filter:
                filters.append("trend-aligned")
            if self.trailing:
                filters.append("trailing")
            return Signal(
                symbol, Side.SELL, self.name, price, sl, tp,
                f"EMA {self.fast}/{self.slow} bear cross, RSI={cur['rsi']:.0f}"
                + (f" [{', '.join(filters)}]" if filters else ""),
                atr=atr_val,
                trailing=self.trailing,
                trail_activation_atr=self.trail_activation_atr,
                trail_distance_atr=self.trail_distance_atr,
            )

        return None


class RSIMeanReversion(Strategy):
    """
    Buy oversold (RSI < 30) near support, sell overbought (RSI > 70) near resistance.

    On H1, RSI extremes are more meaningful (less noise), and the larger
    ATR-based targets better absorb spread costs.

    Entry:
      - RSI crosses below oversold / above overbought threshold
      - Price must be within 1.5 ATR of a recent swing low/high (20 bars)
    """

    name = "RSI_MeanReversion"
    timeframe = "H4"

    def __init__(
        self,
        rsi_period: int = 14,
        oversold: float = 30.0,
        overbought: float = 70.0,
        lookback: int = 20,
        sl_atr: float = 1.5,
        tp_atr: float = 2.5,
        session_filter: bool = True,
        session_start: int = 7,
        session_end: int = 17,
        volatility_filter: bool = True,
        atr_floor: float = 0.4,
        atr_ceil: float = 2.0,
        pair_params: dict[str, dict[str, float]] | None = None,
        trailing: bool = True,
        trail_activation_atr: float = 1.0,
        trail_distance_atr: float = 1.0,
        allowed_symbols: list[str] | None = None,
    ) -> None:
        self.rsi_period = rsi_period
        self.oversold = oversold
        self.overbought = overbought
        self.lookback = lookback
        self.sl_atr = sl_atr
        self.tp_atr = tp_atr
        self.session_filter = session_filter
        self.session_start = session_start
        self.session_end = session_end
        self.volatility_filter = volatility_filter
        self.atr_floor = atr_floor
        self.atr_ceil = atr_ceil
        self.pair_params = pair_params or {}
        self.trailing = trailing
        self.trail_activation_atr = trail_activation_atr
        self.trail_distance_atr = trail_distance_atr
        self.allowed_symbols = allowed_symbols

    def _sl_tp(self, symbol: str) -> tuple[float, float]:
        pp = self.pair_params.get(symbol, {})
        return pp.get("sl_atr", self.sl_atr), pp.get("tp_atr", self.tp_atr)

    def analyze(self, df: pd.DataFrame, symbol: str) -> Signal | None:
        if not self.should_trade(symbol):
            return None
        if len(df) < 210:
            return None

        now = df.index[-1]
        if self.session_filter:
            if not (self.session_start <= now.hour < self.session_end):
                return None

        df = df.copy()
        df["rsi"] = RSIIndicator(df["close"], window=self.rsi_period).rsi()
        df["atr"] = _atr(df, 14)

        cur = df.iloc[-1]
        prev = df.iloc[-2]
        atr_val = cur["atr"]
        price = cur["close"]

        if pd.isna(atr_val) or atr_val <= 0 or pd.isna(cur["rsi"]):
            return None

        if self.volatility_filter:
            atr_avg = df["atr"].rolling(100).mean().iloc[-1]
            if not pd.isna(atr_avg) and atr_avg > 0:
                ratio = atr_val / atr_avg
                if ratio < self.atr_floor or ratio > self.atr_ceil:
                    return None

        sl_mult, tp_mult = self._sl_tp(symbol)
        window = df.iloc[-self.lookback:]

        # BUY: RSI crosses into oversold, price near recent swing low
        if cur["rsi"] < self.oversold and prev["rsi"] >= self.oversold:
            swing_low = window["low"].min()
            if price - swing_low <= 1.5 * atr_val:
                sl = price - sl_mult * atr_val
                tp = price + tp_mult * atr_val
                return Signal(
                    symbol, Side.BUY, self.name, price, sl, tp,
                    f"RSI={cur['rsi']:.0f} oversold, near swing low {swing_low:.5f}",
                    atr=atr_val, trailing=self.trailing,
                    trail_activation_atr=self.trail_activation_atr,
                    trail_distance_atr=self.trail_distance_atr,
                )

        # SELL: RSI crosses into overbought, price near recent swing high
        if cur["rsi"] > self.overbought and prev["rsi"] <= self.overbought:
            swing_high = window["high"].max()
            if swing_high - price <= 1.5 * atr_val:
                sl = price + sl_mult * atr_val
                tp = price - tp_mult * atr_val
                return Signal(
                    symbol, Side.SELL, self.name, price, sl, tp,
                    f"RSI={cur['rsi']:.0f} overbought, near swing high {swing_high:.5f}",
                    atr=atr_val, trailing=self.trailing,
                    trail_activation_atr=self.trail_activation_atr,
                    trail_distance_atr=self.trail_distance_atr,
                )

        return None


class BollingerBreakout(Strategy):
    """
    Bollinger Band squeeze followed by breakout in the direction of the trend.

    On H1, squeezes are more reliable (represent multi-hour consolidation),
    and breakouts carry greater momentum with lower cost impact.

    Entry:
      - Bandwidth (upper - lower) / middle is below squeeze_threshold
      - Price closes beyond the upper or lower band
      - Direction must align with 200 EMA trend
    """

    name = "BB_Breakout"
    timeframe = "H4"

    def __init__(
        self,
        bb_period: int = 20,
        bb_std: float = 2.0,
        squeeze_threshold: float = 0.03,
        sl_atr: float = 1.5,
        tp_atr: float = 3.0,
        trend_ema: int = 200,
        session_filter: bool = True,
        session_start: int = 7,
        session_end: int = 17,
        pair_params: dict[str, dict[str, float]] | None = None,
        trailing: bool = True,
        trail_activation_atr: float = 1.0,
        trail_distance_atr: float = 1.0,
    ) -> None:
        self.bb_period = bb_period
        self.bb_std = bb_std
        self.squeeze_threshold = squeeze_threshold
        self.sl_atr = sl_atr
        self.tp_atr = tp_atr
        self.trend_ema = trend_ema
        self.session_filter = session_filter
        self.session_start = session_start
        self.session_end = session_end
        self.pair_params = pair_params or {}
        self.trailing = trailing
        self.trail_activation_atr = trail_activation_atr
        self.trail_distance_atr = trail_distance_atr

    def _sl_tp(self, symbol: str) -> tuple[float, float]:
        pp = self.pair_params.get(symbol, {})
        return pp.get("sl_atr", self.sl_atr), pp.get("tp_atr", self.tp_atr)

    def analyze(self, df: pd.DataFrame, symbol: str) -> Signal | None:
        if len(df) < 210:
            return None

        now = df.index[-1]
        if self.session_filter:
            if not (self.session_start <= now.hour < self.session_end):
                return None

        df = df.copy()
        bb = BollingerBands(df["close"], window=self.bb_period, window_dev=self.bb_std)
        df["bb_upper"] = bb.bollinger_hband()
        df["bb_lower"] = bb.bollinger_lband()
        df["bb_mid"] = bb.bollinger_mavg()
        df["bb_width"] = bb.bollinger_wband()
        df["atr"] = _atr(df, 14)
        df["ema_trend"] = EMAIndicator(df["close"], window=self.trend_ema).ema_indicator()

        cur = df.iloc[-1]
        price = cur["close"]
        atr_val = cur["atr"]

        if pd.isna(atr_val) or atr_val <= 0:
            return None
        if pd.isna(cur["bb_width"]) or pd.isna(cur["ema_trend"]):
            return None

        # Check for squeeze: bandwidth must have been below threshold recently
        recent_widths = df["bb_width"].iloc[-10:]
        was_squeezed = (recent_widths < self.squeeze_threshold).any()
        if not was_squeezed:
            return None

        sl_mult, tp_mult = self._sl_tp(symbol)

        # Bullish breakout: close above upper band + trend aligned
        if price > cur["bb_upper"] and price > cur["ema_trend"]:
            sl = price - sl_mult * atr_val
            tp = price + tp_mult * atr_val
            return Signal(
                symbol, Side.BUY, self.name, price, sl, tp,
                f"BB squeeze breakout UP, width={cur['bb_width']:.4f}",
                atr=atr_val, trailing=self.trailing,
                trail_activation_atr=self.trail_activation_atr,
                trail_distance_atr=self.trail_distance_atr,
            )

        # Bearish breakout: close below lower band + trend aligned
        if price < cur["bb_lower"] and price < cur["ema_trend"]:
            sl = price + sl_mult * atr_val
            tp = price - tp_mult * atr_val
            return Signal(
                symbol, Side.SELL, self.name, price, sl, tp,
                f"BB squeeze breakout DOWN, width={cur['bb_width']:.4f}",
                atr=atr_val, trailing=self.trailing,
                trail_activation_atr=self.trail_activation_atr,
                trail_distance_atr=self.trail_distance_atr,
            )

        return None


class MTFPullback(Strategy):
    """
    Multi-timeframe pullback: H4 trend direction + H1 pullback entry.

    H4 determines direction (EMA 8/21 alignment + price above/below EMA200).
    H1 determines entry: price pulls back to the 21-EMA, RSI in the 40-60
    neutral zone (not overextended), and the bar closes showing a reversal
    back in the trend direction.

    This gives H4-quality directional trades with H1-quality entry timing,
    resulting in tighter stops and better R:R.
    """

    name = "MTF_Pullback"
    timeframe = "H1"

    def __init__(
        self,
        h4_fast: int = 8,
        h4_slow: int = 21,
        h4_trend_ema: int = 200,
        h1_pullback_ema: int = 21,
        rsi_period: int = 14,
        rsi_low: float = 35.0,
        rsi_high: float = 65.0,
        pullback_atr_dist: float = 1.5,
        sl_atr: float = 1.5,
        tp_atr: float = 3.0,
        session_filter: bool = True,
        session_start: int = 7,
        session_end: int = 17,
        volatility_filter: bool = True,
        atr_floor: float = 0.4,
        atr_ceil: float = 2.5,
        trailing: bool = False,
        trail_activation_atr: float = 1.0,
        trail_distance_atr: float = 1.0,
        allowed_symbols: list[str] | None = None,
    ) -> None:
        self.h4_fast = h4_fast
        self.h4_slow = h4_slow
        self.h4_trend_ema = h4_trend_ema
        self.h1_pullback_ema = h1_pullback_ema
        self.rsi_period = rsi_period
        self.rsi_low = rsi_low
        self.rsi_high = rsi_high
        self.pullback_atr_dist = pullback_atr_dist
        self.sl_atr = sl_atr
        self.tp_atr = tp_atr
        self.session_filter = session_filter
        self.session_start = session_start
        self.session_end = session_end
        self.volatility_filter = volatility_filter
        self.atr_floor = atr_floor
        self.atr_ceil = atr_ceil
        self.trailing = trailing
        self.trail_activation_atr = trail_activation_atr
        self.trail_distance_atr = trail_distance_atr
        self.allowed_symbols = allowed_symbols
        self._h4_trend: dict[str, str] = {}

    def set_h4_trend(self, symbol: str, trend: str) -> None:
        """Set the H4 trend direction externally (called by runner/backtester).

        trend: "UP", "DOWN", or "NONE"
        """
        self._h4_trend[symbol] = trend

    def analyze(self, df: pd.DataFrame, symbol: str) -> Signal | None:
        if not self.should_trade(symbol):
            return None
        if len(df) < 210:
            return None

        trend = self._h4_trend.get(symbol, "NONE")
        if trend == "NONE":
            return None

        now = df.index[-1]
        if self.session_filter:
            if not (self.session_start <= now.hour < self.session_end):
                return None

        df = df.copy()
        df["ema_pb"] = EMAIndicator(df["close"], window=self.h1_pullback_ema).ema_indicator()
        df["rsi"] = RSIIndicator(df["close"], window=self.rsi_period).rsi()
        df["atr"] = _atr(df, 14)

        cur = df.iloc[-1]
        prev = df.iloc[-2]
        price = cur["close"]
        atr_val = cur["atr"]
        ema_pb = cur["ema_pb"]
        rsi_val = cur["rsi"]

        if pd.isna(atr_val) or atr_val <= 0 or pd.isna(ema_pb) or pd.isna(rsi_val):
            return None

        if self.volatility_filter:
            atr_avg = df["atr"].rolling(100).mean().iloc[-1]
            if not pd.isna(atr_avg) and atr_avg > 0:
                ratio = atr_val / atr_avg
                if ratio < self.atr_floor or ratio > self.atr_ceil:
                    return None

        dist_to_ema = abs(price - ema_pb)
        if dist_to_ema > self.pullback_atr_dist * atr_val:
            return None

        if not (self.rsi_low <= rsi_val <= self.rsi_high):
            return None

        if trend == "UP":
            if price > ema_pb and prev["close"] <= prev["ema_pb"]:
                sl = price - self.sl_atr * atr_val
                tp = price + self.tp_atr * atr_val
                return Signal(
                    symbol, Side.BUY, self.name, price, sl, tp,
                    f"H4 uptrend, H1 pullback bounce RSI={rsi_val:.0f}",
                    atr=atr_val, trailing=self.trailing,
                    trail_activation_atr=self.trail_activation_atr,
                    trail_distance_atr=self.trail_distance_atr,
                )

        if trend == "DOWN":
            if price < ema_pb and prev["close"] >= prev["ema_pb"]:
                sl = price + self.sl_atr * atr_val
                tp = price - self.tp_atr * atr_val
                return Signal(
                    symbol, Side.SELL, self.name, price, sl, tp,
                    f"H4 downtrend, H1 pullback bounce RSI={rsi_val:.0f}",
                    atr=atr_val, trailing=self.trailing,
                    trail_activation_atr=self.trail_activation_atr,
                    trail_distance_atr=self.trail_distance_atr,
                )

        return None


class SessionBreakout(Strategy):
    """
    Asian session range breakout at London open.

    Calculates the high/low of the Asian session (00:00-07:00 UTC),
    then enters on a breakout of that range at London open (07:00-09:00).

    Filters:
      - Asian range must be "tight" (below 1.2x recent average = coiled energy)
      - Direction confirmed by price closing beyond the range
      - SL at the opposite side of the Asian range
      - TP at 1.5-2x the range width
    """

    name = "Session_Breakout"
    timeframe = "H1"

    def __init__(
        self,
        asian_start: int = 0,
        asian_end: int = 7,
        entry_start: int = 7,
        entry_end: int = 9,
        range_tight_mult: float = 1.2,
        tp_range_mult: float = 1.5,
        sl_buffer_atr: float = 0.3,
        volatility_filter: bool = True,
        atr_floor: float = 0.3,
        atr_ceil: float = 2.5,
        trailing: bool = False,
        trail_activation_atr: float = 1.0,
        trail_distance_atr: float = 1.0,
        allowed_symbols: list[str] | None = None,
    ) -> None:
        self.asian_start = asian_start
        self.asian_end = asian_end
        self.entry_start = entry_start
        self.entry_end = entry_end
        self.range_tight_mult = range_tight_mult
        self.tp_range_mult = tp_range_mult
        self.sl_buffer_atr = sl_buffer_atr
        self.volatility_filter = volatility_filter
        self.atr_floor = atr_floor
        self.atr_ceil = atr_ceil
        self.trailing = trailing
        self.trail_activation_atr = trail_activation_atr
        self.trail_distance_atr = trail_distance_atr
        self.allowed_symbols = allowed_symbols

    def analyze(self, df: pd.DataFrame, symbol: str) -> Signal | None:
        if not self.should_trade(symbol):
            return None
        if len(df) < 210:
            return None

        now = df.index[-1]
        if not (self.entry_start <= now.hour < self.entry_end):
            return None

        df = df.copy()
        df["atr"] = _atr(df, 14)

        cur = df.iloc[-1]
        atr_val = cur["atr"]
        price = cur["close"]

        if pd.isna(atr_val) or atr_val <= 0:
            return None

        if self.volatility_filter:
            atr_avg = df["atr"].rolling(100).mean().iloc[-1]
            if not pd.isna(atr_avg) and atr_avg > 0:
                ratio = atr_val / atr_avg
                if ratio < self.atr_floor or ratio > self.atr_ceil:
                    return None

        today = now.normalize()
        asian_mask = (df.index >= today) & (df.index.hour >= self.asian_start) & (df.index.hour < self.asian_end)
        asian_bars = df.loc[asian_mask]

        if len(asian_bars) < 3:
            return None

        asian_high = asian_bars["high"].max()
        asian_low = asian_bars["low"].min()
        asian_range = asian_high - asian_low

        if asian_range <= 0:
            return None

        lookback_days = 20
        avg_ranges = []
        for d in range(1, lookback_days + 1):
            day = today - pd.Timedelta(days=d)
            day_mask = (df.index >= day) & (df.index < day + pd.Timedelta(days=1))
            day_asian = df.loc[day_mask & (df.index.hour >= self.asian_start) & (df.index.hour < self.asian_end)]
            if len(day_asian) >= 3:
                avg_ranges.append(day_asian["high"].max() - day_asian["low"].min())

        if not avg_ranges:
            return None

        avg_range = sum(avg_ranges) / len(avg_ranges)
        if asian_range > self.range_tight_mult * avg_range:
            return None

        sl_buffer = self.sl_buffer_atr * atr_val

        if price > asian_high:
            sl = asian_low - sl_buffer
            tp = price + self.tp_range_mult * asian_range
            return Signal(
                symbol, Side.BUY, self.name, price, sl, tp,
                f"Asian breakout UP, range={asian_range:.5f}",
                atr=atr_val, trailing=self.trailing,
                trail_activation_atr=self.trail_activation_atr,
                trail_distance_atr=self.trail_distance_atr,
            )

        if price < asian_low:
            sl = asian_high + sl_buffer
            tp = price - self.tp_range_mult * asian_range
            return Signal(
                symbol, Side.SELL, self.name, price, sl, tp,
                f"Asian breakout DOWN, range={asian_range:.5f}",
                atr=atr_val, trailing=self.trailing,
                trail_activation_atr=self.trail_activation_atr,
                trail_distance_atr=self.trail_distance_atr,
            )

        return None


from forextrader.strategies_oxford import DeltaER  # noqa: E402  (late import to avoid cycle)


ALL_STRATEGIES: list[Strategy] = [
    # ===================================================================
    # VERIFIED PROFITABLE — bootstrap 90% CI floor >= 1.0, 2000 resamples
    # All figures are OOS (walk-forward holdout, not in-sample).
    # Removed: EURUSD EMA (floor 0.66), USDJPY EMA (floor 0.83, redundant),
    #          USDCAD EMA (floor 0.99, unverified), XAUUSD EMA (floor 0.13,
    #          net-losing), USDJPY MTF (floor 0.55, net-losing),
    #          GBPUSD EMA (floor 0.50, no robust combo in 800-combo grid).
    # ===================================================================

    # Retired 2026-04-14 (Phase 3 deep-n validation):
    # EMA NZDUSD: 22yr Dukascopy K=5 fold, pooled_n=103, floor 1.08 -> 0.49 (net losing)
    # RSI USDJPY: pooled_n=113, floor 2.40 -> 0.71 (3/5 folds lose, original PF was thin-n noise)
    # RSI AUDUSD: pooled_n=163, floor 1.08 -> 0.45 (strong negative expectancy)
    # See data/bootstrap_pf_deep.json. Original thin-n floors were sample artifacts.
    # Bootstrap verified: OOS PF=2.11, floor=1.29, n=66 — most statistically robust
    MTFPullback(
        rsi_low=25.0,
        rsi_high=60.0,
        pullback_atr_dist=1.0,
        sl_atr=1.5,
        tp_atr=4.0,
        trailing=False,
        allowed_symbols=["XAUUSD"],
    ),
    # Oxford DELTA20 Kaufman ER regime. Bootstrap: floor=1.03, n=281, pnl=+16471p,
    # WR=35.6%, drift vs sweep=-18.6% (costs survive). Overlap with XAUUSD
    # MTF_Pullback entries: 6.8% within +-2 bars — genuinely diversified edge.
    DeltaER(
        er_w=10,
        er_high=0.30,
        er_low=0.10,
        sl_atr=1.5,
        tp_atr=3.0,
        allowed_symbols=["XAUUSD"],
    ),
    # Crypto — not yet bootstrap verified (separate data path). OOS PF=1.78, n=41
    # Tighter SL (0.75 ATR), moderate TP (3.0 ATR ~$6.7k), 24/7
    RSIMeanReversion(
        oversold=30.0,
        overbought=70.0,
        sl_atr=0.75,
        tp_atr=3.0,
        session_filter=False,
        volatility_filter=True,
        atr_floor=0.5,
        atr_ceil=3.0,
        trailing=False,
        allowed_symbols=["BTCUSD"],
    ),
    # ETHUSD EMA — OOS PF=1.16, optimizer couldn't improve. Keep for crypto exposure.
    EMACrossover(
        fast=5, slow=21,
        sl_atr=2.5,
        tp_atr=6.0,
        trailing=False,
        session_filter=False,
        volatility_filter=True,
        atr_floor=0.3,
        atr_ceil=3.0,
        allowed_symbols=["ETHUSD"],
    ),
    # Deep grid optimized: SOLUSD MTFPullback OOS PF=1.31, 66 trades
    # Runs on Binance Futures (SOL/USDT:USDT); 24/7 so no session filter
    MTFPullback(
        h4_fast=8,
        h4_slow=21,
        rsi_low=30.0,
        rsi_high=65.0,
        pullback_atr_dist=2.0,
        sl_atr=0.75,
        tp_atr=4.0,
        session_filter=False,
        trailing=False,
        allowed_symbols=["SOLUSD"],
    ),
]


# Capital-gating registry. Only strategies that have passed the corrected
# bootstrap framework (post commit 7846b41) with n>=30 and 90% CI floor >=1.0
# are allocated capital. Unverified strategies remain in ALL_STRATEGIES so
# their signals are still computed and logged, but capital_weight=0.0 means
# the runner records the signal and skips order submission.
#
# When re-bootstrapping a crypto strategy passes the bar, flip its entry here
# to (True, 1.0). When a new strategy is added, require verification before
# capital allocation.
_VERIFIED_ALLOCATIONS: dict[tuple[str, str], tuple[bool, float]] = {
    ("MTFPullback", "XAUUSD"): (True, 1.0),   # Dukascopy K=5 floor 1.29, n=66
    ("DeltaER", "XAUUSD"):     (True, 1.0),   # Dukascopy K=5 floor 1.03, n=281
    # ("RSIMeanReversion", "BTCUSD"): unverified — claimed PF 1.78 (pre-fix)
    # ("EMACrossover", "ETHUSD"):     unverified — claimed PF 1.16 (pre-fix)
    # ("MTFPullback", "SOLUSD"):      unverified — claimed PF 1.31 (pre-fix)
}

# Kelly sizing inputs per verified (Strategy, Symbol). Floor PF is the
# 90% lower CI from bootstrap_pf_deep.py K=5 walk-forward. avg_win_pips
# and avg_loss_pips come from the full-sample backtest used to derive
# the floor (both positive, cost-deducted).
_KELLY_INPUTS: dict[tuple[str, str], tuple[float, float, float]] = {
    ("MTFPullback", "XAUUSD"): (1.29, 151.95, 62.26),
    ("DeltaER", "XAUUSD"):     (1.03, 135.54, 70.42),
}

for _strat in ALL_STRATEGIES:
    _sym = (_strat.allowed_symbols or ["_"])[0]
    _v, _w = _VERIFIED_ALLOCATIONS.get((_strat.__class__.__name__, _sym), (False, 0.0))
    _strat.verified = _v
    _strat.capital_weight = _w
    _kinputs = _KELLY_INPUTS.get((_strat.__class__.__name__, _sym))
    if _kinputs is not None:
        _strat.kelly_floor_pf, _strat.avg_win_pips, _strat.avg_loss_pips = _kinputs


def _atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Average True Range."""
    high_low = df["high"] - df["low"]
    high_close = (df["high"] - df["close"].shift()).abs()
    low_close = (df["low"] - df["close"].shift()).abs()
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    return tr.rolling(window=period).mean()
