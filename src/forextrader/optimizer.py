"""Fast pre-computed backtester with optimization harness for EMA Crossover."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import product

import numpy as np
import pandas as pd
from ta.momentum import RSIIndicator
from ta.trend import EMAIndicator

from forextrader.instruments import get_pip_size


@dataclass
class OptConfig:
    """All tunable parameters for the EMA crossover strategy."""

    fast_ema: int = 8
    slow_ema: int = 21
    rsi_period: int = 14
    sl_atr: float = 1.5
    tp_atr: float = 3.0
    trend_filter: bool = False
    trend_ema_period: int = 200
    session_filter: bool = False
    session_start_utc: int = 7
    session_end_utc: int = 17
    volatility_filter: bool = False
    atr_floor_pct: float = 0.3
    atr_ceil_pct: float = 3.0
    trailing_stop: bool = False
    trail_activation_atr: float = 1.0
    trail_distance_atr: float = 1.0

    @property
    def label(self) -> str:
        parts = [f"SL={self.sl_atr:.2f} TP={self.tp_atr:.2f}"]
        if self.trend_filter:
            parts.append("trend")
        if self.session_filter:
            parts.append(f"ses({self.session_start_utc}-{self.session_end_utc})")
        if self.volatility_filter:
            parts.append("vol")
        if self.trailing_stop:
            parts.append("trail")
        return " | ".join(parts)


@dataclass
class OptResult:
    config: OptConfig
    symbol: str
    total_trades: int = 0
    wins: int = 0
    losses: int = 0
    total_pnl_pips: float = 0.0
    max_drawdown_pips: float = 0.0
    gross_win_pips: float = 0.0
    gross_loss_pips: float = 0.0

    @property
    def win_rate(self) -> float:
        return (self.wins / self.total_trades * 100) if self.total_trades else 0.0

    @property
    def avg_pnl(self) -> float:
        return self.total_pnl_pips / self.total_trades if self.total_trades else 0.0

    @property
    def profit_factor(self) -> float:
        if self.gross_loss_pips == 0:
            return float("inf") if self.gross_win_pips > 0 else 0.0
        return self.gross_win_pips / self.gross_loss_pips

    @property
    def expectancy(self) -> float:
        """Average pips won per trade, accounting for win rate."""
        if self.total_trades == 0:
            return 0.0
        wr = self.wins / self.total_trades
        avg_win = self.gross_win_pips / max(self.wins, 1)
        avg_loss = self.gross_loss_pips / max(self.losses, 1)
        return wr * avg_win - (1 - wr) * avg_loss


@dataclass
class PrecomputedData:
    """All indicators pre-computed on the full M15 DataFrame."""

    close: np.ndarray
    high: np.ndarray
    low: np.ndarray
    ema_fast: np.ndarray
    ema_slow: np.ndarray
    rsi: np.ndarray
    atr: np.ndarray
    atr_avg: np.ndarray
    ema_trend: np.ndarray
    hours: np.ndarray
    n: int

    @classmethod
    def from_dataframe(
        cls,
        df: pd.DataFrame,
        fast: int = 8,
        slow: int = 21,
        rsi_period: int = 14,
        trend_ema: int = 200,
    ) -> PrecomputedData:
        d = df.copy()
        d["ema_fast"] = EMAIndicator(d["close"], window=fast).ema_indicator()
        d["ema_slow"] = EMAIndicator(d["close"], window=slow).ema_indicator()
        d["rsi"] = RSIIndicator(d["close"], window=rsi_period).rsi()
        d["atr"] = _atr_series(d, 14)
        d["atr_avg"] = d["atr"].rolling(100).mean()
        d["ema_trend"] = EMAIndicator(d["close"], window=trend_ema).ema_indicator()

        return cls(
            close=d["close"].to_numpy(dtype=np.float64),
            high=d["high"].to_numpy(dtype=np.float64),
            low=d["low"].to_numpy(dtype=np.float64),
            ema_fast=d["ema_fast"].to_numpy(dtype=np.float64),
            ema_slow=d["ema_slow"].to_numpy(dtype=np.float64),
            rsi=d["rsi"].to_numpy(dtype=np.float64),
            atr=d["atr"].to_numpy(dtype=np.float64),
            atr_avg=d["atr_avg"].to_numpy(dtype=np.float64),
            ema_trend=d["ema_trend"].to_numpy(dtype=np.float64),
            hours=np.array(d.index.hour, dtype=np.int32),
            n=len(d),
        )


def _atr_series(df: pd.DataFrame, period: int = 14) -> pd.Series:
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - df["close"].shift()).abs(),
            (df["low"] - df["close"].shift()).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.rolling(window=period).mean()


def fast_backtest(pc: PrecomputedData, symbol: str, cfg: OptConfig) -> OptResult:
    """Walk-forward backtest on pre-computed numpy arrays. Very fast."""
    pip_size = get_pip_size(symbol)
    r = OptResult(config=cfg, symbol=symbol)

    close = pc.close
    high = pc.high
    low = pc.low
    ema_f = pc.ema_fast
    ema_s = pc.ema_slow
    rsi = pc.rsi
    atr = pc.atr
    atr_avg = pc.atr_avg
    ema_t = pc.ema_trend
    hrs = pc.hours

    start = max(cfg.trend_ema_period + 1 if cfg.trend_filter else 0, 201)

    in_trade = False
    entry_price = sl = tp = entry_atr = extreme = 0.0
    side = 0
    running_pnl = peak_pnl = max_dd = 0.0

    for i in range(start, pc.n):
        if in_trade:
            if cfg.trailing_stop:
                if side == 1:
                    extreme = max(extreme, high[i])
                    if extreme - entry_price >= cfg.trail_activation_atr * entry_atr:
                        new_sl = max(entry_price, extreme - cfg.trail_distance_atr * entry_atr)
                        sl = max(sl, new_sl)
                else:
                    extreme = min(extreme, low[i])
                    if entry_price - extreme >= cfg.trail_activation_atr * entry_atr:
                        new_sl = min(entry_price, extreme + cfg.trail_distance_atr * entry_atr)
                        sl = min(sl, new_sl)

            exit_price = 0.0
            hit = False
            if side == 1:
                if low[i] <= sl:
                    exit_price, hit = sl, True
                elif high[i] >= tp:
                    exit_price, hit = tp, True
            else:
                if high[i] >= sl:
                    exit_price, hit = sl, True
                elif low[i] <= tp:
                    exit_price, hit = tp, True

            if hit:
                pnl = (exit_price - entry_price) / pip_size if side == 1 else (entry_price - exit_price) / pip_size
                r.total_trades += 1
                r.total_pnl_pips += pnl
                if pnl > 0:
                    r.wins += 1
                    r.gross_win_pips += pnl
                else:
                    r.losses += 1
                    r.gross_loss_pips += abs(pnl)
                running_pnl += pnl
                peak_pnl = max(peak_pnl, running_pnl)
                max_dd = max(max_dd, peak_pnl - running_pnl)
                in_trade = False
            continue

        if np.isnan(ema_f[i]) or np.isnan(ema_s[i]) or np.isnan(rsi[i]) or np.isnan(atr[i]):
            continue

        if cfg.session_filter:
            h = hrs[i]
            if not (cfg.session_start_utc <= h < cfg.session_end_utc):
                continue

        if cfg.volatility_filter and not np.isnan(atr_avg[i]) and atr_avg[i] > 0:
            ratio = atr[i] / atr_avg[i]
            if ratio < cfg.atr_floor_pct or ratio > cfg.atr_ceil_pct:
                continue

        buy_cross = ema_f[i - 1] <= ema_s[i - 1] and ema_f[i] > ema_s[i]
        sell_cross = ema_f[i - 1] >= ema_s[i - 1] and ema_f[i] < ema_s[i]
        if not buy_cross and not sell_cross:
            continue

        if cfg.trend_filter and not np.isnan(ema_t[i]):
            if buy_cross and close[i] < ema_t[i]:
                continue
            if sell_cross and close[i] > ema_t[i]:
                continue

        if buy_cross and rsi[i] < 70:
            entry_price = close[i]
            entry_atr = atr[i]
            sl = entry_price - cfg.sl_atr * entry_atr
            tp = entry_price + cfg.tp_atr * entry_atr
            extreme = high[i]
            side = 1
            in_trade = True
        elif sell_cross and rsi[i] > 30:
            entry_price = close[i]
            entry_atr = atr[i]
            sl = entry_price + cfg.sl_atr * entry_atr
            tp = entry_price - cfg.tp_atr * entry_atr
            extreme = low[i]
            side = -1
            in_trade = True

    r.total_pnl_pips = round(r.total_pnl_pips, 1)
    r.max_drawdown_pips = round(max_dd, 1)
    r.gross_win_pips = round(r.gross_win_pips, 1)
    r.gross_loss_pips = round(r.gross_loss_pips, 1)
    return r


def grid_search(
    pc: PrecomputedData,
    symbol: str,
    base_cfg: OptConfig,
    sl_range: list[float],
    tp_range: list[float],
    *,
    trailing_variants: bool = True,
) -> list[OptResult]:
    """Run grid search over SL/TP multipliers with optional trailing stop toggle."""
    results: list[OptResult] = []
    trail_opts = [False, True] if trailing_variants else [base_cfg.trailing_stop]

    for sl_mult, tp_mult, trail in product(sl_range, tp_range, trail_opts):
        if tp_mult <= sl_mult:
            continue
        cfg = OptConfig(
            fast_ema=base_cfg.fast_ema,
            slow_ema=base_cfg.slow_ema,
            rsi_period=base_cfg.rsi_period,
            sl_atr=sl_mult,
            tp_atr=tp_mult,
            trend_filter=base_cfg.trend_filter,
            trend_ema_period=base_cfg.trend_ema_period,
            session_filter=base_cfg.session_filter,
            session_start_utc=base_cfg.session_start_utc,
            session_end_utc=base_cfg.session_end_utc,
            volatility_filter=base_cfg.volatility_filter,
            atr_floor_pct=base_cfg.atr_floor_pct,
            atr_ceil_pct=base_cfg.atr_ceil_pct,
            trailing_stop=trail,
            trail_activation_atr=base_cfg.trail_activation_atr,
            trail_distance_atr=base_cfg.trail_distance_atr,
        )
        results.append(fast_backtest(pc, symbol, cfg))
    return results
