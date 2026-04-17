"""Re-bootstrap the 3 shipped crypto strategies through the corrected framework.

Post commit 7846b41 (entry-semantics fix), runs the exact strategy instances
from ALL_STRATEGIES for BTCUSD / ETHUSD / SOLUSD through the same K=5
walk-forward bootstrap used for the deep-n FX re-validation — but on crypto
spot H1/H4 data fetched via public ccxt (no API keys needed).

Gate (per plan 2026-04-16):
  - n >= 30 pooled trades across folds
  - 90% CI floor (bootstrap p5) >= 1.0, cost-deducted

Survivors get verified=True, capital_weight=1.0 in _VERIFIED_ALLOCATIONS.
Kills stay at (False, 0.0) and get a demotion entry in tasks/.
"""

from __future__ import annotations

import json
import os
import random
import sys
import time
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.chdir(str(ROOT))

from forextrader.backtester import backtest_strategy
from forextrader.strategies import (
    ALL_STRATEGIES,
    EMACrossover,
    MTFPullback,
    RSIMeanReversion,
)

K_FOLDS = 5
TRAIN_FRAC = 0.67
N_BOOTSTRAP = 5000
SEED = 42

CACHE_DIR = Path("data/crypto_cache")
CACHE_DIR.mkdir(exist_ok=True, parents=True)

# Maps ForexTrader internal symbol to ccxt spot symbol + earliest feasible
# start (Binance spot listings).
SYMBOL_MAP = {
    "BTCUSD": ("BTC/USDT", "2017-08-17T00:00:00Z"),
    "ETHUSD": ("ETH/USDT", "2017-08-17T00:00:00Z"),
    "SOLUSD": ("SOL/USDT", "2020-08-11T00:00:00Z"),
}

TF_MS = {"H1": 60 * 60 * 1000, "H4": 4 * 60 * 60 * 1000}
CCXT_TF = {"H1": "1h", "H4": "4h"}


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


def fetch_crypto(symbol: str, timeframe: str) -> pd.DataFrame:
    """Spot OHLCV via ccxt.binance public REST. Cached to parquet."""
    cache = CACHE_DIR / f"{symbol}_{timeframe}.parquet"
    if cache.exists():
        df = pd.read_parquet(cache)
        print(f"  [{symbol} {timeframe}] cache: {len(df)} bars "
              f"{df.index.min()} .. {df.index.max()}", flush=True)
        return df

    import ccxt
    ccxt_sym, since_iso = SYMBOL_MAP[symbol]
    tf_ms = TF_MS[timeframe]
    ex = ccxt.binance({"enableRateLimit": True})
    since = ex.parse8601(since_iso)
    bars = []
    limit = 1000  # Binance public REST klines hard cap
    while True:
        try:
            b = ex.fetch_ohlcv(ccxt_sym, CCXT_TF[timeframe], since=since, limit=limit)
        except Exception as e:
            print(f"  [{symbol} {timeframe}] fetch error: {e}; retry in 3s", flush=True)
            time.sleep(3)
            continue
        if not b:
            break
        bars.extend(b)
        last_ts = b[-1][0]
        next_since = last_ts + tf_ms
        # Stop when we've caught up to "now" (no more future bars available)
        if next_since >= ex.milliseconds():
            break
        since = next_since
        time.sleep(0.15)
    df = pd.DataFrame(bars, columns=["ts", "open", "high", "low", "close", "volume"])
    df["timestamp"] = pd.to_datetime(df["ts"], unit="ms")
    df = df.drop(columns="ts").drop_duplicates(subset="timestamp").set_index("timestamp").sort_index()
    df.to_parquet(cache)
    print(f"  [{symbol} {timeframe}] fetched {len(df)} bars "
          f"{df.index.min()} .. {df.index.max()}", flush=True)
    return df


