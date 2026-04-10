"""SOLUSD deep optimization: three untested approaches with Binance costs.

1. H1 RSI zone-refine: narrow grid around the winning RSI(30/65) sl=2.0 tp=3.0
   plus asymmetric RSI, different RSI periods, and trailing variants
2. MTFPullback: H4 trend + H1 pullback entry (needs both timeframes)
3. M15 scalping: very tight SL, fast entries on the lowest timeframe

All use Binance Futures cost of 0.15 pips for SOLUSD.
"""
from __future__ import annotations

import json
import logging
import sys
from itertools import product
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import numpy as np
import pandas as pd

# Monkey-patch BEFORE importing backtester
import forextrader.instruments as instruments
_orig_cost = instruments.get_total_cost_pips
def _binance_cost(symbol: str) -> float:
    if "SOL" in symbol.upper():
        return 0.15
    return _orig_cost(symbol)
instruments.get_total_cost_pips = _binance_cost

from forextrader.backtester import (
    _precompute, backtest_strategy, walk_forward_test,
    compute_h4_trend_for_h1,
)
from forextrader.strategies import EMACrossover, RSIMeanReversion, MTFPullback

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-8s %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SYM = "SOLUSD"


def rank(results):
    for r in results:
        t, pf, pnl, dd = r["trades"], r["profit_factor"], r["total_pnl_pips"], r["max_drawdown_pips"]
        if t < 8 or pnl <= 0 or pf <= 1.0:
            r["score"] = 0
        else:
            dd_ratio = dd / pnl if pnl > 0 else 999
            r["score"] = round(pf * (t ** 0.5) * max(0, 1 - dd_ratio * 0.3), 2)
    return sorted(results, key=lambda x: x["score"], reverse=True)


def bt(strat, df, pc, h4_df=None):
    return backtest_strategy(strat, df, SYM, precomputed_df=pc, h4_df=h4_df)


