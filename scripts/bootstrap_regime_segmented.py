"""Phase B1 — regime-segmented K=5 walk-forward bootstrap.

Asks: "does any strategy have an edge inside a specific regime, even when
it fails flat bootstrap?" Plan reference: tasks/todo.md Phase B.

For each (strategy, symbol):
  1. Load Dukascopy (FX/metals) or ccxt-cached (crypto) OHLC data.
  2. Tag every bar with RegimeExt via RegimeDetector.tag_series.
  3. Run backtest_strategy through the same backtester used live.
  4. Tag each trade with its entry-bar regime (defensible: live gates on entry).
  5. Per regime: K=5 walk-forward inside the regime, pool OOS pnls, bootstrap PF CI.
  6. Gate: n_full >= 100 AND n_oos >= 30 AND p5 >= 1.0.

Scope this pass: shipped XAU (2), killed thin FX (3), killed crypto (3) — all 8
strategies compatible with backtest_strategy. Research shortlist (5 families)
deferred to bootstrap_regime_segmented_shortlist.py because each family has a
bespoke simulate() signature.
"""

from __future__ import annotations

import json
import os
import random
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.chdir(str(ROOT))

from forextrader.backtester import backtest_strategy
from forextrader.regime import RegimeDetector, RegimeExt
from forextrader.strategies import (
    ALL_STRATEGIES,
    EMACrossover,
    MTFPullback,
    RSIMeanReversion,
)

# ---- Config ----
K_FOLDS = 5
TRAIN_FRAC = 0.67
N_BOOTSTRAP = 2000
SEED = 42

MIN_REGIME_TRADES_FULL = 100  # cherry-pick guard
MIN_OOS_N = 30
MIN_FLOOR = 1.0

DATA_DIR = Path("data/dukascopy")
CRYPTO_CACHE = Path("data/crypto_cache")

_REGIMES = [
    RegimeExt.TRENDING_UP_HIGHVOL,
    RegimeExt.TRENDING_UP_LOWVOL,
    RegimeExt.TRENDING_DOWN_HIGHVOL,
    RegimeExt.TRENDING_DOWN_LOWVOL,
    RegimeExt.RANGING,
    RegimeExt.VOLATILE,
]


# ---- Stats helpers ----
def pf_of(pnls: list[float]) -> float:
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

    def pct(p: float) -> float:
        k = max(0, min(b - 1, int(round(p / 100 * (b - 1)))))
        return samples[k]

    return {
        "n": n,
        "pf": round(pf_of(pnls), 3),
        "p5": round(pct(5), 3),
        "p50": round(pct(50), 3),
        "p95": round(pct(95), 3),
    }


