"""Deep-n bootstrap PF using Dukascopy H4 history (~23 years).

Re-validates thin-n shipped strategies (RSI USDJPY/AUDUSD, EMA NZDUSD) against
a sample size 4-8x larger than the MT5 20k-bar window allows. Uses K-fold
walk-forward windows: split full series into K rolling OOS slices, run each
through the live backtester, pool per-trade PnLs, then bootstrap the pooled
sample.

Why pool: a single 33% holdout on 23-year data is still one window. K rolling
windows give K independent OOS samples to pool, which is statistically stronger
than one big bootstrap on a single window.

Gate: pooled-n >= 50 AND bootstrap floor >= 1.0. If a shipped strategy fails,
flag for retirement.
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
from forextrader.strategies import (
    ALL_STRATEGIES,
    EMACrossover,
    RSIMeanReversion,
    MTFPullback,
)

K_FOLDS = 5  # rolling OOS windows
TRAIN_FRAC = 0.67  # of each fold
N_BOOTSTRAP = 5000
SEED = 42
# López de Prado-style embargo: drop the first `EMBARGO_BARS` bars of each OOS
# slice so trades straddling the IS/OOS boundary can't leak labels across.
# Recommended: max(5, 2 * label_horizon_bars). Default 0 for backcompat.
EMBARGO_BARS = 0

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


def k_fold_oos_pnls(strategy, df, symbol, k=K_FOLDS, train_frac=TRAIN_FRAC,
                    embargo_bars: int = EMBARGO_BARS, h4_df=None):
    """Run K rolling walk-forward folds. Each fold uses train_frac for IS,
    remainder for OOS. Pools OOS pnls across folds.

    Folds advance by 1/k of the data. K=5 → folds at 0%, 20%, 40%, 60%, 80%.
    Within each fold, train_frac of the slice is IS, the rest is OOS.

    `embargo_bars` drops that many leading OOS bars to prevent trade-label
    leakage across the IS/OOS boundary (López de Prado). 0 = no embargo.
    """
    n = len(df)
    fold_size = n // k
    pooled = []
    fold_stats = []
    for i in range(k):
        start = i * fold_size
        end = n if i == k - 1 else (i + 1) * fold_size + (fold_size // 3)
        slice_df = df.iloc[start:end]
        if len(slice_df) < 500:
            continue
        split = int(len(slice_df) * train_frac)
        oos_start = min(split + max(0, embargo_bars), len(slice_df))
        oos = slice_df.iloc[oos_start:]
        if len(oos) == 0:
            continue
        h4_oos = None
        if h4_df is not None:
            oos_start_ts = oos.index[0]
            oos_end_ts = oos.index[-1]
            h4_oos = h4_df.loc[
                (h4_df.index >= oos_start_ts - pd.Timedelta(hours=100))
                & (h4_df.index <= oos_end_ts)
            ]
        report = backtest_strategy(strategy, oos, symbol, h4_df=h4_oos)
        fold_pnls = [t.pnl_pips for t in report.trades]
        pooled.extend(fold_pnls)
        fold_stats.append({
            "fold": i,
            "oos_n": len(fold_pnls),
            "oos_pf": round(pf_of(fold_pnls), 2),
            "oos_pnl": round(sum(fold_pnls), 1),
        })
    return pooled, fold_stats


def pick_thin_strategies():
    """Find shipped FX strategies with thin n that need deep validation."""
    picks = []
    for s in ALL_STRATEGIES:
        sym = (s.allowed_symbols or [None])[0]
        if isinstance(s, RSIMeanReversion) and sym in ("USDJPY", "AUDUSD"):
            picks.append((s, sym))
        elif isinstance(s, EMACrossover) and sym == "NZDUSD":
            picks.append((s, sym))
        elif isinstance(s, MTFPullback) and sym == "XAUUSD":
            picks.append((s, sym))  # control: known-robust, should still pass
    return picks


def main() -> int:
    if not DATA_DIR.exists():
        print(f"FATAL: {DATA_DIR} does not exist. Run scripts/fetch_dukascopy.py first.",
              flush=True)
        return 1

    picks = pick_thin_strategies()
    print(f"Deep bootstrap on {len(picks)} strategies (K={K_FOLDS}-fold walk-forward, "
          f"embargo={EMBARGO_BARS} bars):", flush=True)

    results = []
    for strat, symbol in picks:
        tf = getattr(strat, "timeframe", "H4")
        path = DATA_DIR / f"{symbol}_{tf}.parquet"
        if not path.exists():
            print(f"  SKIP {strat.name} {symbol}: missing {path}", flush=True)
            continue
        df = pd.read_parquet(path)
        df = df.sort_index()
        if df.index.tz is not None:
            df.index = df.index.tz_localize(None)

        h4_df = None
        if isinstance(strat, MTFPullback):
            h4_path = DATA_DIR / f"{symbol}_H4.parquet"
            if h4_path.exists():
                h4_df = pd.read_parquet(h4_path).sort_index()
                if h4_df.index.tz is not None:
                    h4_df.index = h4_df.index.tz_localize(None)

        pooled, folds = k_fold_oos_pnls(strat, df, symbol, h4_df=h4_df)
        boot = bootstrap_pf(pooled)
        passes = boot["n"] >= 50 and boot["p5"] >= 1.0

        results.append({
            "strategy": strat.name,
            "symbol": symbol,
            "bars": len(df),
            "date_range": f"{df.index[0]} → {df.index[-1]}",
            "k_folds": K_FOLDS,
            "embargo_bars": EMBARGO_BARS,
            "fold_stats": folds,
            **boot,
            "pass": passes,
        })

        flag = "PASS" if passes else "FAIL"
        print(
            f"  [{flag}] {strat.name:18s} {symbol:7s}  pooled_n={boot['n']:4d}  "
            f"PF={boot['pf']:5.2f}  floor={boot['p5']:5.2f}  median={boot['p50']:5.2f}",
            flush=True,
        )
        for f in folds:
            print(f"      fold{f['fold']}: n={f['oos_n']:3d} PF={f['oos_pf']:5.2f} pnl={f['oos_pnl']:+.0f}p",
                  flush=True)

    out = Path("data/bootstrap_pf_deep.json")
    out.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    print(f"\nSaved {len(results)} rows to {out}", flush=True)

    failures = [r for r in results if not r["pass"]]
    if failures:
        print("\n" + "=" * 80)
        print("STRATEGIES FAILING DEEP-N VALIDATION (consider retiring):")
        for r in failures:
            print(f"  - {r['strategy']} {r['symbol']}: floor={r['p5']:.2f} (<1.0) at n={r['n']}")
    else:
        print("\nAll thin strategies survived deep-n validation.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
