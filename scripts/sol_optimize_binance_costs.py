"""SOLUSD strategy optimizer with Binance Futures cost assumptions.

Binance Futures SOL/USDT:
  - Spread: ~$0.01 = 0.01 pips (1 pip = $1 for SOL)
  - Taker fee: 0.04% of ~$150 = ~$0.06 = 0.06 pips per side
  - Round-trip: ~0.14 pips  (vs 2.0 pips on MT5 CFD)

We monkey-patch get_total_cost_pips to use Binance-level costs for SOLUSD,
then run the same grid search + walk-forward.
"""
from __future__ import annotations

import json
import logging
import sys
from itertools import product
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import pandas as pd

# Monkey-patch cost function BEFORE importing backtester
import forextrader.instruments as instruments

_orig_cost = instruments.get_total_cost_pips

def _binance_cost(symbol: str) -> float:
    if "SOL" in symbol.upper():
        return 0.15  # ~$0.15 round-trip on Binance Futures
    return _orig_cost(symbol)

instruments.get_total_cost_pips = _binance_cost

from forextrader.backtester import _precompute, backtest_strategy, walk_forward_test
from forextrader.strategies import EMACrossover, RSIMeanReversion, BollingerBreakout

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-8s %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SYM = "SOLUSD"


def main():
    from forextrader.config import load_config
    from forextrader import mt5_bridge

    cfg = load_config()
    if not mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path):
        log.error("Failed to connect to MT5")
        sys.exit(1)

    mt5_bridge.symbol_select(SYM)
    df = mt5_bridge.get_rates(SYM, timeframe="H4", count=5000)
    mt5_bridge.disconnect()

    if df is None or len(df) < 400:
        log.error("Insufficient data for %s", SYM)
        sys.exit(1)

    log.info("%s: %d bars, Binance cost = %.2f pips (vs MT5 = %.2f)",
             SYM, len(df), _binance_cost(SYM), _orig_cost(SYM))
    pc = _precompute(df)
    results = []

    # EMA grid (expanded: include tighter SL for low-cost venue)
    log.info("Running EMA grid...")
    for fast, slow, sl, tp, trail, af, ac in product(
        [5, 8, 13], [21, 34, 55],
        [1.0, 1.5, 2.0, 2.5, 3.0], [2.0, 3.0, 4.0, 5.0, 6.0, 8.0],
        [False, True], [0.3, 0.5], [3.0, 4.0, 5.0],
    ):
        if fast >= slow or tp <= sl:
            continue
        strat = EMACrossover(
            fast=fast, slow=slow, sl_atr=sl, tp_atr=tp, trailing=trail,
            trail_activation_atr=1.0, trail_distance_atr=1.0,
            session_filter=False, volatility_filter=True,
            atr_floor=af, atr_ceil=ac, trend_filter=True,
            allowed_symbols=[SYM],
        )
        r = backtest_strategy(strat, df, SYM, precomputed_df=pc)
        if r.total_trades > 0:
            results.append({
                "strategy": "EMA_Crossover",
                "params": {"fast": fast, "slow": slow, "sl_atr": sl, "tp_atr": tp,
                           "trailing": trail, "atr_floor": af, "atr_ceil": ac},
                "trades": r.total_trades, "wins": r.wins, "losses": r.losses,
                "win_rate": round(r.win_rate, 1), "total_pnl_pips": r.total_pnl_pips,
                "profit_factor": round(r.profit_factor, 2),
                "max_drawdown_pips": r.max_drawdown_pips, "avg_pnl": round(r.avg_pnl, 1),
            })
    log.info("EMA done: %d results", len(results))

    # RSI grid (expanded)
    rsi_start = len(results)
    log.info("Running RSI grid...")
    for os_, ob, sl, tp, af, ac in product(
        [25, 30, 35], [65, 70, 75], [0.5, 1.0, 1.5, 2.0], [1.5, 2.0, 2.5, 3.0, 4.0],
        [0.3, 0.5], [3.0, 4.0, 5.0],
    ):
        if tp <= sl:
            continue
        strat = RSIMeanReversion(
            oversold=os_, overbought=ob, sl_atr=sl, tp_atr=tp,
            session_filter=False, volatility_filter=True,
            atr_floor=af, atr_ceil=ac, trailing=False,
            allowed_symbols=[SYM],
        )
        r = backtest_strategy(strat, df, SYM, precomputed_df=pc)
        if r.total_trades > 0:
            results.append({
                "strategy": "RSI_MeanReversion",
                "params": {"oversold": os_, "overbought": ob, "sl_atr": sl,
                           "tp_atr": tp, "atr_floor": af, "atr_ceil": ac},
                "trades": r.total_trades, "wins": r.wins, "losses": r.losses,
                "win_rate": round(r.win_rate, 1), "total_pnl_pips": r.total_pnl_pips,
                "profit_factor": round(r.profit_factor, 2),
                "max_drawdown_pips": r.max_drawdown_pips, "avg_pnl": round(r.avg_pnl, 1),
            })
    log.info("RSI done: %d results", len(results) - rsi_start)

    # BB grid
    bb_start = len(results)
    log.info("Running BB grid...")
    for sq, sl, tp, af, ac in product(
        [0.02, 0.03, 0.04], [1.0, 1.5, 2.0, 2.5], [2.0, 3.0, 4.0, 5.0, 6.0],
        [0.3, 0.5], [3.0, 4.0, 5.0],
    ):
        if tp <= sl:
            continue
        strat = BollingerBreakout(
            squeeze_threshold=sq, sl_atr=sl, tp_atr=tp,
            session_filter=False, trailing=False,
        )
        r = backtest_strategy(strat, df, SYM, precomputed_df=pc)
        if r.total_trades > 0:
            results.append({
                "strategy": "BB_Breakout",
                "params": {"squeeze": sq, "sl_atr": sl, "tp_atr": tp,
                           "atr_floor": af, "atr_ceil": ac},
                "trades": r.total_trades, "wins": r.wins, "losses": r.losses,
                "win_rate": round(r.win_rate, 1), "total_pnl_pips": r.total_pnl_pips,
                "profit_factor": round(r.profit_factor, 2),
                "max_drawdown_pips": r.max_drawdown_pips, "avg_pnl": round(r.avg_pnl, 1),
            })
    log.info("BB done: %d results", len(results) - bb_start)

    # Rank
    for r in results:
        t, pf, pnl, dd = r["trades"], r["profit_factor"], r["total_pnl_pips"], r["max_drawdown_pips"]
        if t < 8 or pnl <= 0 or pf <= 1.0:
            r["score"] = 0
        else:
            dd_ratio = dd / pnl if pnl > 0 else 999
            r["score"] = round(pf * (t ** 0.5) * max(0, 1 - dd_ratio * 0.3), 2)

    ranked = sorted(results, key=lambda x: x["score"], reverse=True)
    profitable = [r for r in ranked if r["score"] > 0]

    print()
    print("=" * 70)
    print(f"SOLUSD GRID SEARCH (BINANCE COSTS): {len(results)} combos, {len(profitable)} profitable")
    print("=" * 70)

    for sn in ["EMA_Crossover", "RSI_MeanReversion", "BB_Breakout"]:
        sub = [r for r in ranked if r["strategy"] == sn and r["score"] > 0]
        if not sub:
            print(f"  {sn}: no profitable configs")
            continue
        print(f"\n  TOP 5 -- SOLUSD {sn}:")
        for r in sub[:5]:
            print(f"    PF={r['profit_factor']:.2f} | {r['trades']} trades | "
                  f"WR={r['win_rate']:.1f}% | PnL={r['total_pnl_pips']:+.1f} | "
                  f"DD={r['max_drawdown_pips']:.1f} | Score={r['score']:.1f} | "
                  f"{json.dumps(r['params'])}")

    # Walk-forward on top 5 per strategy
    print()
    print("=" * 70)
    print("WALK-FORWARD VALIDATION (top 5 per strategy)")
    print("=" * 70)

    wf_results = []
    for sn in ["EMA_Crossover", "RSI_MeanReversion", "BB_Breakout"]:
        sub = [r for r in ranked if r["strategy"] == sn and r["score"] > 0][:5]
        for r in sub:
            p = r["params"]
            if sn == "EMA_Crossover":
                strat = EMACrossover(
                    fast=p["fast"], slow=p["slow"], sl_atr=p["sl_atr"], tp_atr=p["tp_atr"],
                    trailing=p["trailing"], session_filter=False, volatility_filter=True,
                    atr_floor=p["atr_floor"], atr_ceil=p["atr_ceil"], trend_filter=True,
                    allowed_symbols=[SYM],
                )
            elif sn == "RSI_MeanReversion":
                strat = RSIMeanReversion(
                    oversold=p["oversold"], overbought=p["overbought"],
                    sl_atr=p["sl_atr"], tp_atr=p["tp_atr"], session_filter=False,
                    volatility_filter=True, atr_floor=p["atr_floor"], atr_ceil=p["atr_ceil"],
                    trailing=False, allowed_symbols=[SYM],
                )
            elif sn == "BB_Breakout":
                strat = BollingerBreakout(
                    squeeze_threshold=p["squeeze"], sl_atr=p["sl_atr"], tp_atr=p["tp_atr"],
                    session_filter=False, trailing=False,
                )
            else:
                continue

            wf = walk_forward_test(df, SYM, strat, train_ratio=0.67)
            wf["params"] = p
            wf_results.append(wf)
            oos = wf["out_of_sample"]
            tag = "ROBUST" if wf["robust"] else "FRAGILE"
            print(f"  {tag} | {sn} | OOS: {oos['trades']} trades "
                  f"PF={oos['profit_factor']:.2f} PnL={oos['total_pnl']:+.1f} "
                  f"DD={oos['max_dd']:.1f} | {json.dumps(p)}")

    robust = [w for w in wf_results if w["robust"]]
    print()
    print("=" * 70)
    print(f"ROBUST configs (profitable OOS): {len(robust)}")
    if robust:
        for w in sorted(robust, key=lambda x: x["out_of_sample"]["profit_factor"], reverse=True):
            oos = w["out_of_sample"]
            print(f"  {w['strategy']}: PF={oos['profit_factor']:.2f} | "
                  f"{oos['trades']} trades | WR={oos['win_rate']:.1f}% | "
                  f"PnL={oos['total_pnl']:+.1f} | {json.dumps(w['params'])}")
    else:
        print("  No robust configs found even with Binance costs.")
    print("=" * 70)

    # Save
    out_path = DATA_DIR / "sol_optimization_binance.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({
        "cost_model": "binance_futures",
        "cost_pips": 0.15,
        "grid_search": {"total": len(results), "profitable": len(profitable), "top": ranked[:30]},
        "walk_forward": wf_results,
        "robust": robust,
    }, indent=2))
    print(f"\nSaved to {out_path}")


if __name__ == "__main__":
    main()