def main():
    from forextrader.config import load_config
    from forextrader import mt5_bridge

    cfg = load_config()
    if not mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path):
        log.error("Failed to connect to MT5"); sys.exit(1)

    mt5_bridge.symbol_select(SYM)
    log.info("Fetching data...")
    df_h1 = mt5_bridge.get_rates(SYM, timeframe="H1", count=10000)
    df_h4 = mt5_bridge.get_rates(SYM, timeframe="H4", count=5000)
    df_m15 = mt5_bridge.get_rates(SYM, timeframe="M15", count=10000)
    mt5_bridge.disconnect()

    log.info("H1: %d bars, H4: %d bars, M15: %d bars", len(df_h1), len(df_h4), len(df_m15))

    all_results = {}

    # ═══════════════════════════════════════════════════════════════════
    # 1. H1 RSI ZONE REFINE — narrow grid around the winner
    # ═══════════════════════════════════════════════════════════════════
    log.info("=== PHASE 1: H1 RSI Zone Refine ===")
    pc_h1 = _precompute(df_h1)
    results_rsi = []

    # Fine-grained around the sweet spot, plus asymmetric bands and trailing
    for os_, ob, sl, tp, trail, af, ac in product(
        [25, 28, 30, 32, 35],          # refine oversold zone
        [60, 62, 65, 68, 70],          # refine overbought zone
        [1.5, 1.75, 2.0, 2.25, 2.5],  # refine SL
        [2.0, 2.5, 3.0, 3.5, 4.0],    # refine TP
        [False, True],                  # now test trailing too
        [0.3, 0.5],
        [3.0, 5.0],
    ):
        if tp <= sl:
            continue
        strat = RSIMeanReversion(
            oversold=os_, overbought=ob, sl_atr=sl, tp_atr=tp,
            session_filter=False, volatility_filter=True,
            atr_floor=af, atr_ceil=ac, trailing=trail,
            trail_activation_atr=1.0, trail_distance_atr=1.0,
            allowed_symbols=[SYM],
        )
        r = bt(strat, df_h1, pc_h1)
        if r.total_trades > 0:
            results_rsi.append({
                "strategy": "RSI_H1_Refined",
                "params": {"oversold": os_, "overbought": ob, "sl_atr": sl,
                           "tp_atr": tp, "trailing": trail, "atr_floor": af, "atr_ceil": ac},
                "trades": r.total_trades, "wins": r.wins, "losses": r.losses,
                "win_rate": round(r.win_rate, 1), "total_pnl_pips": r.total_pnl_pips,
                "profit_factor": round(r.profit_factor, 2),
                "max_drawdown_pips": r.max_drawdown_pips, "avg_pnl": round(r.avg_pnl, 1),
            })
    ranked_rsi = rank(results_rsi)
    profitable_rsi = [r for r in ranked_rsi if r["score"] > 0]
    log.info("RSI refine: %d combos, %d profitable", len(results_rsi), len(profitable_rsi))

    # ═══════════════════════════════════════════════════════════════════
    # 2. MTF PULLBACK — H4 trend + H1 entry
    # ═══════════════════════════════════════════════════════════════════
    log.info("=== PHASE 2: MTF Pullback (H4 trend + H1 entry) ===")
    pc_h1_mtf = _precompute(df_h1)
    results_mtf = []

    for h4f, h4s, rsi_lo, rsi_hi, pb_dist, sl, tp, trail in product(
        [8],                            # H4 fast EMA
        [21, 34],                       # H4 slow EMA
        [30, 35, 40],                   # RSI low bound (neutral zone)
        [60, 65, 70],                   # RSI high bound
        [1.0, 1.5, 2.0],               # pullback distance in ATR
        [0.75, 1.0, 1.5, 2.0],         # SL in ATR
        [2.0, 3.0, 4.0, 5.0, 6.0],     # TP in ATR
        [False, True],
    ):
        if tp <= sl:
            continue
        strat = MTFPullback(
            h4_fast=h4f, h4_slow=h4s,
            rsi_low=rsi_lo, rsi_high=rsi_hi,
            pullback_atr_dist=pb_dist,
            sl_atr=sl, tp_atr=tp,
            session_filter=False,
            volatility_filter=True,
            atr_floor=0.3, atr_ceil=5.0,
            trailing=trail,
            trail_activation_atr=1.0, trail_distance_atr=1.0,
            allowed_symbols=[SYM],
        )
        r = bt(strat, df_h1, pc_h1_mtf, h4_df=df_h4)
        if r.total_trades > 0:
            results_mtf.append({
                "strategy": "MTF_Pullback",
                "params": {"h4_slow": h4s, "rsi_low": rsi_lo, "rsi_high": rsi_hi,
                           "pullback_atr_dist": pb_dist, "sl_atr": sl, "tp_atr": tp,
                           "trailing": trail},
                "trades": r.total_trades, "wins": r.wins, "losses": r.losses,
                "win_rate": round(r.win_rate, 1), "total_pnl_pips": r.total_pnl_pips,
                "profit_factor": round(r.profit_factor, 2),
                "max_drawdown_pips": r.max_drawdown_pips, "avg_pnl": round(r.avg_pnl, 1),
            })
    ranked_mtf = rank(results_mtf)
    profitable_mtf = [r for r in ranked_mtf if r["score"] > 0]
    log.info("MTF: %d combos, %d profitable", len(results_mtf), len(profitable_mtf))

    # ═══════════════════════════════════════════════════════════════════
    # 3. M15 SCALPING — very fast entries, tight SL
    # ═══════════════════════════════════════════════════════════════════
    log.info("=== PHASE 3: M15 Scalping ===")
    pc_m15 = _precompute(df_m15)
    results_m15 = []

    # EMA scalping: very fast crossovers on M15
    for fast, slow, sl, tp, trail, af in product(
        [3, 5, 8],
        [8, 13, 21],
        [0.5, 0.75, 1.0],              # tight SL
        [1.5, 2.0, 3.0, 4.0, 5.0],     # moderate to wide TP
        [False, True],
        [0.3, 0.5],
    ):
        if fast >= slow or tp <= sl:
            continue
        strat = EMACrossover(
            fast=fast, slow=slow, sl_atr=sl, tp_atr=tp,
            trailing=trail, trail_activation_atr=0.75, trail_distance_atr=0.75,
            session_filter=False, volatility_filter=True,
            atr_floor=af, atr_ceil=5.0, trend_filter=True,
            allowed_symbols=[SYM],
        )
        r = bt(strat, df_m15, pc_m15)
        if r.total_trades > 0:
            results_m15.append({
                "strategy": "EMA_M15",
                "params": {"fast": fast, "slow": slow, "sl_atr": sl, "tp_atr": tp,
                           "trailing": trail, "atr_floor": af},
                "trades": r.total_trades, "wins": r.wins, "losses": r.losses,
                "win_rate": round(r.win_rate, 1), "total_pnl_pips": r.total_pnl_pips,
                "profit_factor": round(r.profit_factor, 2),
                "max_drawdown_pips": r.max_drawdown_pips, "avg_pnl": round(r.avg_pnl, 1),
            })

    # RSI scalping on M15
    for os_, ob, sl, tp, af in product(
        [20, 25, 30],
        [70, 75, 80],
        [0.5, 0.75, 1.0, 1.5],
        [1.5, 2.0, 3.0, 4.0],
        [0.3, 0.5],
    ):
        if tp <= sl:
            continue
        strat = RSIMeanReversion(
            oversold=os_, overbought=ob, sl_atr=sl, tp_atr=tp,
            session_filter=False, volatility_filter=True,
            atr_floor=af, atr_ceil=5.0, trailing=False,
            allowed_symbols=[SYM],
        )
        r = bt(strat, df_m15, pc_m15)
        if r.total_trades > 0:
            results_m15.append({
                "strategy": "RSI_M15",
                "params": {"oversold": os_, "overbought": ob, "sl_atr": sl,
                           "tp_atr": tp, "atr_floor": af},
                "trades": r.total_trades, "wins": r.wins, "losses": r.losses,
                "win_rate": round(r.win_rate, 1), "total_pnl_pips": r.total_pnl_pips,
                "profit_factor": round(r.profit_factor, 2),
                "max_drawdown_pips": r.max_drawdown_pips, "avg_pnl": round(r.avg_pnl, 1),
            })

    ranked_m15 = rank(results_m15)
    profitable_m15 = [r for r in ranked_m15 if r["score"] > 0]
    log.info("M15: %d combos, %d profitable", len(results_m15), len(profitable_m15))

    # ═══════════════════════════════════════════════════════════════════
    # PRINT RESULTS
    # ═══════════════════════════════════════════════════════════════════
    for label, ranked_list, prof_list in [
        ("H1 RSI ZONE REFINE", ranked_rsi, profitable_rsi),
        ("MTF PULLBACK (H4+H1)", ranked_mtf, profitable_mtf),
        ("M15 SCALPING", ranked_m15, profitable_m15),
    ]:
        print()
        print("=" * 80)
        print(f"  {label}: {len(ranked_list)} combos, {len(prof_list)} profitable")
        print("=" * 80)
        top = prof_list[:5]
        if not top:
            print("  No profitable configs")
            continue
        print("  TOP 5 IN-SAMPLE:")
        for r in top:
            print(f"    PF={r['profit_factor']:.2f} | {r['trades']} trades | "
                  f"WR={r['win_rate']:.1f}% | PnL={r['total_pnl_pips']:+.1f} | "
                  f"DD={r['max_drawdown_pips']:.1f} | Score={r['score']:.1f} | "
                  f"{json.dumps(r['params'])}")

    # ═══════════════════════════════════════════════════════════════════
    # WALK-FORWARD on top 10 per approach
    # ═══════════════════════════════════════════════════════════════════
    print()
    print("=" * 80)
    print("  WALK-FORWARD VALIDATION")
    print("=" * 80)

    wf_all = []

    # RSI H1 refine
    for r in profitable_rsi[:10]:
        p = r["params"]
        strat = RSIMeanReversion(
            oversold=p["oversold"], overbought=p["overbought"],
            sl_atr=p["sl_atr"], tp_atr=p["tp_atr"],
            session_filter=False, volatility_filter=True,
            atr_floor=p["atr_floor"], atr_ceil=p["atr_ceil"],
            trailing=p["trailing"],
            trail_activation_atr=1.0, trail_distance_atr=1.0,
            allowed_symbols=[SYM],
        )
        wf = walk_forward_test(df_h1, SYM, strat, train_ratio=0.67)
        wf["params"] = p
        wf["label"] = "RSI_H1"
        wf_all.append(wf)
        oos = wf["out_of_sample"]
        tag = "ROBUST" if wf["robust"] else "FRAGILE"
        print(f"  {tag} | RSI_H1 | OOS: {oos['trades']}t PF={oos['profit_factor']:.2f} "
              f"PnL={oos['total_pnl']:+.1f} DD={oos['max_dd']:.1f} | {json.dumps(p)}")

    # MTF Pullback
    for r in profitable_mtf[:10]:
        p = r["params"]
        strat = MTFPullback(
            h4_fast=8, h4_slow=p["h4_slow"],
            rsi_low=p["rsi_low"], rsi_high=p["rsi_high"],
            pullback_atr_dist=p["pullback_atr_dist"],
            sl_atr=p["sl_atr"], tp_atr=p["tp_atr"],
            session_filter=False, volatility_filter=True,
            atr_floor=0.3, atr_ceil=5.0,
            trailing=p["trailing"],
            trail_activation_atr=1.0, trail_distance_atr=1.0,
            allowed_symbols=[SYM],
        )
        wf = walk_forward_test(df_h1, SYM, strat, train_ratio=0.67, h4_df=df_h4)
        wf["params"] = p
        wf["label"] = "MTF"
        wf_all.append(wf)
        oos = wf["out_of_sample"]
        tag = "ROBUST" if wf["robust"] else "FRAGILE"
        print(f"  {tag} | MTF    | OOS: {oos['trades']}t PF={oos['profit_factor']:.2f} "
              f"PnL={oos['total_pnl']:+.1f} DD={oos['max_dd']:.1f} | {json.dumps(p)}")

    # M15
    for r in profitable_m15[:10]:
        p = r["params"]
        sn = r["strategy"]
        if sn == "EMA_M15":
            strat = EMACrossover(
                fast=p["fast"], slow=p["slow"], sl_atr=p["sl_atr"], tp_atr=p["tp_atr"],
                trailing=p["trailing"], trail_activation_atr=0.75, trail_distance_atr=0.75,
                session_filter=False, volatility_filter=True,
                atr_floor=p["atr_floor"], atr_ceil=5.0, trend_filter=True,
                allowed_symbols=[SYM],
            )
        else:
            strat = RSIMeanReversion(
                oversold=p["oversold"], overbought=p["overbought"],
                sl_atr=p["sl_atr"], tp_atr=p["tp_atr"],
                session_filter=False, volatility_filter=True,
                atr_floor=p["atr_floor"], atr_ceil=5.0, trailing=False,
                allowed_symbols=[SYM],
            )
        wf = walk_forward_test(df_m15, SYM, strat, train_ratio=0.67)
        wf["params"] = p
        wf["label"] = sn
        wf_all.append(wf)
        oos = wf["out_of_sample"]
        tag = "ROBUST" if wf["robust"] else "FRAGILE"
        print(f"  {tag} | {sn:7s} | OOS: {oos['trades']}t PF={oos['profit_factor']:.2f} "
              f"PnL={oos['total_pnl']:+.1f} DD={oos['max_dd']:.1f} | {json.dumps(p)}")

    robust = [w for w in wf_all if w["robust"]]
    print()
    print("=" * 80)
    print(f"  ALL ROBUST CONFIGS: {len(robust)}")
    print("=" * 80)
    if robust:
        for w in sorted(robust, key=lambda x: x["out_of_sample"]["profit_factor"], reverse=True):
            oos = w["out_of_sample"]
            print(f"  {w['label']}: PF={oos['profit_factor']:.2f} | {oos['trades']}t | "
                  f"WR={oos['win_rate']:.1f}% | PnL={oos['total_pnl']:+.1f} | "
                  f"DD={oos['max_dd']:.1f} | {json.dumps(w['params'])}")
    else:
        print("  None found.")
    print("=" * 80)

    # Save
    out_path = DATA_DIR / "sol_optimization_deep.json"
    out_path.write_text(json.dumps({
        "phases": {
            "rsi_h1_refine": {"total": len(results_rsi), "profitable": len(profitable_rsi), "top": ranked_rsi[:20]},
            "mtf_pullback": {"total": len(results_mtf), "profitable": len(profitable_mtf), "top": ranked_mtf[:20]},
            "m15_scalping": {"total": len(results_m15), "profitable": len(profitable_m15), "top": ranked_m15[:20]},
        },
        "walk_forward": wf_all,
        "robust": robust,
    }, indent=2, default=str))
    print(f"\nSaved to {out_path}")


if __name__ == "__main__":
    main()
