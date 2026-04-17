"""Diagnostic: K=5 walk-forward on 22yr Dukascopy H1 for shipped XAU strategies.

Answers: do the shipped floors (MTFPullback 1.29, DeltaER 1.03) replicate on
22yr data with proper K=5 walk-forward? If not, the shipped floors are thin-window
artifacts from MT5 20k-bar data.

Key fix vs bootstrap_pf_deep.py: loads H1 (not H4), passes h4_df for MTFPullback.
"""

from __future__ import annotations

import json
import os
import random
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.chdir(str(ROOT))

from forextrader.backtester import backtest_strategy
from forextrader.strategies import ALL_STRATEGIES, MTFPullback

K_FOLDS = 5
TRAIN_FRAC = 0.67
N_BOOTSTRAP = 5000
SEED = 42
DATA_DIR = Path("data/dukascopy")


def pf_of(pnls):
    wins = sum(p for p in pnls if p > 0)
    losses = sum(-p for p in pnls if p < 0)
    return wins / losses if losses > 0 else (999.0 if wins > 0 else 0.0)


def bootstrap_pf(pnls, b=N_BOOTSTRAP, seed=SEED):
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
        "n": n, "pf": round(pf_of(pnls), 3),
        "p5": round(pct(5), 3), "p50": round(pct(50), 3), "p95": round(pct(95), 3),
    }


def load(symbol, tf):
    path = DATA_DIR / f"{symbol}_{tf}.parquet"
    df = pd.read_parquet(path).sort_index()
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    return df


def k_fold_oos(strat, h1, symbol, h4=None):
    n = len(h1)
    fold_size = n // K_FOLDS
    pooled = []
    fold_stats = []
    for i in range(K_FOLDS):
        start = i * fold_size
        end = n if i == K_FOLDS - 1 else (i + 1) * fold_size + (fold_size // 3)
        slice_h1 = h1.iloc[start:end]
        if len(slice_h1) < 500:
            continue
        split = int(len(slice_h1) * TRAIN_FRAC)
        oos_h1 = slice_h1.iloc[split:]
        if len(oos_h1) == 0:
            continue

        h4_oos = None
        if h4 is not None and isinstance(strat, MTFPullback):
            oos_start_ts = oos_h1.index[0]
            oos_end_ts = oos_h1.index[-1]
            h4_oos = h4.loc[
                (h4.index >= oos_start_ts - pd.Timedelta(hours=100))
                & (h4.index <= oos_end_ts)
            ]

        report = backtest_strategy(strat, oos_h1, symbol, h4_df=h4_oos)
        fold_pnls = [t.pnl_pips for t in report.trades]
        pooled.extend(fold_pnls)
        fold_stats.append({
            "fold": i,
            "oos_bars": len(oos_h1),
            "oos_n": len(fold_pnls),
            "oos_pf": round(pf_of(fold_pnls), 2) if fold_pnls else 0.0,
            "oos_pnl": round(sum(fold_pnls), 1) if fold_pnls else 0.0,
        })
    return pooled, fold_stats


def main() -> int:
    print("=== Diagnostic: K=5 walk-forward on 22yr Dukascopy H1 for shipped XAU ===\n",
          flush=True)

    h1 = load("XAUUSD", "H1")
    h4 = load("XAUUSD", "H4")
    print(f"XAUUSD H1: {len(h1)} bars  ({h1.index[0]} -> {h1.index[-1]})", flush=True)
    print(f"XAUUSD H4: {len(h4)} bars  ({h4.index[0]} -> {h4.index[-1]})\n", flush=True)

    xau_strats = []
    for s in ALL_STRATEGIES:
        sym = (s.allowed_symbols or [None])[0]
        if sym == "XAUUSD":
            xau_strats.append(s)

    results = []
    for strat in xau_strats:
        print(f"--- {strat.__class__.__name__} ({strat.name}) ---", flush=True)
        needs_h4 = isinstance(strat, MTFPullback)
        pooled, folds = k_fold_oos(strat, h1, "XAUUSD", h4 if needs_h4 else None)
        boot = bootstrap_pf(pooled)
        passes = boot["n"] >= 50 and boot["p5"] >= 1.0

        flag = "PASS" if passes else "FAIL"
        print(
            f"  [{flag}]  pooled_n={boot['n']:4d}  PF={boot['pf']:5.2f}  "
            f"floor={boot['p5']:5.2f}  median={boot['p50']:5.2f}",
            flush=True,
        )
        for f in folds:
            print(
                f"    fold{f['fold']}: bars={f['oos_bars']:5d} n={f['oos_n']:3d} "
                f"PF={f['oos_pf']:5.2f} pnl={f['oos_pnl']:+.0f}p",
                flush=True,
            )

        results.append({
            "strategy": strat.name,
            "class": strat.__class__.__name__,
            "needs_h4": needs_h4,
            **boot,
            "folds": folds,
            "pass": passes,
        })
        print(flush=True)

    # Also run full-series (no walk-forward) as comparison
    print("--- Full-series baseline (no walk-forward, all trades) ---", flush=True)
    for strat in xau_strats:
        needs_h4 = isinstance(strat, MTFPullback)
        report = backtest_strategy(strat, h1, "XAUUSD", h4_df=h4 if needs_h4 else None)
        pnls = [t.pnl_pips for t in report.trades]
        boot = bootstrap_pf(pnls)
        print(
            f"  {strat.__class__.__name__:18s}  n={boot['n']:5d}  PF={boot['pf']:5.2f}  "
            f"floor={boot['p5']:5.2f}  median={boot['p50']:5.2f}",
            flush=True,
        )
        results.append({
            "strategy": strat.name + "_full_series",
            "class": strat.__class__.__name__,
            **boot,
            "pass": boot["n"] >= 50 and boot["p5"] >= 1.0,
        })

    out = Path("data/diagnostic_xau_deep_wf.json")
    out.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    print(f"\nSaved to {out}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