def k_fold_within_regime(
    trades: list[tuple[pd.Timestamp, float]],
    k: int = K_FOLDS,
    train_frac: float = TRAIN_FRAC,
) -> tuple[list[float], list[dict]]:
    """Trades are already filtered to a single regime. Sort by entry_time, split
    into k rolling slices, train_frac IS + remainder OOS per slice, pool OOS pnls.
    """
    if not trades:
        return [], []
    trades = sorted(trades, key=lambda t: t[0])
    n = len(trades)
    fold_size = n // k
    pooled: list[float] = []
    fold_stats: list[dict] = []
    if fold_size == 0:
        return [], []
    for i in range(k):
        start = i * fold_size
        end = n if i == k - 1 else (i + 1) * fold_size + (fold_size // 3)
        slice_ = trades[start:end]
        if len(slice_) < 5:
            continue
        split = int(len(slice_) * train_frac)
        oos = slice_[split:]
        if not oos:
            continue
        oos_pnls = [p for _, p in oos]
        pooled.extend(oos_pnls)
        fold_stats.append({
            "fold": i,
            "oos_n": len(oos),
            "oos_pf": round(pf_of(oos_pnls), 2),
            "oos_pnl": round(sum(oos_pnls), 1),
        })
    return pooled, fold_stats


# ---- Trade / regime tagging ----
def bucket_trades_by_entry_regime(
    trades: list[tuple[pd.Timestamp, float]],
    regime_series: pd.Series,
) -> dict[str, list[tuple[pd.Timestamp, float]]]:
    """Map each trade to the regime at its entry_time bar."""
    buckets: dict[str, list[tuple[pd.Timestamp, float]]] = defaultdict(list)
    # regime_series is indexed by bar timestamp. trades[*][0] are entry timestamps
    # which exactly match bar indices because backtest_strategy uses pc.index[bar_i]
    # as entry_time.
    for ts, pnl in trades:
        try:
            r = regime_series.loc[ts]
        except KeyError:
            continue
        buckets[r.value if hasattr(r, "value") else str(r)].append((ts, pnl))
    return buckets


# ---- Data loaders ----
def load_dukascopy(symbol: str, timeframe: str) -> pd.DataFrame:
    path = DATA_DIR / f"{symbol}_{timeframe}.parquet"
    if not path.exists():
        raise FileNotFoundError(path)
    df = pd.read_parquet(path).sort_index()
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    return df


def load_crypto(symbol: str, timeframe: str) -> pd.DataFrame:
    path = CRYPTO_CACHE / f"{symbol}_{timeframe}.parquet"
    if not path.exists():
        raise FileNotFoundError(
            f"{path} missing — run scripts/bootstrap_crypto_shipped.py first to populate cache."
        )
    df = pd.read_parquet(path).sort_index()
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    return df


# ---- Strategy instances ----
def make_retired_thin_fx() -> list[tuple[object, str, str]]:
    """Reconstruct the 3 thin-FX strategies retired 2026-04-14 with their
    grid-optimized params pre-cull (sourced from commit 573fb84).
    """
    return [
        (
            EMACrossover(
                fast=5, slow=21, sl_atr=1.5, tp_atr=3.0,
                trailing=False, allowed_symbols=["NZDUSD"],
            ),
            "NZDUSD", "H4",
        ),
        (
            RSIMeanReversion(
                oversold=25.0, overbought=75.0, sl_atr=1.5, tp_atr=2.5,
                trailing=False, allowed_symbols=["USDJPY"],
            ),
            "USDJPY", "H4",
        ),
        (
            RSIMeanReversion(
                oversold=30.0, overbought=75.0, sl_atr=0.75, tp_atr=1.5,
                trailing=False, allowed_symbols=["AUDUSD"],
            ),
            "AUDUSD", "H4",
        ),
    ]


def get_shipped_xau() -> list[tuple[object, str, str]]:
    picks = []
    for s in ALL_STRATEGIES:
        sym = (s.allowed_symbols or [None])[0]
        if sym == "XAUUSD":
            picks.append((s, sym, s.timeframe))
    return picks


def get_crypto() -> list[tuple[object, str, str]]:
    picks = []
    for s in ALL_STRATEGIES:
        sym = (s.allowed_symbols or [None])[0]
        if sym in ("BTCUSD", "ETHUSD", "SOLUSD"):
            picks.append((s, sym, s.timeframe))
    return picks


# ---- Per-strategy runner ----
def run_one(
    strat: object,
    symbol: str,
    timeframe: str,
    source: str,  # "dukascopy" | "crypto"
    detector: RegimeDetector,
) -> dict:
    t0 = time.time()
    if source == "dukascopy":
        df = load_dukascopy(symbol, timeframe)
        h4_df = None
        if isinstance(strat, MTFPullback):
            h4_df = load_dukascopy(symbol, "H4")
    else:  # crypto
        df = load_crypto(symbol, timeframe)
        h4_df = None
        if isinstance(strat, MTFPullback):
            h4_df = load_crypto(symbol, "H4")

    # Regime tag the full series (bar-by-bar).
    regime_series = detector.tag_series(df)

    # Generate trades (entry_time, pnl_pips).
    report = backtest_strategy(strat, df, symbol, h4_df=h4_df)
    trades = [(t.entry_time, t.pnl_pips) for t in report.trades]

    # Bucket by entry regime.
    buckets = bucket_trades_by_entry_regime(trades, regime_series)

    # Compute bar-counts per regime for denominator reporting.
    regime_bar_counts = {
        r.value: int((regime_series == r).sum()) for r in _REGIMES
    }

    # Per-regime bootstrap + walk-forward.
    per_regime: dict[str, dict] = {}
    for r in _REGIMES:
        rname = r.value
        rtrades = buckets.get(rname, [])
        n_full = len(rtrades)
        # Even if below floor, record so matrix is complete.
        base = {
            "regime": rname,
            "n_full": n_full,
            "bar_count": regime_bar_counts[rname],
        }
        if n_full < MIN_REGIME_TRADES_FULL:
            base.update({"verdict": "INSUFFICIENT_N", "passed": False})
            per_regime[rname] = base
            continue
        oos_pnls, folds = k_fold_within_regime(rtrades)
        boot = bootstrap_pf(oos_pnls)
        passed = (
            boot["n"] >= MIN_OOS_N
            and boot["p5"] >= MIN_FLOOR
            and n_full >= MIN_REGIME_TRADES_FULL
        )
        base.update({
            "n_oos": boot["n"],
            "pf": boot["pf"],
            "p5": boot["p5"],
            "p50": boot["p50"],
            "p95": boot["p95"],
            "folds": folds,
            "verdict": "PASS" if passed else "FAIL",
            "passed": bool(passed),
        })
        per_regime[rname] = base

    # Also bootstrap the flat (unsegmented) pnl as a baseline sanity line.
    flat_pnls = [p for _, p in trades]
    flat_boot = bootstrap_pf(flat_pnls) if flat_pnls else {"n": 0}

    elapsed = time.time() - t0
    return {
        "strategy": strat.__class__.__name__,
        "symbol": symbol,
        "timeframe": timeframe,
        "source": source,
        "bars": len(df),
        "date_range": f"{df.index[0]} -> {df.index[-1]}",
        "total_trades": len(trades),
        "flat_bootstrap": flat_boot,
        "regime_bars": regime_bar_counts,
        "regimes": per_regime,
        "elapsed_s": round(elapsed, 1),
    }


# ---- Main ----
def main() -> int:
    print(
        f"Phase B1 regime-segmented bootstrap — K={K_FOLDS} walk-forward, "
        f"{N_BOOTSTRAP} resamples, gate n_oos>={MIN_OOS_N} p5>={MIN_FLOOR} n_full>={MIN_REGIME_TRADES_FULL}",
        flush=True,
    )
    detector = RegimeDetector()

    all_specs: list[tuple[object, str, str, str]] = []
    # Priority 1: shipped XAU
    for s, sym, tf in get_shipped_xau():
        all_specs.append((s, sym, tf, "dukascopy"))
    # Priority 2: killed thin FX (reconstructed params)
    for s, sym, tf in make_retired_thin_fx():
        all_specs.append((s, sym, tf, "dukascopy"))
    # Priority 4: killed crypto
    for s, sym, tf in get_crypto():
        all_specs.append((s, sym, tf, "crypto"))

    print(f"\nStrategies to test: {len(all_specs)}", flush=True)
    for s, sym, tf, src in all_specs:
        print(f"  - {s.__class__.__name__:18s} {sym:7s} {tf}  [{src}]", flush=True)

    results = []
    for s, sym, tf, src in all_specs:
        print(
            f"\n=== {s.__class__.__name__} {sym} {tf} ({src}) ===",
            flush=True,
        )
        try:
            res = run_one(s, sym, tf, src, detector)
        except FileNotFoundError as e:
            print(f"  SKIP: {e}", flush=True)
            continue
        results.append(res)
        flat = res["flat_bootstrap"]
        print(
            f"  flat: n={flat.get('n', 0)} PF={flat.get('pf', 0):.2f} "
            f"floor={flat.get('p5', 0):.2f} (baseline, not gate)",
            flush=True,
        )
        header = f"  {'regime':<24} {'n_full':>7} {'bars':>8} {'n_oos':>6} {'PF':>6} {'floor':>6} {'verdict':>6}"
        print(header, flush=True)
        for rname in [r.value for r in _REGIMES]:
            pr = res["regimes"].get(rname, {})
            if pr.get("verdict") == "INSUFFICIENT_N":
                print(
                    f"  {rname:<24} {pr['n_full']:>7} {pr['bar_count']:>8} "
                    f"{'-':>6} {'-':>6} {'-':>6} {pr['verdict']:>6}",
                    flush=True,
                )
            elif "pf" in pr:
                print(
                    f"  {rname:<24} {pr['n_full']:>7} {pr['bar_count']:>8} "
                    f"{pr['n_oos']:>6} {pr['pf']:>6.2f} {pr['p5']:>6.2f} {pr['verdict']:>6}",
                    flush=True,
                )

    # Summary survivors.
    print("\n" + "=" * 80, flush=True)
    print("SURVIVORS (regime-specific edge passing gate):", flush=True)
    any_passed = False
    for res in results:
        for rname, pr in res["regimes"].items():
            if pr.get("passed"):
                any_passed = True
                print(
                    f"  + {res['strategy']:18s} {res['symbol']:7s}  "
                    f"{rname:<24}  n_oos={pr['n_oos']:3d} floor={pr['p5']:.2f} PF={pr['pf']:.2f}",
                    flush=True,
                )
    if not any_passed:
        print("  (none — regime segmentation rescued no strategy)", flush=True)

    out_path = Path("data/regime_segmented_results.json")
    out_path.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    print(f"\nSaved {len(results)} strategy results to {out_path}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
