"""Market regime detection using ADX, ATR, realized-vol percentile, and EMA slope.

Two regime granularities:

- **Legacy 4-regime taxonomy** (`Regime`): TRENDING_UP / TRENDING_DOWN / RANGING /
  VOLATILE. Used by the runtime supervisor pipeline and the strategy-compatibility
  matrix. `detect()` / `detect_from_precomputed()` still return these.

- **Extended 6-regime taxonomy** (`RegimeExt`): trending ±direction × {high-vol,
  low-vol}, ranging, volatile. Used for regime-segmented backtesting where we
  want to ask "does this strategy have edge only in low-vol trends?" without
  diluting n too much.

`tag_series(df)` is a vectorized classifier that returns one `RegimeExt` per bar
across a whole OHLC frame. Live parity: `tag_series(df).iloc[-1]` reduced to its
legacy-4 alias equals `detect(df)` on the same frame.
"""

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


class RegimeExt(str, Enum):
    """Extended 6-regime taxonomy for regime-segmented bootstraps."""

    TRENDING_UP_HIGHVOL = "TRENDING_UP_HIGHVOL"
    TRENDING_UP_LOWVOL = "TRENDING_UP_LOWVOL"
    TRENDING_DOWN_HIGHVOL = "TRENDING_DOWN_HIGHVOL"
    TRENDING_DOWN_LOWVOL = "TRENDING_DOWN_LOWVOL"
    RANGING = "RANGING"
    VOLATILE = "VOLATILE"


# Collapse extended -> legacy for back-compat with _STRATEGY_REGIME_COMPAT.
_EXT_TO_LEGACY: dict[RegimeExt, Regime] = {
    RegimeExt.TRENDING_UP_HIGHVOL: Regime.TRENDING_UP,
    RegimeExt.TRENDING_UP_LOWVOL: Regime.TRENDING_UP,
    RegimeExt.TRENDING_DOWN_HIGHVOL: Regime.TRENDING_DOWN,
    RegimeExt.TRENDING_DOWN_LOWVOL: Regime.TRENDING_DOWN,
    RegimeExt.RANGING: Regime.RANGING,
    RegimeExt.VOLATILE: Regime.VOLATILE,
}


def ext_to_legacy(r: RegimeExt) -> Regime:
    return _EXT_TO_LEGACY[r]


# Top-third realized-vol percentile is "high vol". Threshold pulled out for testing.
HIGH_VOL_PERCENTILE = 0.67


# Strategy compatibility matrix
# EMA_Crossover: only trade in trending markets
# RSI_MeanReversion: trade in ranging + trending, skip only VOLATILE (news spikes)
_STRATEGY_REGIME_COMPAT: dict[str, set[Regime]] = {
    "EMA_Crossover": {Regime.TRENDING_UP, Regime.TRENDING_DOWN},
    "RSI_MeanReversion": {Regime.RANGING, Regime.TRENDING_UP, Regime.TRENDING_DOWN},
    "MTF_Pullback": {Regime.TRENDING_UP, Regime.TRENDING_DOWN},
    "Session_Breakout": {Regime.RANGING, Regime.TRENDING_UP, Regime.TRENDING_DOWN},
}


def realized_vol_percentile(
    df: pd.DataFrame,
    ret_window: int = 20,
    percentile_window: int = 500,
) -> pd.Series:
    """Rolling stdev of log returns, percentile-ranked over a trailing window.

    Output is in [0, 1]: 1.0 means current realized vol is at the top of its
    trailing `percentile_window` distribution. NaN until both windows warm up.

    Implementation note: `sigma.rolling(W).rank(pct=True)` materializes O(N*W)
    and blows OpenBLAS on 130k+ bar series. We use a numpy stride-trick
    expansion that stays well under memory limits by processing in one pass.
    """
    log_ret = np.log(df["close"] / df["close"].shift(1))
    sigma = log_ret.rolling(ret_window).std()
    vals = sigma.values

    n = len(vals)
    out = np.full(n, np.nan, dtype=np.float64)
    W = percentile_window
    if n < W:
        return pd.Series(out, index=df.index)

    # Stride-trick view: shape (n - W + 1, W) without copying.
    from numpy.lib.stride_tricks import sliding_window_view
    windows = sliding_window_view(vals, W)  # (n-W+1, W)
    # For each row, rank of last element: (count of values <= last) / W.
    last = windows[:, -1:]
    # Handle NaN in trailing windows: count non-NaN below-or-equal.
    # Use boolean sum; NaN comparisons are False which is what we want.
    leq = (windows <= last).sum(axis=1).astype(np.float64)
    # Percentile = (leq / W) ∈ (0, 1]
    pct = leq / W
    # Where the current sigma is NaN (e.g. first ret_window bars), emit NaN.
    nan_mask = np.isnan(vals[W - 1 :])
    pct[nan_mask] = np.nan
    out[W - 1 :] = pct
    return pd.Series(out, index=df.index)


