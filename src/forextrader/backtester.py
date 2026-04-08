"""Simple vectorized backtester for forex strategies."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import pandas as pd

from forextrader.strategies import Signal, Side, Strategy, ALL_STRATEGIES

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
    trades: list[TradeResult] = field(default_factory=list)

    @property
    def win_rate(self) -> float:
        return (self.wins / self.total_trades * 100) if self.total_trades else 0.0

    @property
    def avg_pnl(self) -> float:
        return (self.total_pnl_pips / self.total_trades) if self.total_trades else 0.0

    def summary(self) -> str:
        return (
            f"Strategy: {self.strategy} | {self.symbol} {self.timeframe}\n"
            f"  Trades: {self.total_trades} | Wins: {self.wins} | Losses: {self.losses}\n"
            f"  Win rate: {self.win_rate:.1f}%\n"
            f"  Total PnL: {self.total_pnl_pips:.1f} pips\n"
            f"  Avg PnL/trade: {self.avg_pnl:.1f} pips\n"
            f"  Max drawdown: {self.max_drawdown_pips:.1f} pips"
        )


def backtest_strategy(
    strategy: Strategy,
    df: pd.DataFrame,
    symbol: str,
    pip_size: float = 0.0001,
) -> BacktestReport:
    """
    Walk-forward backtest: slide a window through the data, call strategy.analyze(),
    then simulate the trade outcome using subsequent candles.
    """
    report = BacktestReport(
        strategy=strategy.name,
        symbol=symbol,
        timeframe=strategy.timeframe,
    )

    window = 200
    if len(df) < window + 10:
        log.warning("Not enough data for %s backtest (%d bars)", strategy.name, len(df))
        return report

    in_trade = False
    running_pnl = 0.0
    peak_pnl = 0.0
    max_dd = 0.0

    i = window
    while i < len(df):
        if not in_trade:
            chunk = df.iloc[i - window:i + 1]
            signal = strategy.analyze(chunk, symbol)
            if signal is None:
                i += 1
                continue

            entry_time = df.index[i]
            entry_price = signal.price
            sl = signal.sl
            tp = signal.tp
            side = signal.side
            reason = signal.reason
            in_trade = True
            i += 1
            continue

        candle = df.iloc[i]
        exit_price = None
        exit_time = df.index[i]

        if side == Side.BUY:
            if candle["low"] <= sl:
                exit_price = sl
            elif candle["high"] >= tp:
                exit_price = tp
        else:
            if candle["high"] >= sl:
                exit_price = sl
            elif candle["low"] <= tp:
                exit_price = tp

        if exit_price is not None:
            if side == Side.BUY:
                pnl_pips = (exit_price - entry_price) / pip_size
            else:
                pnl_pips = (entry_price - exit_price) / pip_size

            trade = TradeResult(
                entry_time=entry_time,
                exit_time=exit_time,
                symbol=symbol,
                side=side,
                entry_price=entry_price,
                exit_price=exit_price,
                sl=sl,
                tp=tp,
                pnl_pips=round(pnl_pips, 1),
                reason=reason,
            )
            report.trades.append(trade)
            report.total_trades += 1
            if pnl_pips > 0:
                report.wins += 1
            else:
                report.losses += 1
            report.total_pnl_pips += pnl_pips

            running_pnl += pnl_pips
            peak_pnl = max(peak_pnl, running_pnl)
            dd = peak_pnl - running_pnl
            max_dd = max(max_dd, dd)

            in_trade = False

        i += 1

    report.max_drawdown_pips = round(max_dd, 1)
    report.total_pnl_pips = round(report.total_pnl_pips, 1)
    return report


def run_all_backtests(
    df_dict: dict[str, pd.DataFrame],
    strategies: list[Strategy] | None = None,
    pip_size: float = 0.0001,
) -> list[BacktestReport]:
    """Run all strategies on all symbol DataFrames."""
    strats = strategies or ALL_STRATEGIES
    reports = []
    for symbol, df in df_dict.items():
        for strat in strats:
            log.info("Backtesting %s on %s...", strat.name, symbol)
            report = backtest_strategy(strat, df, symbol, pip_size)
            reports.append(report)
            log.info(report.summary())
    return reports