def k_fold_oos_pnls(strategy, df, symbol, h4_df=None, k=K_FOLDS, train_frac=TRAIN_FRAC):
    """K rolling walk-forward folds. Pools OOS pnls across folds.

    Mirrors bootstrap_pf_deep.k_fold_oos_pnls but passes h4_df slices for
    MTFPullback.
    """
    n = len(df)
    fold_size = n // k
    pooled = []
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
            # Match H4 slice to H1 OOS time window so MTFPullback has aligned trend.
            t0 = oos_h1.index[0]
            t1 = oos_h1.index[-1]
            h4_slice = h4_df.loc[(h4_df.index >= t0) & (h4_df.index <= t1)]

        report = backtest_strategy(strategy, oos_h1, symbol, h4_df=h4_slice)
        fold_pnls = [t.pnl_pips for t in report.trades]
        pooled.extend(fold_pnls)
        fold_stats.append({
            "fold": i,
            "oos_bars": len(oos_h1),
            "oos_n": len(fold_pnls),
            "oos_pf": round(pf_of(fold_pnls), 2),
            "oos_pnl": round(sum(fold_pnls), 1),
        })
    return pooled, fold_stats


def pick_crypto_strategies():
    """Return list of (strategy_instance, symbol, needs_h4_df) for the 3 crypto strategies."""
    picks = []
    for s in ALL_STRATEGIES:
        sym = (s.allowed_symbols or [None])[0]
        if sym not in ("BTCUSD", "ETHUSD", "SOLUSD"):
            continue
        needs_h4 = isinstance(s, MTFPullback)
        picks.append((s, sym, needs_h4))
    return picks


def main() -> int:
    print(f"Crypto re-bootstrap (K={K_FOLDS}-fold walk-forward, post-cost, floor>=1.0, n>=30)\n",
          flush=True)

    picks = pick_crypto_strategies()
    print(f"Strategies to re-validate: {len(picks)}", flush=True)
    for s, sym, needs_h4 in picks:
        print(f"  - {s.__class__.__name__} {sym} ({s.timeframe}) "
              f"verified={s.verified} weight={s.capital_weight}", flush=True)

    print("\nFetching data...", flush=True)
    # Collect unique (symbol, timeframe) needs
    needed = set()
    for s, sym, needs_h4 in picks:
        needed.add((sym, s.timeframe))
        if needs_h4:
            needed.add((sym, "H4"))
    data = {}
    for sym, tf in sorted(needed):
        data[(sym, tf)] = fetch_crypto(sym, tf)

    print("\nRunning K-fold bootstrap...\n", flush=True)
    results = []
    for strat, symbol, needs_h4 in picks:
        tf = strat.timeframe
        df = data[(symbol, tf)]
        h4 = data.get((symbol, "H4")) if needs_h4 else None

        t0 = time.time()
        pooled, folds = k_fold_oos_pnls(strat, df, symbol, h4_df=h4)
        boot = bootstrap_pf(pooled)
        passes = boot["n"] >= 30 and boot["p5"] >= 1.0

        results.append({
            "strategy": strat.__class__.__name__,
            "symbol": symbol,
            "timeframe": tf,
            "bars": len(df),
            "date_range": f"{df.index[0]} -> {df.index[-1]}",
            "k_folds": K_FOLDS,
            "fold_stats": folds,
            **boot,
            "pass": bool(passes),
            "promotion_bar": {"min_n": 30, "min_floor": 1.0},
        })

        flag = "PASS" if passes else "FAIL"
        print(
            f"[{flag}] {strat.__class__.__name__:18s} {symbol:6s} {tf}  "
            f"pooled_n={boot['n']:4d}  PF={boot['pf']:5.2f}  "
            f"floor={boot['p5']:5.2f}  median={boot['p50']:5.2f}  "
            f"({time.time()-t0:.0f}s)",
            flush=True,
        )
        for f in folds:
            print(f"    fold{f['fold']}: bars={f['oos_bars']:5d} "
                  f"n={f['oos_n']:3d} PF={f['oos_pf']:5.2f} pnl={f['oos_pnl']:+.0f}p",
                  flush=True)

    out = Path("data/bootstrap_crypto_shipped.json")
    out.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    print(f"\nSaved {len(results)} rows to {out}", flush=True)

    print("\n" + "=" * 80, flush=True)
    survivors = [r for r in results if r["pass"]]
    kills = [r for r in results if not r["pass"]]
    if survivors:
        print("SURVIVORS (flip to verified=True, capital_weight=1.0):")
        for r in survivors:
            print(f"  + {r['strategy']} {r['symbol']}: "
                  f"floor={r['p5']:.2f} n={r['n']} PF={r['pf']:.2f}")
    if kills:
        print("KILLS (remain capital_weight=0.0; log in tasks/):")
        for r in kills:
            print(f"  - {r['strategy']} {r['symbol']}: "
                  f"floor={r['p5']:.2f} n={r['n']} PF={r['pf']:.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
