"""Oxford-style signal generators ported from BTCDump oxford_backtest.py.

ALPHA20: adaptive fractal breakout (pure price structure).
DELTA20: Kaufman Efficiency Ratio regime (momentum or mean-reversion based on ER).

These are pure-pandas signal generators. The sweep script (scripts/sweep_oxford.py)
runs them through a generic ATR-based backtest on any OHLC DataFrame.

Once a symbol+params combo passes bootstrap, we wrap the logic in a
forextrader.strategies.Strategy subclass for the live runner.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def add_base_indicators(df: pd.DataFrame, adapt_w: int = 50) -> pd.DataFrame:
    """Add ATR14 and ATR_med columns. Drops leading NaN rows."""
    df = df.copy()
    hi_lo = df["high"] - df["low"]
    hi_cp = (df["high"] - df["close"].shift()).abs()
    lo_cp = (df["low"] - df["close"].shift()).abs()
    df["ATR14"] = pd.concat([hi_lo, hi_cp, lo_cp], axis=1).max(axis=1).rolling(14).mean()
    df["ATR_med"] = df["ATR14"].rolling(adapt_w).median()
    return df.dropna().reset_index(drop=True)


def compute_alpha20_signals(
    df: pd.DataFrame,
    base_n: int = 2,
    adapt_w: int = 50,
) -> pd.DataFrame:
    """Adaptive fractal breakout. Adds 'alpha_signal', 'frac_high', 'frac_low'."""
    df = df.copy()
    n_bars = len(df)

    adaptive_n = np.full(n_bars, base_n, dtype=int)
    atr_vals = df["ATR14"].values
    atr_med = df["ATR_med"].values
    for i in range(n_bars):
        m = atr_med[i]
        if m and m > 0:
            ratio = atr_vals[i] / m
            adaptive_n[i] = max(2, min(8, int(round(base_n * ratio))))

    frac_high_level = np.full(n_bars, np.nan)
    frac_low_level = np.full(n_bars, np.nan)
    highs = df["high"].values
    lows = df["low"].values

    for i in range(n_bars):
        n = adaptive_n[i]
        left = i - n
        right = i + n
        if left < 0 or right >= n_bars:
            continue
        if highs[i] == highs[left:right + 1].max():
            frac_high_level[i] = highs[i]
        if lows[i] == lows[left:right + 1].min():
            frac_low_level[i] = lows[i]

    last_frac_high = np.full(n_bars, np.nan)
    last_frac_low = np.full(n_bars, np.nan)
    cur_fh, cur_fl = np.nan, np.nan
    for i in range(n_bars):
        n = adaptive_n[i]
        source_bar = i - n
        if 0 <= source_bar < n_bars:
            if not np.isnan(frac_high_level[source_bar]):
                cur_fh = frac_high_level[source_bar]
            if not np.isnan(frac_low_level[source_bar]):
                cur_fl = frac_low_level[source_bar]
        last_frac_high[i] = cur_fh
        last_frac_low[i] = cur_fl

    df["frac_high"] = last_frac_high
    df["frac_low"] = last_frac_low
    df["adaptive_n"] = adaptive_n

    signals = np.array(["HOLD"] * n_bars, dtype=object)
    closes = df["close"].values
    for i in range(1, n_bars):
        fh = last_frac_high[i]
        fl = last_frac_low[i]
        c = closes[i]
        if not np.isnan(fh) and c > fh:
            signals[i] = "BUY"
        elif not np.isnan(fl) and c < fl:
            signals[i] = "SELL"
    df["alpha_signal"] = signals
    return df


def compute_delta20_signals(
    df: pd.DataFrame,
    er_w: int = 14,
    er_high: float = 0.35,
    er_low: float = 0.15,
    mr_w: int = 20,
) -> pd.DataFrame:
    """Kaufman Efficiency Ratio + regime signal. Adds 'ER', 'delta_signal'."""
    df = df.copy()
    closes = df["close"].values
    n_bars = len(df)
    er = np.full(n_bars, np.nan)
    signals = np.array(["HOLD"] * n_bars, dtype=object)

    # Precompute |close[i] - close[i-1]| once
    diffs = np.abs(np.diff(closes, prepend=closes[0]))
    highs = df["high"].values
    lows = df["low"].values

    for i in range(er_w, n_bars):
        net_move = abs(closes[i] - closes[i - er_w])
        total_path = diffs[i - er_w + 1:i + 1].sum()
        er_i = net_move / total_path if total_path > 0 else 0.0
        er[i] = er_i
        c = closes[i]

        if er_i > er_high:
            direction = closes[i] - closes[i - er_w]
            if direction > 0:
                signals[i] = "BUY"
            elif direction < 0:
                signals[i] = "SELL"
        elif er_i < er_low and i >= mr_w:
            lo_start = i - mr_w
            recent_high = highs[lo_start:i + 1].max()
            recent_low = lows[lo_start:i + 1].min()
            if c >= recent_high * 0.998:
                signals[i] = "SELL"
            elif c <= recent_low * 1.002:
                signals[i] = "BUY"

    df["ER"] = er
    df["delta_signal"] = signals
    return df


def run_oxford_backtest(
    df: pd.DataFrame,
    signal_col: str,
    sl_atr: float,
    tp_atr: float,
    train_ratio: float = 0.67,
) -> list[dict]:
    """Execute ATR-based SL/TP trades on signals in OOS portion. Pure price PnL.

    Entry semantics match the live backtester (src/forextrader/backtester.py):
      - Close[i] entry (same bar as signal, at its close).
      - Edge-trigger: signal fires only on the bar where state transitions
        from HOLD -> BUY/SELL. While the signal stays BUY (or SELL) across
        consecutive bars, no new entries fire.
      - SL/TP check starts on bar i+1 against the full bar high/low.
      - ATR at the signal bar sizes the SL/TP (not next-bar ATR).

    `prev_sig` is tracked across every bar (including while a trade is open),
    mirroring how `_scan_signals` generates edges independently of trade state.

    Requires df to have: open, high, low, close, ATR14 and a `signal_col` with
    'BUY'/'SELL'/'HOLD' strings. Returns list of trade dicts with 'pnl' (in
    price units, not pips -- caller can convert).
    """
    split = int(len(df) * train_ratio)
    oos = df.iloc[split:].reset_index(drop=True)

    trades: list[dict] = []
    open_trade: dict | None = None

    # Seed prev_sig with the last bar of the IS portion so bar 0 of OOS is
    # edge-evaluated correctly. If there is no prior bar, treat as HOLD.
    if split > 0:
        prev_sig = df.iloc[split - 1][signal_col]
    else:
        prev_sig = "HOLD"

    sig_arr = oos[signal_col].values
    high_arr = oos["high"].values
    low_arr = oos["low"].values
    close_arr = oos["close"].values
    atr_arr = oos["ATR14"].values

    n = len(oos)
    for i in range(n - 1):
        cur_sig = sig_arr[i]

        # Entry first: edge-trigger (HOLD -> BUY/SELL) and only when flat.
        # Entry price is close[i], mirroring the live backtester's close[i]
        # entries. The SL/TP test against bar i+1 immediately afterwards is
        # the first post-entry bar (equivalent to live backtester's j=i+1).
        if open_trade is None and cur_sig in ("BUY", "SELL") and prev_sig == "HOLD":
            entry = close_arr[i]
            atr = atr_arr[i]
            if np.isfinite(atr) and atr > 0:
                if cur_sig == "BUY":
                    open_trade = {"side": "long", "entry": entry,
                                  "sl": entry - sl_atr * atr,
                                  "tp": entry + tp_atr * atr, "signal": cur_sig}
                else:
                    open_trade = {"side": "short", "entry": entry,
                                  "sl": entry + sl_atr * atr,
                                  "tp": entry - tp_atr * atr, "signal": cur_sig}

        # Exit check on bar i+1 — the first bar AFTER the entry bar. When a
        # trade was opened in a prior iteration, this walks forward one bar
        # per loop iteration. When the trade was opened this iteration, this
        # is its very first exit-eligible bar.
        if open_trade:
            hi, lo = high_arr[i + 1], low_arr[i + 1]
            if open_trade["side"] == "long":
                if lo <= open_trade["sl"]:
                    trades.append({**open_trade, "exit": open_trade["sl"],
                                   "pnl": open_trade["sl"] - open_trade["entry"],
                                   "result": "SL"})
                    open_trade = None
                elif hi >= open_trade["tp"]:
                    trades.append({**open_trade, "exit": open_trade["tp"],
                                   "pnl": open_trade["tp"] - open_trade["entry"],
                                   "result": "TP"})
                    open_trade = None
            else:
                if hi >= open_trade["sl"]:
                    trades.append({**open_trade, "exit": open_trade["sl"],
                                   "pnl": open_trade["entry"] - open_trade["sl"],
                                   "result": "SL"})
                    open_trade = None
                elif lo <= open_trade["tp"]:
                    trades.append({**open_trade, "exit": open_trade["tp"],
                                   "pnl": open_trade["entry"] - open_trade["tp"],
                                   "result": "TP"})
                    open_trade = None

        # Always advance prev_sig, even while a trade is open. Edges are a
        # property of the raw signal series, not of trade state.
        prev_sig = cur_sig

    if open_trade:
        last_close = close_arr[-1]
        if open_trade["side"] == "long":
            pnl = last_close - open_trade["entry"]
        else:
            pnl = open_trade["entry"] - last_close
        trades.append({**open_trade, "exit": last_close, "pnl": pnl, "result": "EOD"})

    return trades
