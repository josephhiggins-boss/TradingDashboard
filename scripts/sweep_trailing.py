"""Trailing-stop sweep for trend-following strategies.

Trailing machinery is fully built in backtester.py:609-634 and paper_tracker.py.
ALL_STRATEGIES entries hard-code trailing=False. This sweep clones the live
strategies with trailing=True across a grid and bootstraps each variant.

Scope: trend-following only (MTF_Pullback XAUUSD, EMA_Crossover NZDUSD,
DELTA20_ER XAUUSD). RSI mean-reversion excluded — trailing systematically
hurts MR edges.

Gate: variant must have (a) live_floor >= fixed_floor, and (b) live_floor >= 1.0.
"""

from __future__ import annotations

import copy
import json
import os
import random
import sys
from itertools import product
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.chdir(str(ROOT))

from forextrader.config import load_config
from forextrader import mt5_bridge
from forextrader.backtester import backtest_strategy
from forextrader.strategies import (
    ALL_STRATEGIES,
    EMACrossover,
    MTFPullback,
)
from forextrader.strategies_oxford import DeltaER

BARS_H1 = 20000
BARS_H4 = 20000
TRAIN_RATIO = 0.67
N_BOOTSTRAP = 2000
SEED = 42

ACTIVATION_GRID = [0.75, 1.0, 1.5]
DISTANCE_GRID = [1.0, 1.5, 2.0]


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
        "n": n,
        "pf": round(pf_of(pnls), 3),
        "p5": round(pct(5), 3),
        "p50": round(pct(50), 3),
        "p95": round(pct(95), 3),
    }


def pick_candidates():
    """Select trend strategies from ALL_STRATEGIES for trailing sweep."""
    picks = []
    for strat in ALL_STRATEGIES:
        sym = (strat.allowed_symbols or ["?"])[0]
        if isinstance(strat, MTFPullback) and sym == "XAUUSD":
            picks.append(("MTF_Pullback", "XAUUSD", strat))
        elif isinstance(strat, EMACrossover) and sym == "NZDUSD":
            picks.append(("EMA_Crossover", "NZDUSD", strat))
        elif isinstance(strat, DeltaER) and sym == "XAUUSD":
            picks.append(("DELTA20_ER", "XAUUSD", strat))
    return picks


def clone_with_trailing(strat, activation, distance):
    """Deep-copy strategy and enable trailing with given params."""
    new = copy.deepcopy(strat)
    new.trailing = True
    new.trail_activation_atr = activation
    new.trail_distance_atr = distance
    return new


def run_one(strat, df, symbol):
    split = int(len(df) * TRAIN_RATIO)
    df_oos = df.iloc[split:]
    report = backtest_strategy(strat, df_oos, symbol)
    pnls = [t.pnl_pips for t in report.trades]
    return bootstrap_pf(pnls), report.win_rate, report.total_pnl_pips


def main() -> int:
    cfg = load_config()
    if not mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path):
        print("FATAL: MT5 connect failed", flush=True)
        return 1

    picks = pick_candidates()
    print(f"Selected {len(picks)} trend strategies for trailing sweep:", flush=True)
    for name, sym, s in picks:
        print(f"  - {name} {sym} (tf={s.timeframe})", flush=True)

    # Fetch data per (symbol, timeframe) once
    data = {}
    for _, sym, strat in picks:
        key = (sym, strat.timeframe)
        if key in data:
            continue
        mt5_bridge.symbol_select(sym)
        bars = BARS_H1 if strat.timeframe == "H1" else BARS_H4
        df = mt5_bridge.get_rates(sym, strat.timeframe, bars)
        data[key] = df
        print(f"  {sym} {strat.timeframe}: {len(df) if not df.empty else 0} bars", flush=True)

    results = []
    for name, sym, strat in picks:
        df = data[(sym, strat.timeframe)]

        # Baseline (fixed exit)
        base_boot, base_wr, base_pnl = run_one(strat, df, sym)
        base_floor = base_boot["p5"]
        print(
            f"\n=== {name} {sym} ===  baseline: n={base_boot['n']} "
            f"PF={base_boot['pf']} floor={base_floor} pnl={base_pnl:+.0f}p",
            flush=True,
        )
        results.append({
            "strategy": name, "symbol": sym, "variant": "baseline",
            "activation_atr": None, "distance_atr": None,
            **base_boot, "win_rate": round(base_wr, 1),
            "total_pnl_pips": round(base_pnl, 1),
            "lift_pct": 0.0, "pass": base_floor >= 1.0,
        })

        # Trailing grid
        for act, dist in product(ACTIVATION_GRID, DISTANCE_GRID):
            variant = clone_with_trailing(strat, act, dist)
            boot, wr, pnl = run_one(variant, df, sym)
            floor = boot["p5"]
            lift_pct = ((floor - base_floor) / base_floor * 100) if base_floor > 0 else 0.0
            passes = floor >= max(base_floor, 1.0)
            results.append({
                "strategy": name, "symbol": sym, "variant": "trailing",
                "activation_atr": act, "distance_atr": dist,
                **boot, "win_rate": round(wr, 1),
                "total_pnl_pips": round(pnl, 1),
                "lift_pct": round(lift_pct, 1), "pass": passes,
            })
            flag = "PASS" if passes else "fail"
            print(
                f"  [{flag}] act={act} dist={dist}  n={boot['n']:4d}  PF={boot['pf']:5.2f}  "
                f"floor={floor:5.2f}  lift={lift_pct:+5.1f}%  pnl={pnl:+.0f}p",
                flush=True,
            )

    mt5_bridge.disconnect()

    out = Path("data/sweep_trailing.json")
    out.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    print(f"\nSaved {len(results)} rows to {out}", flush=True)

    print("\n" + "=" * 100)
    print("BEST TRAILING VARIANT PER STRATEGY (floor >= baseline AND floor >= 1.0)")
    print("=" * 100)
    by_strat = {}
    for r in results:
        if r["variant"] != "trailing" or not r["pass"]:
            continue
        k = (r["strategy"], r["symbol"])
        if k not in by_strat or r["p5"] > by_strat[k]["p5"]:
            by_strat[k] = r
    for (name, sym), r in by_strat.items():
        print(
            f"  PROMOTE: {name} {sym}  trailing=True  act={r['activation_atr']}  "
            f"dist={r['distance_atr']}  floor={r['p5']:.2f}  (lift {r['lift_pct']:+.1f}%)"
        )
    if not by_strat:
        print("  (no trailing variant beats baseline — do not promote)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
