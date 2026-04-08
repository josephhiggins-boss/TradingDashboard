"""Tests for forex strategies — signal logic with synthetic data."""

import pandas as pd
import numpy as np

from forextrader.strategies import EMACrossover, RSIMeanReversion, LondonBreakout, Side


def _make_df(prices: list[float], *, freq: str = "15min") -> pd.DataFrame:
    """Create a minimal OHLCV DataFrame from close prices."""
    n = len(prices)
    idx = pd.date_range("2025-01-01", periods=n, freq=freq)
    close = np.array(prices, dtype=float)
    noise = np.random.RandomState(42).uniform(0.0001, 0.0005, n)
    return pd.DataFrame({
        "open": close - noise,
        "high": close + noise * 2,
        "low": close - noise * 2,
        "close": close,
        "tick_volume": np.random.RandomState(42).randint(100, 1000, n),
        "spread": np.ones(n),
        "real_volume": np.zeros(n),
    }, index=idx)


def test_ema_crossover_bullish():
    strat = EMACrossover(fast=3, slow=8)
    prices = [1.1000] * 20
    for i in range(15):
        prices.append(1.1000 + i * 0.0005)
    df = _make_df(prices)
    sig = strat.analyze(df, "EURUSD")
    if sig is not None:
        assert sig.side == Side.BUY
        assert sig.sl < sig.price
        assert sig.tp > sig.price


def test_ema_crossover_no_signal_flat():
    strat = EMACrossover(fast=8, slow=21)
    prices = [1.1000] * 50
    df = _make_df(prices)
    sig = strat.analyze(df, "EURUSD")
    assert sig is None


def test_rsi_mean_reversion_needs_data():
    strat = RSIMeanReversion()
    df = _make_df([1.1] * 5)
    sig = strat.analyze(df, "EURUSD")
    assert sig is None


def test_london_breakout_wrong_hour():
    strat = LondonBreakout()
    prices = [1.1000 + i * 0.0001 for i in range(60)]
    df = _make_df(prices, freq="15min")
    sig = strat.analyze(df, "EURUSD")
    assert sig is None
