"""Tests for backtester module."""

import numpy as np
import pandas as pd

from forextrader.backtester import backtest_strategy, BacktestReport
from forextrader.strategies import EMACrossover


def _trending_df(n: int = 500) -> pd.DataFrame:
    """Generate trending price data for backtest testing."""
    rng = np.random.RandomState(123)
    close = 1.1000 + np.cumsum(rng.normal(0.00002, 0.0005, n))
    noise = rng.uniform(0.0002, 0.0008, n)
    idx = pd.date_range("2025-01-01", periods=n, freq="15min")
    return pd.DataFrame({
        "open": close - noise * 0.5,
        "high": close + noise,
        "low": close - noise,
        "close": close,
        "tick_volume": rng.randint(100, 1000, n),
        "spread": np.ones(n),
        "real_volume": np.zeros(n),
    }, index=idx)


def test_backtest_returns_report():
    strat = EMACrossover(fast=3, slow=8)
    df = _trending_df(500)
    report = backtest_strategy(strat, df, "EURUSD")
    assert isinstance(report, BacktestReport)
    assert report.strategy == "EMA_Crossover"
    assert report.symbol == "EURUSD"


def test_backtest_insufficient_data():
    strat = EMACrossover()
    df = _trending_df(50)
    report = backtest_strategy(strat, df, "EURUSD")
    assert report.total_trades == 0