def ema_slope(
    df: pd.DataFrame,
    period: int = 200,
    lookback: int = 20,
) -> pd.Series:
    """(EMA_now - EMA_lookback_bars_ago) / ATR, in ATR-units per bar.

    Positive = uptrend, negative = downtrend, near-zero = flat. ATR-normalized
    so the magnitude is comparable across symbols.
    """
    from ta.trend import EMAIndicator

    ema = EMAIndicator(df["close"], window=period).ema_indicator()
    delta = ema - ema.shift(lookback)

    # Simple ATR-14 (independent of _adx's ewm-based ATR — fine for normalization).
    high_low = df["high"] - df["low"]
    high_close = (df["high"] - df["close"].shift()).abs()
    low_close = (df["low"] - df["close"].shift()).abs()
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    atr14 = tr.rolling(14).mean()

    slope = delta / (atr14 * lookback)
    return slope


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

    def tag_series(
        self,
        df: pd.DataFrame,
        vol_ret_window: int = 20,
        vol_percentile_window: int = 500,
        slope_lookback: int = 20,
        high_vol_threshold: float = HIGH_VOL_PERCENTILE,
    ) -> pd.Series:
        """Vectorized regime classification: one `RegimeExt` per bar.

        Logic mirrors `detect_from_precomputed` for the legacy axes (VOLATILE →
        TRENDING → RANGING fallback) and layers high-vs-low vol on top via
        realized-vol-percentile.

        Bars where indicators have not warmed up are tagged RANGING
        (matches `detect`'s fallback behavior on short frames).
        """
        from ta.trend import EMAIndicator

        adx = _adx(df, self._adx_period)
        ema = EMAIndicator(df["close"], window=self._ema_period).ema_indicator()

        high_low = df["high"] - df["low"]
        high_close = (df["high"] - df["close"].shift()).abs()
        low_close = (df["low"] - df["close"].shift()).abs()
        tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
        atr = tr.rolling(14).mean()
        atr_avg = atr.rolling(self._atr_avg_window).mean()

        vol_pct = realized_vol_percentile(df, vol_ret_window, vol_percentile_window)

        price = df["close"]
        n = len(df)
        tags = np.array([RegimeExt.RANGING] * n, dtype=object)

        # Core masks (vectorized — avoid row-wise loops for ~130k-bar series).
        valid = (
            adx.notna() & ema.notna() & atr.notna() & atr_avg.notna() & (atr_avg > 0)
        )
        volatile = valid & ((atr / atr_avg) > self._atr_volatile)
        # Trending requires ADX >= trend_threshold; middle ground (adx_range
        # <= adx < adx_trend) also maps to directional trending per detect().
        directional = valid & (~volatile) & (adx >= self._adx_range)
        up = directional & (price > ema)
        down = directional & (price <= ema)

        # High-vol mask — where vol_pct is NaN (warm-up), default to low-vol.
        hv = vol_pct.fillna(0.0) >= high_vol_threshold

        tags[volatile.values] = RegimeExt.VOLATILE
        tags[(up & hv).values] = RegimeExt.TRENDING_UP_HIGHVOL
        tags[(up & ~hv).values] = RegimeExt.TRENDING_UP_LOWVOL
        tags[(down & hv).values] = RegimeExt.TRENDING_DOWN_HIGHVOL
        tags[(down & ~hv).values] = RegimeExt.TRENDING_DOWN_LOWVOL
        # RANGING remains where valid & ~volatile & adx < adx_range, and for all
        # warm-up rows (already the default).
        ranging = valid & (~volatile) & (adx < self._adx_range)
        tags[ranging.values] = RegimeExt.RANGING

        return pd.Series(tags, index=df.index, name="regime")
