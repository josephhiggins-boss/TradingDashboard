"""Commodity transfer test for MTFPullback + DELTA20_ER (plan step 4, 2026-04-16).

Runs the two verified XAU strategies — unchanged parameters — on each of
XPT / Cu / WTI / XAG to see if the edge is a true cross-commodity regularity
or just a scaled copy of the XAU trade.

Promotion bar (all four must pass per (strategy, commodity) pair):
  1. pooled n >= 30 trades across K=5 walk-forward folds
  2. post-cost PF 90% CI floor (p5) >= 1.0
  3. beta-residual PF 90% CI floor (p5) >= 1.0
     - adjusted_return = cmd_pct_return - beta * xau_pct_return_over_same_window
     - beta = OLS slope of H1 log-return(commodity) on H1 log-return(XAU)
       over the full time-overlap window.
  4. entry-overlap vs the XAU book (MTF + DELTA20 entries combined) <= 25%
     within +-2 H1 bars.

Priority order: XPT, Cu, WTI, XAG.

Outputs:
  data/bootstrap_commodity_transfer.json
  tasks/logs/bootstrap_commodity_transfer.log (redirect when invoking)
"""

from __future__ import annotations

import json
import os
import random
import sys
import time
from copy import copy
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.chdir(str(ROOT))

from forextrader.backtester import backtest_strategy
from forextrader.instruments import get_pip_size, get_total_cost_pips
from forextrader.strategies import ALL_STRATEGIES, MTFPullback
from forextrader.strategies_oxford import DeltaER

K_FOLDS = 5
TRAIN_FRAC = 0.67
N_BOOTSTRAP = 5000
SEED = 42

DUKA_DIR = Path("data/dukascopy")
COMMODITIES = ["XPTUSD", "CUUSD", "WTIUSD", "XAGUSD"]
XAU = "XAUUSD"
OVERLAP_BARS = 2           # +-2 H1 bars
OVERLAP_CAP = 0.25         # 25% ceiling
MIN_N = 30
MIN_FLOOR = 1.0


# -------------------- helpers --------------------

def pf_of(pnls):
    w = sum(p for p in pnls if p > 0)
    l = sum(-p for p in pnls if p < 0)
    return w / l if l > 0 else (999.0 if w > 0 else 0.0)


def bootstrap_pf(pnls, b=N_BOOTSTRAP, seed=SEED):
    n = len(pnls)
    if n == 0:
        return {"n": 0, "pf": 0.0, "p5": 0.0, "p50": 0.0, "p95": 0.0}
    rng = random.Random(seed)
    samples = []
    for _ in range(b):
        r = [pnls[rng.randrange(n)] for _ in range(n)]
        samples.append(min(pf_of(r), 999.0))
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


def load_bars(symbol: str, tf: str) -> pd.DataFrame:
    path = DUKA_DIR / f"{symbol}_{tf}.parquet"
    if not path.exists():
        raise FileNotFoundError(path)
    df = pd.read_parquet(path)
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    return df.sort_index()


# -------------------- strategy cloning --------------------

def xau_mtf() -> MTFPullback:
    for s in ALL_STRATEGIES:
        if isinstance(s, MTFPullback) and s.allowed_symbols == ["XAUUSD"]:
            return s
    raise RuntimeError("XAU MTFPullback not found in ALL_STRATEGIES")


def xau_delta() -> DeltaER:
    for s in ALL_STRATEGIES:
        if isinstance(s, DeltaER) and s.allowed_symbols == ["XAUUSD"]:
            return s
    raise RuntimeError("XAU DeltaER not found in ALL_STRATEGIES")


def clone_for_symbol(strat, symbol: str):
    """Shallow-copy strategy instance, swap allowed_symbols to target commodity.
    Keeps every other param identical to the XAU-verified instance.
    """
    c = copy(strat)
    c.allowed_symbols = [symbol]
    if isinstance(c, MTFPullback):
        c._h4_trend = {}   # fresh per-symbol trend cache
    return c


