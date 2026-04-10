"""
Grid-search optimizer for all strategy/symbol combos.

Pulls data from MT5 once, then runs thousands of parameter combos in-memory.
Outputs ranked results per combo with walk-forward OOS validation.

Usage: python scripts/optimize_all.py
"""

import sys
import os
import json
import itertools
from pathlib import Path
from dataclasses import asdict

# Project imports
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
os.chdir(str(Path(__file__).resolve().parent.parent))

from forextrader.config import load_config
from forextrader import mt5_bridge
from forextrader.backtester import (
    backtest_strategy, _precompute, walk_forward_test, compute_h4_trend_for_h1,
)
from forextrader.strategies import (
    EMACrossover, RSIMeanReversion, MTFPullback, Strategy,
)

# ── Configuration ────────────────────────────────────────────────────
BARS_H4 = 5000
BARS_H1 = 20000
TRAIN_RATIO = 0.67

# Targets to optimize — weak combos first, then boost solid ones
TARGETS = [
    # (symbol, strategy_class, timeframe, param_grid)
    ("NZDUSD", "EMA", "H4", {
        "fast": [5, 8, 13],
        "slow": [21, 34, 50],
        "sl_atr": [1.0, 1.5, 2.0, 2.5],
        "tp_atr": [2.0, 3.0, 4.0, 5.0],
        "trailing": [False, True],
    }),
    ("USDCAD", "EMA", "H4", {
        "fast": [5, 8, 13],
        "slow": [21, 34, 50],
        "sl_atr": [1.0, 1.5, 2.0, 2.5],
        "tp_atr": [2.0, 3.0, 4.0, 5.0],
        "trailing": [False, True],
    }),
    ("ETHUSD", "EMA", "H4", {
        "fast": [5, 8, 13],
        "slow": [21, 34],
        "sl_atr": [1.0, 1.5, 2.0, 2.5, 3.0],
        "tp_atr": [2.0, 3.0, 4.0, 5.0, 6.0],
        "session_filter": [False],
        "trailing": [False, True],
    }),
    ("USDJPY", "MTF", "H1", {
        "rsi_low": [30, 35, 40],
        "rsi_high": [60, 65, 70],
        "pullback_atr_dist": [1.0, 1.5, 2.0],
        "sl_atr": [0.75, 1.0, 1.5, 2.0],
        "tp_atr": [2.0, 3.0, 4.0],
        "trailing": [False, True],
    }),
    # Boost solid combos
    ("EURUSD", "EMA", "H4", {
        "fast": [5, 8, 13],
        "slow": [21, 34],
        "sl_atr": [1.0, 1.5, 2.0, 2.5],
        "tp_atr": [2.0, 3.0, 4.0, 5.0],
        "trailing": [False, True],
    }),
    ("GBPUSD", "EMA", "H4", {
        "fast": [5, 8, 13],
        "slow": [21, 34],
        "sl_atr": [1.0, 1.5, 2.0, 2.5],
        "tp_atr": [2.0, 3.0, 4.0, 5.0],
        "trailing": [False, True],
    }),
    ("AUDUSD", "RSI", "H4", {
        "oversold": [25, 30, 35],
        "overbought": [65, 70, 75],
        "sl_atr": [0.5, 0.75, 1.0, 1.5],
        "tp_atr": [1.5, 2.0, 2.5, 3.0],
        "trailing": [False, True],
    }),
    ("BTCUSD", "RSI", "H4", {
        "oversold": [25, 30, 35],
        "overbought": [65, 70, 75],
        "sl_atr": [0.5, 0.75, 1.0, 1.5],
        "tp_atr": [1.5, 2.0, 2.5, 3.0],
        "session_filter": [False],
        "trailing": [False, True],
    }),
    ("USDJPY", "RSI", "H4", {
        "oversold": [25, 30, 35],
        "overbought": [65, 70, 75],
        "sl_atr": [0.5, 0.75, 1.0, 1.5],
        "tp_atr": [1.5, 2.0, 2.5, 3.0],
        "trailing": [False, True],
    }),
    ("XAUUSD", "MTF", "H1", {
        "rsi_low": [25, 30, 35],
        "rsi_high": [60, 65, 70],
        "pullback_atr_dist": [1.0, 1.5, 2.0],
        "sl_atr": [1.0, 1.5, 2.0, 2.5],
        "tp_atr": [2.0, 3.0, 4.0, 5.0],
        "trailing": [False, True],
    }),
]


def make_strategy(stype: str, params: dict) -> Strategy:
    if stype == "EMA":
        return EMACrossover(
            fast=params.get("fast", 8),
            slow=params.get("slow", 21),
            sl_atr=params["sl_atr"],
            tp_atr=params["tp_atr"],
            trailing=params.get("trailing", False),
            session_filter=params.get("session_filter", True),
            volatility_filter=params.get("volatility_filter", True),
            atr_floor=params.get("atr_floor", 0.4),
            atr_ceil=params.get("atr_ceil", 2.5),
        )
    elif stype == "RSI":
        return RSIMeanReversion(
            oversold=params.get("oversold", 30),
            overbought=params.get("overbought", 70),
            sl_atr=params["sl_atr"],
            tp_atr=params["tp_atr"],
            trailing=params.get("trailing", False),
            session_filter=params.get("session_filter", True),
            volatility_filter=params.get("volatility_filter", True),
            atr_floor=params.get("atr_floor", 0.5),
            atr_ceil=params.get("atr_ceil", 3.0),
        )
    elif stype == "MTF":
        return MTFPullback(
            rsi_low=params.get("rsi_low", 35),
            rsi_high=params.get("rsi_high", 65),
            pullback_atr_dist=params.get("pullback_atr_dist", 1.5),
            sl_atr=params["sl_atr"],
            tp_atr=params["tp_atr"],
            trailing=params.get("trailing", False),
            session_filter=params.get("session_filter", True),
        )
    raise ValueError(f"Unknown strategy type: {stype}")


