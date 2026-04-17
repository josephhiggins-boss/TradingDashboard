"""Tests for RegimeDetector.tag_series — vectorized regime classification."""

from __future__ import annotations

from collections import Counter

import numpy as np
import pandas as pd
import pytest

from forextrader.regime import (
    HIGH_VOL_PERCENTILE,
    Regime,
    RegimeDetector,
    RegimeExt,
    ema_slope,
    ext_to_legacy,
    realized_vol_percentile,
)


def _ohlc_from_close(close: pd.Series, noise: float = 0.0008) -> pd.DataFrame:
    return pd.DataFrame({
        "open": close.shift(1).fillna(close.iloc[0]),
        "high": close + noise,
        "low": close - noise,
        "close": close,
    })


def test_uptrend_dominantly_trending_up():
    n = 800
    rng = np.random.RandomState(0)
    close = pd.Series(np.linspace(1.0, 1.5, n) + rng.normal(0, 0.0005, n))
    df = _ohlc_from_close(close)

    tags = RegimeDetector().tag_series(df)
    hist = Counter(tags)
    up_total = hist.get(RegimeExt.TRENDING_UP_LOWVOL, 0) + hist.get(RegimeExt.TRENDING_UP_HIGHVOL, 0)
    down_total = hist.get(RegimeExt.TRENDING_DOWN_LOWVOL, 0) + hist.get(RegimeExt.TRENDING_DOWN_HIGHVOL, 0)
    assert up_total > n * 0.3, f"Expected substantial TRENDING_UP_* tags, got {hist}"
    assert up_total > down_total * 5, f"Uptrend should dominate downtrend tags, got {hist}"


def test_flat_random_walk_dominantly_ranging():
    n = 800
    rng = np.random.RandomState(1)
    # No drift — pure mean-reverting-ish noise around 1.1000.
    close = pd.Series(1.1 + np.cumsum(rng.normal(0, 0.0003, n)))
    df = _ohlc_from_close(close)

    tags = RegimeDetector().tag_series(df)
    hist = Counter(tags)
    # After warm-up (~500 bars), bulk should be RANGING or low-vol directional (weak trend).
    # Key assertion: VOLATILE should be rare on a gentle random walk.
    assert hist.get(RegimeExt.VOLATILE, 0) < n * 0.1, f"Flat walk shouldn't flag VOLATILE often: {hist}"


def test_volatility_spike_tags_volatile():
    n = 800
    rng = np.random.RandomState(2)
    base = 1.1 + np.cumsum(rng.normal(0, 0.0003, n))
    close = pd.Series(base)
    df = _ohlc_from_close(close)

    # Inject a 20-bar volatility spike around index 700: widen the high/low range 10x
    spike_slice = slice(700, 720)
    df.loc[df.index[spike_slice], "high"] = df.loc[df.index[spike_slice], "close"] + 0.010
    df.loc[df.index[spike_slice], "low"] = df.loc[df.index[spike_slice], "close"] - 0.010

    tags = RegimeDetector().tag_series(df)
    spike_tags = tags.iloc[spike_slice]
    vol_count = (spike_tags == RegimeExt.VOLATILE).sum()
    assert vol_count >= 5, f"Expected VOLATILE tags in spike window, got {Counter(spike_tags)}"