# -------------------- K-fold walk-forward --------------------

def k_fold_trades(strategy, df: pd.DataFrame, symbol: str, h4_df=None, k=K_FOLDS, train_frac=TRAIN_FRAC):
    """Return list of TradeResult objects pooled across OOS halves of K rolling folds."""
    n = len(df)
    fold_size = n // k
    pooled_trades = []
    fold_stats = []
    for i in range(k):
        start = i * fold_size
        end = n if i == k - 1 else (i + 1) * fold_size + (fold_size // 3)
        slice_h1 = df.iloc[start:end]
        if len(slice_h1) < 500:
            continue
        split = int(len(slice_h1) * train_frac)
        oos_h1 = slice_h1.iloc[split:]

        h4_slice = None
        if h4_df is not None:
            t0, t1 = oos_h1.index[0], oos_h1.index[-1]
            h4_slice = h4_df.loc[(h4_df.index >= t0) & (h4_df.index <= t1)]

        report = backtest_strategy(strategy, oos_h1, symbol, h4_df=h4_slice)
        pooled_trades.extend(report.trades)
        fold_pnls = [t.pnl_pips for t in report.trades]
        fold_stats.append({
            "fold": i,
            "oos_bars": len(oos_h1),
            "oos_n": len(fold_pnls),
            "oos_pf": round(pf_of(fold_pnls), 2),
            "oos_pnl": round(sum(fold_pnls), 1),
        })
    return pooled_trades, fold_stats


# -------------------- beta-residual --------------------

def full_sample_beta(cmd_h1: pd.DataFrame, xau_h1: pd.DataFrame) -> tuple[float, int]:
    """OLS beta of H1 log-returns (commodity on XAU) over full overlap window."""
    c = np.log(cmd_h1["close"]).diff().dropna()
    x = np.log(xau_h1["close"]).diff().dropna()
    merged = pd.concat([c.rename("c"), x.rename("x")], axis=1, join="inner").dropna()
    if len(merged) < 500:
        return 0.0, len(merged)
    cov = float(np.cov(merged["c"], merged["x"])[0, 1])
    var_x = float(np.var(merged["x"]))
    beta = cov / var_x if var_x > 0 else 0.0
    return beta, len(merged)


def adjusted_returns(trades, cmd_h1: pd.DataFrame, xau_h1: pd.DataFrame, beta: float) -> list[float]:
    """Per-trade residual return = cmd_pct_return - beta * xau_pct_return_over_window.
    cmd_pct_return is the post-cost return derived from the trade's signed exit-minus-entry
    move (cost_pips already deducted in pnl_pips inside the backtester).
    """
    # Map timestamps to int positions for xau prices we can look up at/around
    xau_close = xau_h1["close"]
    cmd_close = cmd_h1["close"]

    def xau_px_at(ts):
        # Nearest XAU bar at or before ts; skip if outside XAU range.
        idx = xau_close.index.searchsorted(ts, side="right") - 1
        if idx < 0 or idx >= len(xau_close):
            return None
        return float(xau_close.iloc[idx])

    out = []
    for t in trades:
        e_px = float(t.entry_price)
        x_px = float(t.exit_price)
        cmd_ret = ((x_px - e_px) / e_px) if t.side.value == "BUY" else ((e_px - x_px) / e_px)
        # Deduct cost once (cmd_ret is derived from gross entry/exit prices).
        cost_pct = (get_total_cost_pips(t.symbol) * get_pip_size(t.symbol)) / e_px
        cmd_ret_post = cmd_ret - cost_pct

        xau_entry = xau_px_at(t.entry_time)
        xau_exit = xau_px_at(t.exit_time)
        if xau_entry is None or xau_exit is None or xau_entry <= 0:
            continue
        xau_ret = (xau_exit - xau_entry) / xau_entry
        out.append(cmd_ret_post - beta * xau_ret)
    return out


# -------------------- entry overlap --------------------

def xau_reference_entries(start_ts, end_ts, h4_xau: pd.DataFrame, h1_xau: pd.DataFrame) -> set:
    """Union of entry timestamps from both XAU strategies over [start,end]."""
    mask_h1 = (h1_xau.index >= start_ts) & (h1_xau.index <= end_ts)
    mask_h4 = (h4_xau.index >= start_ts) & (h4_xau.index <= end_ts)
    h1 = h1_xau.loc[mask_h1]
    h4 = h4_xau.loc[mask_h4]
    entries: set = set()
    mtf = xau_mtf()
    delta = xau_delta()
    for strat, h4_arg in [(mtf, h4), (delta, None)]:
        r = backtest_strategy(strat, h1, XAU, h4_df=h4_arg)
        for t in r.trades:
            entries.add(t.entry_time)
    return entries


def overlap_frac(cmd_entries, xau_entries, bars=OVERLAP_BARS) -> float:
    if not cmd_entries:
        return 0.0
    xau_sorted = sorted(xau_entries)
    xau_arr = np.array([pd.Timestamp(x).value for x in xau_sorted], dtype=np.int64)
    tol = bars * int(pd.Timedelta(hours=1).value)
    hits = 0
    for ts in cmd_entries:
        v = pd.Timestamp(ts).value
        k = xau_arr.searchsorted(v)
        # check neighbours
        near = False
        for j in (k - 1, k):
            if 0 <= j < len(xau_arr) and abs(xau_arr[j] - v) <= tol:
                near = True
                break
        if near:
            hits += 1
    return hits / len(cmd_entries)


# -------------------- runner --------------------

def evaluate(strategy, symbol: str, cmd_h1: pd.DataFrame, cmd_h4: pd.DataFrame,
             xau_h1: pd.DataFrame, xau_h4: pd.DataFrame) -> dict:
    tf = strategy.timeframe
    assert tf == "H1"
    h4 = cmd_h4 if isinstance(strategy, MTFPullback) else None

    t0 = time.time()
    trades, folds = k_fold_trades(strategy, cmd_h1, symbol, h4_df=h4)
    pnls = [t.pnl_pips for t in trades]
    boot = bootstrap_pf(pnls)

    # beta-residual (full overlap window)
    start_ts, end_ts = cmd_h1.index[0], cmd_h1.index[-1]
    xau_h1_win = xau_h1.loc[(xau_h1.index >= start_ts) & (xau_h1.index <= end_ts)]
    xau_h4_win = xau_h4.loc[(xau_h4.index >= start_ts) & (xau_h4.index <= end_ts)]
    beta, n_beta = full_sample_beta(cmd_h1, xau_h1_win)
    adj = adjusted_returns(trades, cmd_h1, xau_h1, beta)
    adj_boot = bootstrap_pf(adj)

    # entry-overlap vs XAU book
    xau_entries = xau_reference_entries(start_ts, end_ts, xau_h4_win, xau_h1_win)
    cmd_entries = [t.entry_time for t in trades]
    ovlp = overlap_frac(cmd_entries, xau_entries)

    pass_n = boot["n"] >= MIN_N
    pass_pf = boot["p5"] >= MIN_FLOOR
    pass_beta = adj_boot["p5"] >= MIN_FLOOR
    pass_ovlp = ovlp <= OVERLAP_CAP
    all_pass = pass_n and pass_pf and pass_beta and pass_ovlp

    return {
        "strategy": strategy.__class__.__name__,
        "symbol": symbol,
        "timeframe": tf,
        "bars_h1": len(cmd_h1),
        "date_range": f"{cmd_h1.index[0]} -> {cmd_h1.index[-1]}",
        "k_folds": K_FOLDS,
        "fold_stats": folds,
        "pooled": boot,
        "beta": {"value": round(beta, 4), "n_pairs": int(n_beta)},
        "adjusted": adj_boot,
        "overlap_vs_xau_pct": round(ovlp * 100, 2),
        "xau_ref_entries": len(xau_entries),
        "cmd_entries": len(cmd_entries),
        "gates": {
            "n>=30": bool(pass_n),
            "pf_floor>=1.0": bool(pass_pf),
            "beta_floor>=1.0": bool(pass_beta),
            "overlap<=25%": bool(pass_ovlp),
        },
        "pass": bool(all_pass),
        "elapsed_s": round(time.time() - t0, 1),
    }


def main() -> int:
    print(f"Commodity transfer (K={K_FOLDS}-fold, post-cost; "
          f"+beta-residual and entry-overlap gates)\n", flush=True)
    print("Loading XAU reference bars...", flush=True)
    xau_h1 = load_bars(XAU, "H1")
    xau_h4 = load_bars(XAU, "H4")
    print(f"  XAU H1: {len(xau_h1)} bars  {xau_h1.index[0]} .. {xau_h1.index[-1]}", flush=True)
    print(f"  XAU H4: {len(xau_h4)} bars  {xau_h4.index[0]} .. {xau_h4.index[-1]}", flush=True)

    xau_mtf_ref = xau_mtf()
    xau_delta_ref = xau_delta()
    print(f"  cloning MTF from {xau_mtf_ref!r}", flush=True)
    print(f"  cloning DeltaER from {xau_delta_ref!r}", flush=True)

    results = []
    for sym in COMMODITIES:
        print(f"\n=== {sym} ===", flush=True)
        cmd_h1 = load_bars(sym, "H1")
        cmd_h4 = load_bars(sym, "H4")
        print(f"  H1: {len(cmd_h1)} bars  {cmd_h1.index[0]} .. {cmd_h1.index[-1]}", flush=True)
        print(f"  H4: {len(cmd_h4)} bars  {cmd_h4.index[0]} .. {cmd_h4.index[-1]}", flush=True)

        for base in [xau_mtf_ref, xau_delta_ref]:
            cloned = clone_for_symbol(base, sym)
            r = evaluate(cloned, sym, cmd_h1, cmd_h4, xau_h1, xau_h4)
            results.append(r)
            p = r["pooled"]; a = r["adjusted"]
            flag = "PASS" if r["pass"] else "FAIL"
            print(
                f"  [{flag}] {r['strategy']:12s} n={p['n']:4d} PF={p['pf']:5.2f} "
                f"floor={p['p5']:5.2f} | beta={r['beta']['value']:+.3f} "
                f"adj_floor={a['p5']:5.2f} | overlap={r['overlap_vs_xau_pct']:5.1f}% "
                f"({r['elapsed_s']:.0f}s)",
                flush=True,
            )
            for f in r["fold_stats"]:
                print(f"      fold{f['fold']}: bars={f['oos_bars']:5d} "
                      f"n={f['oos_n']:3d} PF={f['oos_pf']:5.2f} pnl={f['oos_pnl']:+.0f}p",
                      flush=True)

    out = Path("data/bootstrap_commodity_transfer.json")
    out.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    print(f"\nSaved {len(results)} rows to {out}", flush=True)

    print("\n" + "=" * 80, flush=True)
    winners = [r for r in results if r["pass"]]
    losers = [r for r in results if not r["pass"]]
    if winners:
        print("CANDIDATES (passed all 4 gates; promote to ALL_STRATEGIES + verify):")
        for r in winners:
            print(f"  + {r['strategy']} {r['symbol']}: "
                  f"pf_floor={r['pooled']['p5']:.2f} "
                  f"adj_floor={r['adjusted']['p5']:.2f} "
                  f"overlap={r['overlap_vs_xau_pct']:.1f}% n={r['pooled']['n']}")
    if losers:
        print("KILLS:")
        for r in losers:
            failed = [k for k, v in r["gates"].items() if not v]
            print(f"  - {r['strategy']} {r['symbol']}: failed {failed}  "
                  f"(pf_floor={r['pooled']['p5']:.2f} adj_floor={r['adjusted']['p5']:.2f} "
                  f"overlap={r['overlap_vs_xau_pct']:.1f}% n={r['pooled']['n']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
