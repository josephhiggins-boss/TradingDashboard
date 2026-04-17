"""Signal-agnostic walk-forward bootstrap harness for research hypotheses.

Used by h1_cot.py, h2_vrp.py, h3_risk_composite.py, h4_session.py, h5_crypto_funding.py.

Implements:
  - bootstrap_pf: 5000-resample PF 90% CI (matches bootstrap_pf_deep.py)
  - k_fold_signal_backtest: K=5 walk-forward where signal is a precomputed pd.Series
    (values: +1 long entry, -1 short entry, 0 no action) aligned to bar close times.
    Honors Oxford-fixed close[i]-entry + edge-trigger semantics. ATR SL/TP. Deducts
    get_total_cost_pips(symbol) from each trade.
  - entry_overlap: shared-bar fraction within ±tol_bars between two entry time-sets.

Why a separate harness:
  The existing bootstrap_pf_deep.py is strategy-subclass based. H1-H5 signals
  (COT/VRP/macro/session/funding) are exogenous, not pattern-analyze signals, so we
  pass a precomputed signal series instead of registering new Strategy subclasses.
"""

from __future__ import annotations

import random
import sys
from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from forextrader.instruments import (
    get_total_cost_pips,
    get_pip_size,
)


# Defaults match bootstrap_pf_deep.py so results are comparable.
K_FOLDS = 5
TRAIN_FRAC = 0.67
N_BOOTSTRAP = 5000
SEED = 42


def pf_of(pnls: Iterable[float]) -> float:
    wins = sum(p for p in pnls if p > 0)
    losses = sum(-p for p in pnls if p < 0)
    return wins / losses if losses > 0 else (999.0 if wins > 0 else 0.0)


def bootstrap_pf(pnls: list[float], b: int = N_BOOTSTRAP, seed: int = SEED) -> dict:
    n = len(pnls)
    if n == 0:
        return {"n": 0, "pf": 0.0, "p5": 0.0, "p50": 0.0, "p95": 0.0}
    rng = random.Random(seed)
    samples = []
    for _ in range(b):
        resampled = [pnls[rng.randrange(n)] for _ in range(n)]
        samples.append(min(pf_of(resampled), 999.0))
    samples.sort()

    def pct(p):
        k = max(0, min(b - 1, int(round(p / 100 * (b - 1)))))
        return samples[k]

    return {
        "n": n,
        "pf": round(pf_of(pnls), 3),
        "p5": round(pct(5), 3),
        "p50": round(pct(50), 3),
        "p95": round(pct(95), 3),
    }


def _atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    h, l, c = df["high"], df["low"], df["close"]
    tr = pd.concat(
        [h - l, (h - c.shift(1)).abs(), (l - c.shift(1)).abs()],
        axis=1,
    ).max(axis=1)
    return tr.rolling(period, min_periods=period).mean()


def _simulate_trades(
    df: pd.DataFrame,
    signal: pd.Series,
    symbol: str,
    sl_atr: float,
    tp_atr: float,
    hold_max_bars: int | None,
    cost_pips: float | None = None,
) -> tuple[list[float], list[pd.Timestamp]]:
    """Walk df bar-by-bar. On each bar where signal != 0, take entry at close[i]
    with SL/TP in ATR multiples. Exit on SL, TP, or hold_max_bars (whichever first).
    Edge-trigger: if already in a trade, ignore further signals until flat. Returns
    (pnl_pips list, entry_timestamp list) with costs deducted.

    cost_pips: override for get_total_cost_pips(symbol). Used by Track 2 ECN re-runs.
    """
    atr = _atr(df, 14).values
    closes = df["close"].values
    highs = df["high"].values
    lows = df["low"].values
    idx = df.index
    sig = signal.reindex(idx).fillna(0).values
    pip = get_pip_size(symbol)
    cost = cost_pips if cost_pips is not None else get_total_cost_pips(symbol)
    pnls: list[float] = []
    entries: list[pd.Timestamp] = []
    n = len(df)
    i = 0
    last_sig = 0  # edge-trigger: only fire when sig transitions
    while i < n:
        s = sig[i]
        # edge-trigger: new non-zero signal that differs from previous non-zero
        if s != 0 and s != last_sig:
            if np.isnan(atr[i]) or atr[i] <= 0:
                last_sig = s
                i += 1
                continue
            direction = 1 if s > 0 else -1
            entry = closes[i]
            sl_dist = sl_atr * atr[i]
            tp_dist = tp_atr * atr[i]
            sl = entry - direction * sl_dist
            tp = entry + direction * tp_dist
            entries.append(idx[i])
            # simulate subsequent bars
            exit_price: float | None = None
            max_j = n if hold_max_bars is None else min(n, i + 1 + hold_max_bars)
            for j in range(i + 1, max_j):
                # Bar range covers both SL and TP. Conservative: assume SL hits
                # first (standard backtest convention) to avoid TP-optimism bias.
                if direction == 1:
                    if lows[j] <= sl:
                        exit_price = sl
                        break
                    if highs[j] >= tp:
                        exit_price = tp
                        break
                else:
                    if highs[j] >= sl:
                        exit_price = sl
                        break
                    if lows[j] <= tp:
                        exit_price = tp
                        break
            if exit_price is None:
                # close at last bar if hold_max reached or ran off end
                j = min(max_j - 1, n - 1)
                exit_price = closes[j]
            gross_pips = direction * (exit_price - entry) / pip
            pnl = gross_pips - cost
            pnls.append(pnl)
            last_sig = s
            i = j + 1
        else:
            # IMPORTANT: 0 resets last_sig so the next non-zero counts as a true
            # edge. Without this, contrarian signals that stay +1 across a flat
            # gap (e.g. COT z >= +1.5 → 0 → +1.5 again) fire only once.
            last_sig = s if s != last_sig else last_sig
            if s == 0:
                last_sig = 0
            i += 1
    return pnls, entries