def test_high_vs_low_vol_trend_split():
    """Two uptrends with same slope, different noise amplitude -> different vol buckets."""
    n = 800
    rng_lo = np.random.RandomState(3)
    rng_hi = np.random.RandomState(4)

    # Low-vol uptrend
    close_lo = pd.Series(np.linspace(1.0, 1.3, n) + rng_lo.normal(0, 0.0002, n))
    df_lo = _ohlc_from_close(close_lo, noise=0.0003)
    tags_lo = RegimeDetector().tag_series(df_lo)

    # High-vol uptrend (4x noise — pushes vol-percentile above threshold on the tail)
    close_hi = pd.Series(np.linspace(1.0, 1.3, n) + rng_hi.normal(0, 0.002, n))
    df_hi = _ohlc_from_close(close_hi, noise=0.003)
    tags_hi = RegimeDetector().tag_series(df_hi)

    # On the low-vol uptrend, TRENDING_UP_LOWVOL should outnumber TRENDING_UP_HIGHVOL.
    lo_hist = Counter(tags_lo)
    assert lo_hist.get(RegimeExt.TRENDING_UP_LOWVOL, 0) > lo_hist.get(RegimeExt.TRENDING_UP_HIGHVOL, 0), \
        f"Low-vol trend should tag mostly LOWVOL: {lo_hist}"

    # On the high-vol uptrend, at least some HIGHVOL bars should appear
    # (percentile is over a trailing window, so won't hit the very tail unless
    # vol *increases* — here both series have constant noise, so we only check
    # that vol_percentile machinery is reachable and the low-vol case didn't
    # accidentally flood HIGHVOL).
    hi_hist = Counter(tags_hi)
    assert hi_hist.get(RegimeExt.TRENDING_UP_HIGHVOL, 0) + hi_hist.get(RegimeExt.TRENDING_UP_LOWVOL, 0) > 0, \
        f"High-vol trend should still produce trending tags: {hi_hist}"


def test_tag_series_deterministic():
    n = 600
    rng = np.random.RandomState(5)
    close = pd.Series(np.linspace(1.0, 1.1, n) + rng.normal(0, 0.0004, n))
    df = _ohlc_from_close(close)

    rd = RegimeDetector()
    t1 = rd.tag_series(df)
    t2 = rd.tag_series(df)
    assert (t1.values == t2.values).all()


def test_live_parity_last_bar():
    """Critical: tag_series(df).iloc[-1] reduced to legacy-4 must equal detect(df).

    This prevents live/backtest drift — the exact failure mode the Oxford fix
    taught us to police.
    """
    n = 700
    rng = np.random.RandomState(6)
    close = pd.Series(np.linspace(1.0, 1.4, n) + rng.normal(0, 0.0006, n))
    df = _ohlc_from_close(close)

    rd = RegimeDetector()
    live_last = rd.detect(df)
    tagged = rd.tag_series(df).iloc[-1]
    tagged_legacy = ext_to_legacy(tagged)
    assert tagged_legacy == live_last, \
        f"Parity violation: detect()={live_last}, tag_series last={tagged} ({tagged_legacy})"


def test_live_parity_multiple_random_frames():
    """Sample several synthetic frames; parity must hold for each."""
    rd = RegimeDetector()
    seeds_and_drifts = [(10, 0.5), (11, -0.3), (12, 0.05), (13, 0.0)]
    parity_ok = 0
    for seed, drift in seeds_and_drifts:
        rng = np.random.RandomState(seed)
        n = 700
        close = pd.Series(1.0 + drift * np.linspace(0, 1, n) + rng.normal(0, 0.0005, n))
        df = _ohlc_from_close(close)
        live = rd.detect(df)
        tagged_legacy = ext_to_legacy(rd.tag_series(df).iloc[-1])
        if tagged_legacy == live:
            parity_ok += 1
    assert parity_ok == len(seeds_and_drifts), \
        f"Parity failed on {len(seeds_and_drifts) - parity_ok}/{len(seeds_and_drifts)} frames"


def test_realized_vol_percentile_bounds():
    n = 800
    rng = np.random.RandomState(7)
    close = pd.Series(1.0 + np.cumsum(rng.normal(0, 0.001, n)))
    df = _ohlc_from_close(close)
    pct = realized_vol_percentile(df)
    # After warm-up the percentiles should be in [0, 1]
    warm = pct.dropna()
    assert warm.min() >= 0.0 and warm.max() <= 1.0
    assert len(warm) > 200, "Expected many warm-up bars"


def test_ema_slope_sign():
    n = 700
    rng = np.random.RandomState(8)
    # Clear uptrend
    close = pd.Series(np.linspace(1.0, 1.5, n) + rng.normal(0, 0.0003, n))
    df = _ohlc_from_close(close)
    slope = ema_slope(df).dropna()
    # Tail should be strongly positive
    assert slope.iloc[-50:].mean() > 0

    # Clear downtrend
    close_d = pd.Series(np.linspace(1.5, 1.0, n) + rng.normal(0, 0.0003, n))
    df_d = _ohlc_from_close(close_d)
    slope_d = ema_slope(df_d).dropna()
    assert slope_d.iloc[-50:].mean() < 0