def grid_combos(param_grid: dict) -> list[dict]:
    keys = list(param_grid.keys())
    vals = [param_grid[k] for k in keys]
    return [dict(zip(keys, combo)) for combo in itertools.product(*vals)]


def score(pf: float, trades: int, pnl: float, dd: float) -> float:
    """Combined score: PF weight + trade count bonus - DD penalty."""
    if trades < 10 or pf <= 0:
        return -999
    trade_bonus = min(trades / 50, 1.0) * 5  # up to 5 pts for >= 50 trades
    dd_penalty = (dd / max(abs(pnl), 1)) * 2 if pnl > 0 else 10
    return pf * 10 + trade_bonus - dd_penalty


def main():
    cfg = load_config()
    if not mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path):
        print("Failed to connect to MT5")
        sys.exit(1)

    # Prefetch all data
    data_cache: dict[str, dict] = {}
    all_symbols = set()
    for sym, stype, tf, grid in TARGETS:
        all_symbols.add(sym)

    print(f"Fetching data for {len(all_symbols)} symbols...")
    for sym in all_symbols:
        mt5_bridge.symbol_select(sym)
        h4 = mt5_bridge.get_rates(sym, "H4", BARS_H4)
        h1 = mt5_bridge.get_rates(sym, "H1", BARS_H1)
        h4_pc = _precompute(h4) if not h4.empty and len(h4) > 260 else None
        h1_pc = _precompute(h1) if not h1.empty and len(h1) > 260 else None
        data_cache[sym] = {"h4": h4, "h1": h1, "h4_pc": h4_pc, "h1_pc": h1_pc}
        h4_bars = len(h4) if not h4.empty else 0
        h1_bars = len(h1) if not h1.empty else 0
        print(f"  {sym}: H4={h4_bars} bars, H1={h1_bars} bars")

    results_all = {}

    for sym, stype, tf, grid in TARGETS:
        combo_key = f"{stype}_{sym}"
        combos = grid_combos(grid)
        print(f"\n{'='*60}")
        print(f"Optimizing {stype} on {sym} ({tf}) — {len(combos)} combos")
        print(f"{'='*60}")

        cache = data_cache[sym]
        if tf == "H4":
            df = cache["h4"]
            pc = cache["h4_pc"]
            h4_arg = None
        else:
            df = cache["h1"]
            pc = cache["h1_pc"]
            h4_arg = cache["h4"]

        if pc is None or df.empty:
            print(f"  SKIP: no data for {sym} {tf}")
            continue

        scored: list[tuple[float, dict, dict]] = []
        for i, params in enumerate(combos):
            strat = make_strategy(stype, params)
            strat.allowed_symbols = [sym]

            try:
                wf = walk_forward_test(df, sym, strat, train_ratio=TRAIN_RATIO, h4_df=h4_arg)
            except Exception as e:
                continue

            oos = wf["out_of_sample"]
            oos_trades = oos["trades"]
            oos_pf = oos["profit_factor"]
            oos_pnl = oos["total_pnl"]
            oos_dd = oos.get("max_drawdown", 0)

            s = score(oos_pf, oos_trades, oos_pnl, oos_dd)
            scored.append((s, params, wf))

            if (i + 1) % 100 == 0:
                print(f"  ... {i+1}/{len(combos)}")

        scored.sort(key=lambda x: x[0], reverse=True)
        top = scored[:5]

        print(f"\n  Top 5 OOS results for {stype} {sym}:")
        print(f"  {'Params':50s} {'Trades':>6s} {'WR%':>6s} {'PnL':>10s} {'PF':>6s} {'DD':>8s} {'Score':>7s}")
        for s, params, wf in top:
            oos = wf["out_of_sample"]
            p_str = ", ".join(f"{k}={v}" for k, v in params.items())
            if len(p_str) > 50:
                p_str = p_str[:47] + "..."
            print(f"  {p_str:50s} {oos['trades']:6d} {oos['win_rate']:5.1f}% {oos['total_pnl']:+10.1f} {oos['profit_factor']:6.2f} {oos.get('max_drawdown',0):8.1f} {s:7.1f}")

        results_all[combo_key] = {
            "symbol": sym,
            "strategy_type": stype,
            "timeframe": tf,
            "total_combos": len(combos),
            "profitable_oos": sum(1 for s, _, _ in scored if s > 0),
            "top_5": [
                {
                    "params": params,
                    "oos": wf["out_of_sample"],
                    "is_": wf["in_sample"],
                    "score": round(s, 2),
                }
                for s, params, wf in top
            ],
        }

    mt5_bridge.disconnect()

    out_path = Path("data/optimization_full.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results_all, indent=2, default=str))
    print(f"\nResults saved to {out_path}")

    # Summary
    print(f"\n{'='*60}")
    print("OPTIMIZATION SUMMARY")
    print(f"{'='*60}")
    for key, res in results_all.items():
        top1 = res["top_5"][0] if res["top_5"] else None
        if top1:
            oos = top1["oos"]
            print(f"  {key:20s}: PF={oos['profit_factor']:.2f}  trades={oos['trades']}  PnL={oos['total_pnl']:+.1f}  score={top1['score']:.1f}")
        else:
            print(f"  {key:20s}: NO PROFITABLE COMBOS")


if __name__ == "__main__":
    main()
