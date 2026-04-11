"""
Bootstrap profit factor confidence intervals for currently-active strategies.

Motivation: after the grid-optimize pass, several strategies have headline PFs
of 2.5-8.5 but on only 10-15 OOS trades. Single-point PF from small samples is
noisy — one lucky trade can move PF from 2.0 to 8.0. Bootstrap resampling
quantifies that uncertainty.

Method:
1. Run backtest on the OOS window (same 67/33 split as grid-optimize).
2. Extract per-trade pnl_pips.
3. Resample n trades with replacement, compute PF, repeat B times.
4. Report p5 / p50 / p95 of resampled PF distribution.

Strategies with a 90% CI lower bound below 1.0 are not reliably profitable
given their current sample size — even if the point estimate looks great.

Output: data/bootstrap_pf.json (on E: drive).
"""

import sys
import os
import json
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.chdir(str(ROOT))

from forextrader.config import load_config
from forextrader import mt5_bridge
from forextrader.backtester import backtest_strategy, _precompute
from forextrader.strategies import (
    ALL_STRATEGIES,
    EMACrossover,
    RSIMeanReversion,
    MTFPullback,
)

BARS_H4 = 5000
BARS_H1 = 20000
TRAIN_RATIO = 0.67
N_BOOTSTRAP = 2000
SEED = 42

# Crypto symbols routed through binance_bridge — skip for now (need separate data path)
SKIP_SYMBOLS = {"BTCUSD", "ETHUSD", "SOLUSD"}


def pf_of(pnls: list[float]) -> float:
    wins = sum(p for p in pnls if p > 0)
    losses = sum(-p for p in pnls if p < 0)
    if losses <= 0:
        return float("inf") if wins > 0 else 0.0
    return wins / losses


def bootstrap_pf(pnls: list[float], b: int = N_BOOTSTRAP, seed: int = SEED) -> dict:
    n = len(pnls)
    if n == 0:
        return {"n": 0, "pf_point": 0.0, "p5": 0.0, "p50": 0.0, "p95": 0.0,
                "pct_below_1": 100.0}
    rng = random.Random(seed)
    samples = []
    for _ in range(b):
        resampled = [pnls[rng.randrange(n)] for _ in range(n)]
        pf = pf_of(resampled)
        # Cap infs for percentile math (very high PF happens when a resample has no losers)
        if pf == float("inf"):
            pf = 999.0
        samples.append(pf)
    samples.sort()

    def pct(p: float) -> float:
        k = max(0, min(b - 1, int(round(p / 100 * (b - 1)))))
        return samples[k]

    below_1 = sum(1 for s in samples if s < 1.0) / b * 100
    return {
        "n": n,
        "pf_point": round(pf_of(pnls), 2),
        "p5": round(pct(5), 2),
        "p50": round(pct(50), 2),
        "p95": round(pct(95), 2),
        "pct_below_1": round(below_1, 1),
    }


def get_tf(strat) -> str:
    return getattr(strat, "timeframe", "H4")


def main():
    cfg = load_config()
    if not mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path):
        print("FATAL: MT5 connect failed", flush=True)
        sys.exit(1)

    # Targets: every strategy whose symbol is not crypto
    targets = []
    for strat in ALL_STRATEGIES:
        syms = [s for s in (strat.allowed_symbols or []) if s not in SKIP_SYMBOLS]
        if not syms:
            continue
        for sym in syms:
            targets.append((strat, sym))

    print(f"Bootstrapping {len(targets)} strategy/symbol pairs...", flush=True)

    # Cache H4 + H1 per symbol
    all_syms = sorted({s for _, s in targets})
    data_cache = {}
    for sym in all_syms:
        mt5_bridge.symbol_select(sym)
        h4 = mt5_bridge.get_rates(sym, "H4", BARS_H4)
        h1 = mt5_bridge.get_rates(sym, "H1", BARS_H1)
        data_cache[sym] = {"h4": h4, "h1": h1}
        print(f"  {sym}: H4={len(h4) if not h4.empty else 0}, H1={len(h1) if not h1.empty else 0}",
              flush=True)

    results = []
    for strat, sym in targets:
        tf = get_tf(strat)
        cache = data_cache[sym]
        df = cache["h4"] if tf == "H4" else cache["h1"]
        h4_arg = cache["h4"] if isinstance(strat, MTFPullback) else None

        if df.empty or len(df) < 400:
            print(f"  SKIP {strat.name} {sym}: insufficient data", flush=True)
            continue

        # OOS window only (matches walk-forward OOS)
        split = int(len(df) * TRAIN_RATIO)
        df_oos = df.iloc[split:]
        h4_oos = None
        if h4_arg is not None:
            h4_split = int(len(h4_arg) * TRAIN_RATIO)
            h4_oos = h4_arg.iloc[h4_split:]

        try:
            report = backtest_strategy(strat, df_oos, sym, h4_df=h4_oos)
        except Exception as e:
            print(f"  ERROR {strat.name} {sym}: {e}", flush=True)
            continue

        pnls = [t.pnl_pips for t in report.trades]
        boot = bootstrap_pf(pnls)

        row = {
            "strategy": strat.name,
            "symbol": sym,
            "timeframe": tf,
            "oos_period": f"{df_oos.index[0].date()} → {df_oos.index[-1].date()}",
            **boot,
            "win_rate": round(report.win_rate, 1),
            "total_pnl_pips": round(report.total_pnl_pips, 1),
        }
        results.append(row)
        print(
            f"  {strat.name:20s} {sym:7s} n={boot['n']:3d} "
            f"PF={boot['pf_point']:.2f}  90% CI [{boot['p5']:.2f}, {boot['p95']:.2f}]  "
            f"P(PF<1)={boot['pct_below_1']:.0f}%",
            flush=True,
        )

    mt5_bridge.disconnect()

    out = Path("data/bootstrap_pf.json")
    out.write_text(json.dumps(results, indent=2, default=str))
    print(f"\nSaved {len(results)} rows to {out}", flush=True)

    # Summary: rank by lower-bound PF (the honest metric)
    print("\n" + "=" * 80)
    print("RANKED BY 5% LOWER BOUND (honest floor on PF)")
    print("=" * 80)
    ranked = sorted(results, key=lambda r: r["p5"], reverse=True)
    for r in ranked:
        flag = "" if r["p5"] >= 1.0 else "  <-- CI crosses 1.0"
        print(
            f"  {r['strategy']:20s} {r['symbol']:7s} "
            f"point={r['pf_point']:5.2f}  "
            f"floor={r['p5']:5.2f}  n={r['n']:3d}{flag}"
        )


if __name__ == "__main__":
    main()