def k_fold_signal_backtest(
    df: pd.DataFrame,
    signal: pd.Series,
    symbol: str,
    sl_atr: float = 1.5,
    tp_atr: float = 3.0,
    k: int = K_FOLDS,
    train_frac: float = TRAIN_FRAC,
    embargo_bars: int = 0,
    hold_max_bars: int | None = 200,
    cost_pips: float | None = None,
    min_slice_bars: int = 500,
) -> tuple[list[float], list[pd.Timestamp], list[dict]]:
    """K-fold walk-forward. Returns (pooled_pnls, pooled_entries, fold_stats).

    Fold structure matches bootstrap_pf_deep.py: K rolling slices, train_frac used
    only to mark an IS/OOS boundary inside each slice (for embargo). The signal is
    exogenous — no IS fitting happens here, but embargo still protects the OOS
    boundary against autocorrelated signal leakage across the split.
    """
    n = len(df)
    fold_size = n // k
    pooled_pnls: list[float] = []
    pooled_entries: list[pd.Timestamp] = []
    fold_stats: list[dict] = []
    for i in range(k):
        start = i * fold_size
        end = n if i == k - 1 else (i + 1) * fold_size + (fold_size // 3)
        slice_df = df.iloc[start:end]
        if len(slice_df) < min_slice_bars:
            continue
        split = int(len(slice_df) * train_frac)
        oos_start = min(split + max(0, embargo_bars), len(slice_df))
        oos = slice_df.iloc[oos_start:]
        if len(oos) == 0:
            continue
        oos_sig = signal.reindex(oos.index).fillna(0)
        pnls, entries = _simulate_trades(oos, oos_sig, symbol, sl_atr, tp_atr, hold_max_bars, cost_pips=cost_pips)
        pooled_pnls.extend(pnls)
        pooled_entries.extend(entries)
        fold_stats.append({
            "fold": i,
            "oos_n": len(pnls),
            "oos_pf": round(pf_of(pnls), 2),
            "oos_pnl": round(sum(pnls), 1),
        })
    return pooled_pnls, pooled_entries, fold_stats


def entry_overlap(
    entries_a: list[pd.Timestamp],
    entries_b: list[pd.Timestamp],
    tol_bars: int = 2,
    bar_hours: float = 1.0,
) -> float:
    """Fraction of entries_a that have a matching entry in entries_b within
    ±tol_bars * bar_hours. Asymmetric (a relative to b). Use min of the two
    directions to gate portfolio inclusion."""
    if not entries_a or not entries_b:
        return 0.0
    b_sorted = sorted(entries_b)
    b_vals = np.array([t.value for t in b_sorted], dtype="int64")
    tol_ns = int(tol_bars * bar_hours * 3600 * 1e9)
    hits = 0
    for t in entries_a:
        idx = np.searchsorted(b_vals, t.value)
        # check nearest neighbors
        nearest = []
        if idx > 0:
            nearest.append(abs(b_vals[idx - 1] - t.value))
        if idx < len(b_vals):
            nearest.append(abs(b_vals[idx] - t.value))
        if nearest and min(nearest) <= tol_ns:
            hits += 1
    return hits / len(entries_a)


def spearman_rho(x: pd.Series, y: pd.Series) -> tuple[float, int]:
    """Rank-correlation. Returns (rho, n_valid). Drops NaNs pairwise."""
    joined = pd.concat([x, y], axis=1, join="inner").dropna()
    if len(joined) < 10:
        return (0.0, len(joined))
    rx = joined.iloc[:, 0].rank()
    ry = joined.iloc[:, 1].rank()
    rho = rx.corr(ry)
    return (float(rho) if not pd.isna(rho) else 0.0, len(joined))


def forward_returns(close: pd.Series, horizon_bars: int) -> pd.Series:
    """Forward log-return over horizon_bars. Aligned to the *entry* bar."""
    return np.log(close.shift(-horizon_bars) / close)


def daily_equity_curve(entry_times: list[pd.Timestamp], pnls: list[float]) -> pd.Series:
    """Aggregate per-trade pnls into a daily equity series for Sharpe."""
    if not entry_times:
        return pd.Series(dtype=float)
    s = pd.Series(pnls, index=pd.DatetimeIndex(entry_times))
    return s.groupby(s.index.date).sum()
