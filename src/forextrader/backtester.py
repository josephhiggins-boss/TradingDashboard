"""Walk-forward backtester with trailing stop support and out-of-sample validation."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

import numpy as np
from ta.momentum import RSIIndicator
from ta.trend import EMAIndicator
from ta.volatility import BollingerBands

from forextrader.instruments import get_pip_size, get_total_cost_pips
from forextrader.regime import Regime, RegimeDetector
from forextrader.strategies import (
    Signal, Side, Strategy, ALL_STRATEGIES,
    EMACrossover, RSIMeanReversion, BollingerBreakout,
    MTFPullback, SessionBreakout,
)
from forextrader.strategies_oxford import AlphaFractal, DeltaER
from forextrader.oxford_signals import (
    compute_alpha20_signals, compute_delta20_signals,
)

_regime_detector = RegimeDetector()

log = logging.getLogger(__name__)


@dataclass
class TradeResult:
    entry_time: pd.Timestamp
    exit_time: pd.Timestamp
    symbol: str
    side: Side
    entry_price: float
    exit_price: float
    sl: float
    tp: float
    pnl_pips: float
    reason: str
    trailing_used: bool = False


@dataclass
class BacktestReport:
    strategy: str
    symbol: str
    timeframe: str
    total_trades: int = 0
    wins: int = 0
    losses: int = 0
    total_pnl_pips: float = 0.0
    max_drawdown_pips: float = 0.0
    gross_win_pips: float = 0.0
    gross_loss_pips: float = 0.0
    trades: list[TradeResult] = field(default_factory=list)

    @property
    def win_rate(self) -> float:
        return (self.wins / self.total_trades * 100) if self.total_trades else 0.0

    @property
    def avg_pnl(self) -> float:
        return (self.total_pnl_pips / self.total_trades) if self.total_trades else 0.0

    @property
    def profit_factor(self) -> float:
        if self.gross_loss_pips == 0:
            return float("inf") if self.gross_win_pips > 0 else 0.0
        return self.gross_win_pips / self.gross_loss_pips

    def summary(self) -> str:
        return (
            f"Strategy: {self.strategy} | {self.symbol} {self.timeframe}\n"
            f"  Trades: {self.total_trades} | Wins: {self.wins} | Losses: {self.losses}\n"
            f"  Win rate: {self.win_rate:.1f}%\n"
            f"  Total PnL: {self.total_pnl_pips:.1f} pips\n"
            f"  Avg PnL/trade: {self.avg_pnl:.1f} pips\n"
            f"  Profit factor: {self.profit_factor:.2f}\n"
            f"  Max drawdown: {self.max_drawdown_pips:.1f} pips"
        )


def _precompute(df: pd.DataFrame) -> pd.DataFrame:
    """Compute all indicators once on the full DataFrame for fast backtesting."""
    d = df.copy()
    d["ema8"] = EMAIndicator(d["close"], window=8).ema_indicator()
    d["ema21"] = EMAIndicator(d["close"], window=21).ema_indicator()
    d["ema200"] = EMAIndicator(d["close"], window=200).ema_indicator()
    d["rsi"] = RSIIndicator(d["close"], window=14).rsi()

    high_low = d["high"] - d["low"]
    high_close = (d["high"] - d["close"].shift()).abs()
    low_close = (d["low"] - d["close"].shift()).abs()
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    d["atr"] = tr.rolling(window=14).mean()
    d["atr_avg"] = d["atr"].rolling(100).mean()

    bb = BollingerBands(d["close"], window=20, window_dev=2.0)
    d["bb_upper"] = bb.bollinger_hband()
    d["bb_lower"] = bb.bollinger_lband()
    d["bb_mid"] = bb.bollinger_mavg()
    d["bb_width"] = bb.bollinger_wband()

    d["swing_low_20"] = d["low"].rolling(20).min()
    d["swing_high_20"] = d["high"].rolling(20).max()

    # ADX for regime detection
    from forextrader.regime import _adx
    d["adx"] = _adx(d, period=14)

    return d


def _scan_signals(
    df: pd.DataFrame,
    strategy: Strategy,
    symbol: str,
) -> list[tuple[int, Signal]]:
    """
    Scan precomputed DataFrame for all signals from a given strategy.
    Returns list of (bar_index, Signal) without recomputing indicators.
    """
    if not strategy.should_trade(symbol):
        return []

    n = len(df)
    close = df["close"].values
    high = df["high"].values
    low = df["low"].values
    rsi = df["rsi"].values
    atr = df["atr"].values
    atr_avg = df["atr_avg"].values
    hours = df.index.hour.values
    adx = df["adx"].values
    ema200_arr = df["ema200"].values

    signals: list[tuple[int, Signal]] = []
    start = 201

    if isinstance(strategy, EMACrossover):
        ema_f = df["ema8"].values
        ema_s = df["ema21"].values
        ema_t = df["ema200"].values

        pp = strategy.pair_params.get(symbol, {})
        sl_mult = pp.get("sl_atr", strategy.sl_atr)
        tp_mult = pp.get("tp_atr", strategy.tp_atr)

        for i in range(start, n):
            if np.isnan(ema_f[i]) or np.isnan(ema_s[i]) or np.isnan(rsi[i]) or np.isnan(atr[i]):
                continue
            if strategy.session_filter and not (strategy.session_start <= hours[i] < strategy.session_end):
                continue
            if strategy.volatility_filter and not np.isnan(atr_avg[i]) and atr_avg[i] > 0:
                ratio = atr[i] / atr_avg[i]
                if ratio < strategy.atr_floor or ratio > strategy.atr_ceil:
                    continue

            regime = _regime_detector.detect_from_precomputed(
                adx[i], atr[i], atr_avg[i], close[i], ema200_arr[i],
            )
            if not _regime_detector.is_compatible(strategy.name, regime):
                continue

            buy_cross = ema_f[i-1] <= ema_s[i-1] and ema_f[i] > ema_s[i]
            sell_cross = ema_f[i-1] >= ema_s[i-1] and ema_f[i] < ema_s[i]
            if not buy_cross and not sell_cross:
                continue

            if strategy.trend_filter and not np.isnan(ema_t[i]):
                if buy_cross and close[i] < ema_t[i]:
                    continue
                if sell_cross and close[i] > ema_t[i]:
                    continue

            if buy_cross and rsi[i] < 70:
                signals.append((i, Signal(
                    symbol, Side.BUY, strategy.name, close[i],
                    close[i] - sl_mult * atr[i], close[i] + tp_mult * atr[i],
                    f"EMA cross bull RSI={rsi[i]:.0f}",
                    atr=atr[i], trailing=strategy.trailing,
                    trail_activation_atr=strategy.trail_activation_atr,
                    trail_distance_atr=strategy.trail_distance_atr,
                )))
            elif sell_cross and rsi[i] > 30:
                signals.append((i, Signal(
                    symbol, Side.SELL, strategy.name, close[i],
                    close[i] + sl_mult * atr[i], close[i] - tp_mult * atr[i],
                    f"EMA cross bear RSI={rsi[i]:.0f}",
                    atr=atr[i], trailing=strategy.trailing,
                    trail_activation_atr=strategy.trail_activation_atr,
                    trail_distance_atr=strategy.trail_distance_atr,
                )))

    elif isinstance(strategy, RSIMeanReversion):
        pp = strategy.pair_params.get(symbol, {})
        sl_mult = pp.get("sl_atr", strategy.sl_atr)
        tp_mult = pp.get("tp_atr", strategy.tp_atr)
        swing_low = df["swing_low_20"].values
        swing_high = df["swing_high_20"].values

        for i in range(start, n):
            if np.isnan(rsi[i]) or np.isnan(atr[i]) or atr[i] <= 0:
                continue
            if strategy.session_filter and not (strategy.session_start <= hours[i] < strategy.session_end):
                continue
            if strategy.volatility_filter and not np.isnan(atr_avg[i]) and atr_avg[i] > 0:
                ratio = atr[i] / atr_avg[i]
                if ratio < strategy.atr_floor or ratio > strategy.atr_ceil:
                    continue

            regime = _regime_detector.detect_from_precomputed(
                adx[i], atr[i], atr_avg[i], close[i], ema200_arr[i],
            )
            if not _regime_detector.is_compatible(strategy.name, regime):
                continue

            # Buy: RSI crosses below oversold + near swing low
            if rsi[i] < strategy.oversold and rsi[i-1] >= strategy.oversold:
                if not np.isnan(swing_low[i]) and close[i] - swing_low[i] <= 1.5 * atr[i]:
                    signals.append((i, Signal(
                        symbol, Side.BUY, strategy.name, close[i],
                        close[i] - sl_mult * atr[i], close[i] + tp_mult * atr[i],
                        f"RSI={rsi[i]:.0f} oversold",
                        atr=atr[i], trailing=strategy.trailing,
                        trail_activation_atr=strategy.trail_activation_atr,
                        trail_distance_atr=strategy.trail_distance_atr,
                    )))

            # Sell: RSI crosses above overbought + near swing high
            if rsi[i] > strategy.overbought and rsi[i-1] <= strategy.overbought:
                if not np.isnan(swing_high[i]) and swing_high[i] - close[i] <= 1.5 * atr[i]:
                    signals.append((i, Signal(
                        symbol, Side.SELL, strategy.name, close[i],
                        close[i] + sl_mult * atr[i], close[i] - tp_mult * atr[i],
                        f"RSI={rsi[i]:.0f} overbought",
                        atr=atr[i], trailing=strategy.trailing,
                        trail_activation_atr=strategy.trail_activation_atr,
                        trail_distance_atr=strategy.trail_distance_atr,
                    )))

    elif isinstance(strategy, BollingerBreakout):
        pp = strategy.pair_params.get(symbol, {})
        sl_mult = pp.get("sl_atr", strategy.sl_atr)
        tp_mult = pp.get("tp_atr", strategy.tp_atr)
        bb_upper = df["bb_upper"].values
        bb_lower = df["bb_lower"].values
        bb_width = df["bb_width"].values
        ema_t = df["ema200"].values

        for i in range(start, n):
            if np.isnan(atr[i]) or atr[i] <= 0 or np.isnan(bb_width[i]) or np.isnan(ema_t[i]):
                continue
            if strategy.session_filter and not (strategy.session_start <= hours[i] < strategy.session_end):
                continue

            regime = _regime_detector.detect_from_precomputed(
                adx[i], atr[i], atr_avg[i], close[i], ema200_arr[i],
            )
            if not _regime_detector.is_compatible(strategy.name, regime):
                continue

            # Check squeeze in last 10 bars
            was_squeezed = False
            for j in range(max(0, i-9), i+1):
                if not np.isnan(bb_width[j]) and bb_width[j] < strategy.squeeze_threshold:
                    was_squeezed = True
                    break
            if not was_squeezed:
                continue

            if close[i] > bb_upper[i] and close[i] > ema_t[i]:
                signals.append((i, Signal(
                    symbol, Side.BUY, strategy.name, close[i],
                    close[i] - sl_mult * atr[i], close[i] + tp_mult * atr[i],
                    f"BB breakout UP width={bb_width[i]:.4f}",
                    atr=atr[i], trailing=strategy.trailing,
                    trail_activation_atr=strategy.trail_activation_atr,
                    trail_distance_atr=strategy.trail_distance_atr,
                )))
            elif close[i] < bb_lower[i] and close[i] < ema_t[i]:
                signals.append((i, Signal(
                    symbol, Side.SELL, strategy.name, close[i],
                    close[i] + sl_mult * atr[i], close[i] - tp_mult * atr[i],
                    f"BB breakout DOWN width={bb_width[i]:.4f}",
                    atr=atr[i], trailing=strategy.trailing,
                    trail_activation_atr=strategy.trail_activation_atr,
                    trail_distance_atr=strategy.trail_distance_atr,
                )))

    elif isinstance(strategy, MTFPullback):
        ema_pb = df["ema21"].values
        h4_trend_arr = getattr(df, '_h4_trend', None)
        if h4_trend_arr is None and hasattr(df, 'attrs'):
            h4_trend_arr = df.attrs.get('h4_trend')
        if h4_trend_arr is None:
            return signals

        for i in range(start, n):
            if np.isnan(rsi[i]) or np.isnan(atr[i]) or atr[i] <= 0 or np.isnan(ema_pb[i]):
                continue
            if strategy.session_filter and not (strategy.session_start <= hours[i] < strategy.session_end):
                continue
            if strategy.volatility_filter and not np.isnan(atr_avg[i]) and atr_avg[i] > 0:
                ratio = atr[i] / atr_avg[i]
                if ratio < strategy.atr_floor or ratio > strategy.atr_ceil:
                    continue

            regime = _regime_detector.detect_from_precomputed(
                adx[i], atr[i], atr_avg[i], close[i], ema200_arr[i],
            )
            if not _regime_detector.is_compatible(strategy.name, regime):
                continue

            trend = h4_trend_arr[i] if i < len(h4_trend_arr) else 0
            if trend == 0:
                continue

            dist_to_ema = abs(close[i] - ema_pb[i])
            if dist_to_ema > strategy.pullback_atr_dist * atr[i]:
                continue
            if not (strategy.rsi_low <= rsi[i] <= strategy.rsi_high):
                continue

            if trend == 1 and close[i] > ema_pb[i] and close[i-1] <= ema_pb[i-1]:
                signals.append((i, Signal(
                    symbol, Side.BUY, strategy.name, close[i],
                    close[i] - strategy.sl_atr * atr[i],
                    close[i] + strategy.tp_atr * atr[i],
                    f"H4 up, H1 pullback RSI={rsi[i]:.0f}",
                    atr=atr[i], trailing=strategy.trailing,
                    trail_activation_atr=strategy.trail_activation_atr,
                    trail_distance_atr=strategy.trail_distance_atr,
                )))
            elif trend == -1 and close[i] < ema_pb[i] and close[i-1] >= ema_pb[i-1]:
                signals.append((i, Signal(
                    symbol, Side.SELL, strategy.name, close[i],
                    close[i] + strategy.sl_atr * atr[i],
                    close[i] - strategy.tp_atr * atr[i],
                    f"H4 down, H1 pullback RSI={rsi[i]:.0f}",
                    atr=atr[i], trailing=strategy.trailing,
                    trail_activation_atr=strategy.trail_activation_atr,
                    trail_distance_atr=strategy.trail_distance_atr,
                )))

    elif isinstance(strategy, SessionBreakout):
        timestamps = df.index
        for i in range(start, n):
            if np.isnan(atr[i]) or atr[i] <= 0:
                continue
            ts = timestamps[i]
            if not (strategy.entry_start <= ts.hour < strategy.entry_end):
                continue
            if strategy.volatility_filter and not np.isnan(atr_avg[i]) and atr_avg[i] > 0:
                ratio = atr[i] / atr_avg[i]
                if ratio < strategy.atr_floor or ratio > strategy.atr_ceil:
                    continue

            regime = _regime_detector.detect_from_precomputed(
                adx[i], atr[i], atr_avg[i], close[i], ema200_arr[i],
            )
            if not _regime_detector.is_compatible(strategy.name, regime):
                continue

            today = ts.normalize()
            asian_high = -np.inf
            asian_low = np.inf
            asian_count = 0
            for j in range(max(0, i - 12), i):
                jts = timestamps[j]
                if jts >= today and strategy.asian_start <= jts.hour < strategy.asian_end:
                    asian_high = max(asian_high, high[j])
                    asian_low = min(asian_low, low[j])
                    asian_count += 1

            if asian_count < 3 or asian_high <= asian_low:
                continue

            asian_range = asian_high - asian_low

            avg_ranges: list[float] = []
            lookback_bars = min(i, 20 * 24)
            for j in range(max(0, i - lookback_bars), i):
                jts = timestamps[j]
                if jts.hour == strategy.asian_end - 1:
                    day_start = jts.normalize()
                    dh, dl, dc = -np.inf, np.inf, 0
                    for k in range(max(0, j - 12), j + 1):
                        kts = timestamps[k]
                        if kts >= day_start and strategy.asian_start <= kts.hour < strategy.asian_end:
                            dh = max(dh, high[k])
                            dl = min(dl, low[k])
                            dc += 1
                    if dc >= 3 and dh > dl:
                        avg_ranges.append(dh - dl)

            if not avg_ranges:
                continue
            avg_range = sum(avg_ranges) / len(avg_ranges)
            if asian_range > strategy.range_tight_mult * avg_range:
                continue

            sl_buffer = strategy.sl_buffer_atr * atr[i]

            if close[i] > asian_high:
                sl = asian_low - sl_buffer
                tp = close[i] + strategy.tp_range_mult * asian_range
                signals.append((i, Signal(
                    symbol, Side.BUY, strategy.name, close[i], sl, tp,
                    f"Asian breakout UP range={asian_range:.5f}",
                    atr=atr[i], trailing=strategy.trailing,
                    trail_activation_atr=strategy.trail_activation_atr,
                    trail_distance_atr=strategy.trail_distance_atr,
                )))
            elif close[i] < asian_low:
                sl = asian_high + sl_buffer
                tp = close[i] - strategy.tp_range_mult * asian_range
                signals.append((i, Signal(
                    symbol, Side.SELL, strategy.name, close[i], sl, tp,
                    f"Asian breakout DOWN range={asian_range:.5f}",
                    atr=atr[i], trailing=strategy.trailing,
                    trail_activation_atr=strategy.trail_activation_atr,
                    trail_distance_atr=strategy.trail_distance_atr,
                )))

    elif isinstance(strategy, AlphaFractal):
        base = df.copy()
        base["ATR14"] = base["atr"]
        base["ATR_med"] = base["ATR14"].rolling(strategy.adapt_w).median()
        sig_df = compute_alpha20_signals(base, base_n=strategy.base_n, adapt_w=strategy.adapt_w)
        sig_arr = sig_df["alpha_signal"].values
        sl_m, tp_m = strategy.sl_atr, strategy.tp_atr

        for i in range(start, n):
            if np.isnan(atr[i]) or atr[i] <= 0:
                continue
            cur_s = sig_arr[i]
            prev_s = sig_arr[i - 1]
            if cur_s == "HOLD" or prev_s != "HOLD":
                continue
            price = close[i]
            if cur_s == "BUY":
                signals.append((i, Signal(
                    symbol, Side.BUY, strategy.name, price,
                    price - sl_m * atr[i], price + tp_m * atr[i],
                    f"ALPHA20 break UP base_n={strategy.base_n}",
                    atr=atr[i], trailing=False,
                )))
            elif cur_s == "SELL":
                signals.append((i, Signal(
                    symbol, Side.SELL, strategy.name, price,
                    price + sl_m * atr[i], price - tp_m * atr[i],
                    f"ALPHA20 break DOWN base_n={strategy.base_n}",
                    atr=atr[i], trailing=False,
                )))

    elif isinstance(strategy, DeltaER):
        base = df.copy()
        base["ATR14"] = base["atr"]
        sig_df = compute_delta20_signals(
            base, er_w=strategy.er_w, er_high=strategy.er_high,
            er_low=strategy.er_low, mr_w=strategy.mr_w,
        )
        sig_arr = sig_df["delta_signal"].values
        er_arr = sig_df["ER"].values
        sl_m, tp_m = strategy.sl_atr, strategy.tp_atr

        for i in range(start, n):
            if np.isnan(atr[i]) or atr[i] <= 0:
                continue
            cur_s = sig_arr[i]
            prev_s = sig_arr[i - 1]
            if cur_s == "HOLD" or prev_s != "HOLD":
                continue
            price = close[i]
            er_v = er_arr[i] if i < len(er_arr) else float("nan")
            er_label = f"{er_v:.2f}" if np.isfinite(er_v) else "na"
            if cur_s == "BUY":
                signals.append((i, Signal(
                    symbol, Side.BUY, strategy.name, price,
                    price - sl_m * atr[i], price + tp_m * atr[i],
                    f"DELTA20 ER={er_label} BUY",
                    atr=atr[i], trailing=False,
                )))
            elif cur_s == "SELL":
                signals.append((i, Signal(
                    symbol, Side.SELL, strategy.name, price,
                    price + sl_m * atr[i], price - tp_m * atr[i],
                    f"DELTA20 ER={er_label} SELL",
                    atr=atr[i], trailing=False,
                )))

    return signals


def compute_h4_trend_for_h1(
    h4_df: pd.DataFrame, h1_df: pd.DataFrame,
    fast: int = 8, slow: int = 21, trend_ema: int = 200,
) -> np.ndarray:
    """Compute H4 trend direction and map it to each H1 bar.

    Returns an array of len(h1_df) with values:
      +1 = H4 uptrend (EMA fast > slow AND price > EMA200)
      -1 = H4 downtrend (EMA fast < slow AND price < EMA200)
       0 = no clear trend
    """
    h4 = h4_df.copy()
    h4["ema_f"] = EMAIndicator(h4["close"], window=fast).ema_indicator()
    h4["ema_s"] = EMAIndicator(h4["close"], window=slow).ema_indicator()
    h4["ema_t"] = EMAIndicator(h4["close"], window=trend_ema).ema_indicator()

    h4_trend_series = pd.Series(0, index=h4.index, dtype=int)
    for i in range(len(h4)):
        ef = h4["ema_f"].iloc[i]
        es = h4["ema_s"].iloc[i]
        et = h4["ema_t"].iloc[i]
        p = h4["close"].iloc[i]
        if pd.isna(ef) or pd.isna(es) or pd.isna(et):
            continue
        if ef > es and p > et:
            h4_trend_series.iloc[i] = 1
        elif ef < es and p < et:
            h4_trend_series.iloc[i] = -1

    result = np.zeros(len(h1_df), dtype=int)
    h4_idx = 0
    for i, ts in enumerate(h1_df.index):
        while h4_idx < len(h4) - 1 and h4.index[h4_idx + 1] <= ts:
            h4_idx += 1
        if h4_idx < len(h4) and h4.index[h4_idx] <= ts:
            result[i] = h4_trend_series.iloc[h4_idx]
    return result


def backtest_strategy(
    strategy: Strategy,
    df: pd.DataFrame,
    symbol: str,
    pip_size: float | None = None,
    precomputed_df: pd.DataFrame | None = None,
    include_costs: bool = True,
    h4_df: pd.DataFrame | None = None,
) -> BacktestReport:
    """
    Fast backtest with precomputed indicators and trailing stop support.

    Precomputes all indicators once, scans for signals, then simulates
    each trade bar-by-bar with optional trailing stops.

    When include_costs=True (default), spread + slippage are deducted from
    every trade's P&L to produce realistic results.
    """
    if pip_size is None:
        pip_size = get_pip_size(symbol)

    cost_pips = get_total_cost_pips(symbol) if include_costs else 0.0

    report = BacktestReport(
        strategy=strategy.name,
        symbol=symbol,
        timeframe=strategy.timeframe,
    )

    if len(df) < 260:
        log.warning("Not enough data for %s backtest (%d bars)", strategy.name, len(df))
        return report

    pc = precomputed_df if precomputed_df is not None else _precompute(df)

    if isinstance(strategy, MTFPullback) and h4_df is not None:
        h4_trend = compute_h4_trend_for_h1(h4_df, pc)
        pc.attrs['h4_trend'] = h4_trend

    signals = _scan_signals(pc, strategy, symbol)

    if not signals:
        return report

    high = pc["high"].values
    low = pc["low"].values
    n = len(pc)

    running_pnl = 0.0
    peak_pnl = 0.0
    max_dd = 0.0

    sig_idx = 0
    while sig_idx < len(signals):
        bar_i, sig = signals[sig_idx]
        sig_idx += 1

        entry_price = sig.price
        sl = sig.sl
        tp = sig.tp
        entry_atr = sig.atr
        trailing = sig.trailing
        trail_act = sig.trail_activation_atr
        trail_dist = sig.trail_distance_atr
        extreme = entry_price
        entry_time = pc.index[bar_i]
        side = sig.side

        for j in range(bar_i + 1, n):
            # Trailing stop update
            if trailing and entry_atr > 0:
                if side == Side.BUY:
                    extreme = max(extreme, high[j])
                    if extreme - entry_price >= trail_act * entry_atr:
                        new_sl = max(entry_price, extreme - trail_dist * entry_atr)
                        sl = max(sl, new_sl)
                else:
                    extreme = min(extreme, low[j])
                    if entry_price - extreme >= trail_act * entry_atr:
                        new_sl = min(entry_price, extreme + trail_dist * entry_atr)
                        sl = min(sl, new_sl)

            exit_price = None
            if side == Side.BUY:
                if low[j] <= sl:
                    exit_price = sl
                elif high[j] >= tp:
                    exit_price = tp
            else:
                if high[j] >= sl:
                    exit_price = sl
                elif low[j] <= tp:
                    exit_price = tp

            if exit_price is not None:
                raw_pips = ((exit_price - entry_price) / pip_size) if side == Side.BUY else ((entry_price - exit_price) / pip_size)
                pnl_pips = raw_pips - cost_pips

                report.trades.append(TradeResult(
                    entry_time=entry_time, exit_time=pc.index[j],
                    symbol=symbol, side=side,
                    entry_price=entry_price, exit_price=exit_price,
                    sl=sl, tp=tp,
                    pnl_pips=round(pnl_pips, 1), reason=sig.reason,
                    trailing_used=trailing,
                ))
                report.total_trades += 1
                if pnl_pips > 0:
                    report.wins += 1
                    report.gross_win_pips += pnl_pips
                else:
                    report.losses += 1
                    report.gross_loss_pips += abs(pnl_pips)
                report.total_pnl_pips += pnl_pips

                running_pnl += pnl_pips
                peak_pnl = max(peak_pnl, running_pnl)
                max_dd = max(max_dd, peak_pnl - running_pnl)

                # Skip signals that fired while this trade was open
                while sig_idx < len(signals) and signals[sig_idx][0] <= j:
                    sig_idx += 1
                break

    report.max_drawdown_pips = round(max_dd, 1)
    report.total_pnl_pips = round(report.total_pnl_pips, 1)
    report.gross_win_pips = round(report.gross_win_pips, 1)
    report.gross_loss_pips = round(report.gross_loss_pips, 1)
    return report


def run_all_backtests(
    df_dict: dict[str, pd.DataFrame],
    strategies: list[Strategy] | None = None,
) -> list[BacktestReport]:
    """Run all strategies on all symbol DataFrames. Precomputes indicators once per symbol."""
    strats = strategies or ALL_STRATEGIES
    reports = []
    for symbol, df in df_dict.items():
        pc = _precompute(df)
        for strat in strats:
            log.info("Backtesting %s on %s...", strat.name, symbol)
            report = backtest_strategy(strat, df, symbol, precomputed_df=pc)
            reports.append(report)
            log.info(report.summary())
    return reports


def walk_forward_test(
    df: pd.DataFrame,
    symbol: str,
    strategy: Strategy,
    train_ratio: float = 0.67,
    h4_df: pd.DataFrame | None = None,
) -> dict:
    """
    Walk-forward validation: optimize on training period, validate on test period.

    Splits data into train (first train_ratio) and test (remainder).
    Returns both in-sample and out-of-sample results for comparison.
    """
    split_idx = int(len(df) * train_ratio)
    df_train = df.iloc[:split_idx]
    df_test = df.iloc[split_idx:]

    train_start = df_train.index[0].strftime("%Y-%m-%d")
    train_end = df_train.index[-1].strftime("%Y-%m-%d")
    test_start = df_test.index[0].strftime("%Y-%m-%d")
    test_end = df_test.index[-1].strftime("%Y-%m-%d")

    log.info(
        "Walk-forward %s on %s: train %s->%s (%d bars), test %s->%s (%d bars)",
        strategy.name, symbol,
        train_start, train_end, len(df_train),
        test_start, test_end, len(df_test),
    )

    h4_train = None
    h4_test = None
    if h4_df is not None:
        h4_split = int(len(h4_df) * train_ratio)
        h4_train = h4_df.iloc[:h4_split]
        h4_test = h4_df.iloc[h4_split:]

    in_sample = backtest_strategy(strategy, df_train, symbol, h4_df=h4_train)
    out_of_sample = backtest_strategy(strategy, df_test, symbol, h4_df=h4_test)

    return {
        "symbol": symbol,
        "strategy": strategy.name,
        "train_period": f"{train_start} to {train_end}",
        "test_period": f"{test_start} to {test_end}",
        "train_bars": len(df_train),
        "test_bars": len(df_test),
        "in_sample": {
            "trades": in_sample.total_trades,
            "win_rate": round(in_sample.win_rate, 1),
            "total_pnl": in_sample.total_pnl_pips,
            "avg_pnl": round(in_sample.avg_pnl, 1),
            "profit_factor": round(in_sample.profit_factor, 2),
            "max_dd": in_sample.max_drawdown_pips,
        },
        "out_of_sample": {
            "trades": out_of_sample.total_trades,
            "win_rate": round(out_of_sample.win_rate, 1),
            "total_pnl": out_of_sample.total_pnl_pips,
            "avg_pnl": round(out_of_sample.avg_pnl, 1),
            "profit_factor": round(out_of_sample.profit_factor, 2),
            "max_dd": out_of_sample.max_drawdown_pips,
        },
        "robust": bool(out_of_sample.total_pnl_pips > 0 and out_of_sample.profit_factor > 1.0),
    }


def save_results(reports: list[BacktestReport], path: Path) -> None:
    """Save backtest results to JSON for future reference."""
    data = []
    for r in reports:
        data.append({
            "strategy": r.strategy,
            "symbol": r.symbol,
            "timeframe": r.timeframe,
            "trades": r.total_trades,
            "wins": r.wins,
            "losses": r.losses,
            "win_rate": round(r.win_rate, 1),
            "total_pnl_pips": r.total_pnl_pips,
            "avg_pnl_pips": round(r.avg_pnl, 1),
            "profit_factor": round(r.profit_factor, 2),
            "max_drawdown_pips": r.max_drawdown_pips,
            "gross_win_pips": r.gross_win_pips,
            "gross_loss_pips": r.gross_loss_pips,
        })
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2))
    log.info("Backtest results saved to %s", path)
