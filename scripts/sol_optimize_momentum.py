"""SOLUSD momentum optimizer -- aggressive trailing, fast EMAs, extreme RSI.

Focuses on strategies that capture SOL's explosive momentum moves:
  1. Very fast EMA crossovers (3/8, 3/13, 5/13) with aggressive trailing stops
  2. Extreme RSI thresholds (15-25 / 75-85) with wide TP
  3. EMA without trailing for comparison
  4. Composite scoring: PF * sqrt(trades) * max(0, 1 - dd_ratio * 0.3)

Binance Futures cost model: ~0.15 pips round-trip for SOLUSD.
"""
from __future__ import annotations

import json
import logging
import math
import sys
import time
from itertools import product
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import pandas as pd
import numpy as np

# Monkey-patch cost function BEFORE importing backtester
import forextrader.instruments as instruments

_orig_cost = instruments.get_total_cost_pips

def _binance_cost(symbol: str) -> float:
    if "SOL" in symbol.upper():
        return 0.15  # ~$0.15 round-trip on Binance Futures
    return _orig_cost(symbol)

instruments.get_total_cost_pips = _binance_cost

from forextrader.backtester import _precompute, backtest_strategy, walk_forward_test
from forextrader.strategies import EMACrossover, RSIMeanReversion

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-8s %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SYM = "SOLUSD"


def precompute_custom_ema(df: pd.DataFrame, fast: int, slow: int) -> pd.DataFrame:
    """Precompute indicators, overriding ema8/ema21 with custom fast/slow.

    _scan_signals in backtester.py hardcodes df["ema8"] and df["ema21"],
    so we must write our custom EMAs into those column names.
    """
    from ta.momentum import RSIIndicator
    from ta.trend import EMAIndicator
    from ta.volatility import BollingerBands
    from forextrader.regime import _adx

    d = df.copy()
    # Override ema8/ema21 with our custom periods
    d["ema8"] = EMAIndicator(d["close"], window=fast).ema_indicator()
    d["ema21"] = EMAIndicator(d["close"], window=slow).ema_indicator()
    d["ema200"] = EMAIndicator(d["close"], window=200).ema_indicator()
    d["rsi"] = RSIIndicator(d["close"], window=14).rsi()

    high_low = d["high"] - d["low"]
    high_close = (d["high"] - d["close"].shift()).abs()
    low_close = (d["low"] - d["close"].shift()).abs()
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    d["atr"] = tr.rolling(window=14).mean()
    d["atr_avg"] = d["atr"].rolling(100).mean()

    bb = BollingerBands(d["close"], window=20, window_dev=2.0)
    d["bb_upper"] = bb.bollinger_hband()
    d["bb_lower"] = bb.bollinger_lband()
    d["bb_mid"] = bb.bollinger_mavg()
    d["bb_width"] = bb.bollinger_wband()

    d["swing_low_20"] = d["low"].rolling(20).min()
    d["swing_high_20"] = d["high"].rolling(20).max()

    d["adx"] = _adx(d, period=14)
    return d


def score_result(r: dict) -> float:
    """Composite score: PF * sqrt(trades) * max(0, 1 - dd_ratio * 0.3)."""
    t = r["trades"]
    pf = r["profit_factor"]
    pnl = r["total_pnl_pips"]
    dd = r["max_drawdown_pips"]
    if t < 8 or pnl <= 0 or pf <= 1.0:
        return 0.0
    dd_ratio = dd / pnl if pnl > 0 else 999
    return round(pf * math.sqrt(t) * max(0, 1 - dd_ratio * 0.3), 2)


def make_result_dict(strategy_name: str, params: dict, r) -> dict:
    """Build a result dictionary from a BacktestReport."""
    return {
        "strategy": strategy_name,
        "params": params,
        "trades": r.total_trades,
        "wins": r.wins,
        "losses": r.losses,
        "win_rate": round(r.win_rate, 1),
        "total_pnl_pips": r.total_pnl_pips,
        "profit_factor": round(r.profit_factor, 2),
        "max_drawdown_pips": r.max_drawdown_pips,
        "avg_pnl": round(r.avg_pnl, 1),
    }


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

    log.info("%s: %d bars from %s to %s", SYM, len(df), df.index[0], df.index[-1])
    log.info("Cost model: Binance = %.2f pips (vs MT5 default = %.2f)", _binance_cost(SYM), _orig_cost(SYM))

    # Standard precompute for RSI grid (uses default ema8/ema21)
    pc_default = _precompute(df)

    results_ema_trail = []
    results_ema_notrail = []
    results_rsi = []
    t0 = time.time()

    # =========================================================================
    # GRID 1: EMA with trailing stops (momentum capture)
    # =========================================================================
    log.info("=" * 60)
    log.info("GRID 1: EMA + Trailing Stops (momentum capture)")
    log.info("=" * 60)

    ema_fast_vals = [3, 5, 8]
    ema_slow_vals = [8, 13, 21, 34]
    sl_atr_vals = [0.5, 0.75, 1.0, 1.5]
    tp_atr_vals = [4.0, 5.0, 6.0, 8.0, 10.0]
    trail_act_vals = [0.5, 1.0, 1.5]
    trail_dist_vals = [0.75, 1.0, 1.5]

    # Pre-compute for each unique (fast, slow) pair
    ema_pc_cache = {}
    for fast in ema_fast_vals:
        for slow in ema_slow_vals:
            if fast >= slow:
                continue
            ema_pc_cache[(fast, slow)] = precompute_custom_ema(df, fast, slow)

    combo_count = 0
    for fast, slow in ema_pc_cache:
        pc = ema_pc_cache[(fast, slow)]
        for sl, tp, t_act, t_dist in product(sl_atr_vals, tp_atr_vals, trail_act_vals, trail_dist_vals):
            combo_count += 1
            strat = EMACrossover(
                fast=fast, slow=slow, sl_atr=sl, tp_atr=tp,
                trailing=True,
                trail_activation_atr=t_act, trail_distance_atr=t_dist,
                session_filter=False, volatility_filter=True,
                atr_floor=0.3, atr_ceil=5.0, trend_filter=True,
                allowed_symbols=[SYM],
            )
            r = backtest_strategy(strat, df, SYM, precomputed_df=pc)
            if r.total_trades > 0:
                params = {
                    "fast": fast, "slow": slow, "sl_atr": sl, "tp_atr": tp,
                    "trailing": True,
                    "trail_activation_atr": t_act, "trail_distance_atr": t_dist,
                }
                results_ema_trail.append(make_result_dict("EMA_Trail", params, r))

    log.info("EMA+Trail: %d combos tested, %d with trades (%.1fs)",
             combo_count, len(results_ema_trail), time.time() - t0)

    # =========================================================================
    # GRID 2: EMA without trailing (comparison baseline)
    # =========================================================================
    log.info("=" * 60)
    log.info("GRID 2: EMA no trailing (comparison)")
    log.info("=" * 60)
    t1 = time.time()

    ema_fast_notrail = [3, 5, 8]
    ema_slow_notrail = [13, 21, 34]
    sl_notrail = [0.5, 0.75, 1.0]
    tp_notrail = [3.0, 4.0, 5.0, 6.0, 8.0]

    combo_count2 = 0
    for fast, slow in product(ema_fast_notrail, ema_slow_notrail):
        if fast >= slow:
            continue
        # Reuse cached precompute if available, else compute
        if (fast, slow) not in ema_pc_cache:
            ema_pc_cache[(fast, slow)] = precompute_custom_ema(df, fast, slow)
        pc = ema_pc_cache[(fast, slow)]
        for sl, tp in product(sl_notrail, tp_notrail):
            combo_count2 += 1
            strat = EMACrossover(
                fast=fast, slow=slow, sl_atr=sl, tp_atr=tp,
                trailing=False,
                session_filter=False, volatility_filter=True,
                atr_floor=0.3, atr_ceil=5.0, trend_filter=True,
                allowed_symbols=[SYM],
            )
            r = backtest_strategy(strat, df, SYM, precomputed_df=pc)
            if r.total_trades > 0:
                params = {
                    "fast": fast, "slow": slow, "sl_atr": sl, "tp_atr": tp,
                    "trailing": False,
                }
                results_ema_notrail.append(make_result_dict("EMA_NoTrail", params, r))

    log.info("EMA NoTrail: %d combos tested, %d with trades (%.1fs)",
             combo_count2, len(results_ema_notrail), time.time() - t1)

    # =========================================================================
    # GRID 3: RSI extreme thresholds
    # =========================================================================
    log.info("=" * 60)
    log.info("GRID 3: RSI extreme thresholds")
    log.info("=" * 60)
    t2 = time.time()

    rsi_oversold = [15, 20, 25]
    rsi_overbought = [75, 80, 85]
    rsi_sl = [0.5, 0.75, 1.0, 1.5, 2.0]
    rsi_tp = [3.0, 4.0, 5.0, 6.0, 8.0]

    combo_count3 = 0
    for os_, ob, sl, tp in product(rsi_oversold, rsi_overbought, rsi_sl, rsi_tp):
        combo_count3 += 1
        strat = RSIMeanReversion(
            oversold=os_, overbought=ob, sl_atr=sl, tp_atr=tp,
            session_filter=False, volatility_filter=True,
            atr_floor=0.3, atr_ceil=5.0, trailing=False,
            allowed_symbols=[SYM],
        )
        r = backtest_strategy(strat, df, SYM, precomputed_df=pc_default)
        if r.total_trades > 0:
            params = {
                "oversold": os_, "overbought": ob,
                "sl_atr": sl, "tp_atr": tp,
            }
            results_rsi.append(make_result_dict("RSI_Extreme", params, r))

    log.info("RSI Extreme: %d combos tested, %d with trades (%.1fs)",
             combo_count3, len(results_rsi), time.time() - t2)

    # =========================================================================
    # Score and rank all results
    # =========================================================================
    all_results = results_ema_trail + results_ema_notrail + results_rsi

    for r in all_results:
        r["score"] = score_result(r)

    ranked = sorted(all_results, key=lambda x: x["score"], reverse=True)
    profitable = [r for r in ranked if r["score"] > 0]

    total_elapsed = time.time() - t0

    print()
    print("=" * 80)
    print(f"SOLUSD MOMENTUM OPTIMIZER: {len(all_results)} combos, {len(profitable)} profitable")
    print(f"Time: {total_elapsed:.1f}s | Cost model: Binance 0.15 pips")
    print("=" * 80)

    for sn in ["EMA_Trail", "EMA_NoTrail", "RSI_Extreme"]:
        sub = [r for r in ranked if r["strategy"] == sn and r["score"] > 0]
        if not sub:
            print(f"\n  {sn}: no profitable configs (score > 0, trades >= 8)")
            continue
        print(f"\n  TOP 10 -- SOLUSD {sn} ({len(sub)} profitable):")
        for i, r in enumerate(sub[:10]):
            print(f"    {i+1:2d}. PF={r['profit_factor']:.2f} | {r['trades']:3d} trades | "
                  f"WR={r['win_rate']:5.1f}% | PnL={r['total_pnl_pips']:+8.1f} | "
                  f"DD={r['max_drawdown_pips']:7.1f} | Score={r['score']:6.1f} | "
                  f"AvgPnL={r['avg_pnl']:+.1f} | {json.dumps(r['params'])}")

    # =========================================================================
    # Walk-forward validation: top 10 per strategy type
    # =========================================================================
    print()
    print("=" * 80)
    print("WALK-FORWARD VALIDATION (top 10 per strategy, train=67%)")
    print("=" * 80)

    wf_results = []
    for sn in ["EMA_Trail", "EMA_NoTrail", "RSI_Extreme"]:
        sub = [r for r in ranked if r["strategy"] == sn and r["score"] > 0][:10]
        if not sub:
            print(f"\n  {sn}: skipped (no profitable configs)")
            continue
        print(f"\n  {sn}:")
        for r in sub:
            p = r["params"]
            if sn in ("EMA_Trail", "EMA_NoTrail"):
                strat = EMACrossover(
                    fast=p["fast"], slow=p["slow"],
                    sl_atr=p["sl_atr"], tp_atr=p["tp_atr"],
                    trailing=p.get("trailing", False),
                    trail_activation_atr=p.get("trail_activation_atr", 1.0),
                    trail_distance_atr=p.get("trail_distance_atr", 1.0),
                    session_filter=False, volatility_filter=True,
                    atr_floor=0.3, atr_ceil=5.0, trend_filter=True,
                    allowed_symbols=[SYM],
                )
            elif sn == "RSI_Extreme":
                strat = RSIMeanReversion(
                    oversold=p["oversold"], overbought=p["overbought"],
                    sl_atr=p["sl_atr"], tp_atr=p["tp_atr"],
                    session_filter=False, volatility_filter=True,
                    atr_floor=0.3, atr_ceil=5.0, trailing=False,
                    allowed_symbols=[SYM],
                )
            else:
                continue

            wf = walk_forward_test(df, SYM, strat, train_ratio=0.67)
            wf["params"] = p
            wf["grid_strategy"] = sn
            wf_results.append(wf)
            oos = wf["out_of_sample"]
            ins = wf["in_sample"]
            tag = "ROBUST" if wf["robust"] else "FRAGILE"
            print(f"    {tag} | IS: {ins['trades']}t PF={ins['profit_factor']:.2f} PnL={ins['total_pnl']:+.1f} | "
                  f"OOS: {oos['trades']}t PF={oos['profit_factor']:.2f} PnL={oos['total_pnl']:+.1f} "
                  f"DD={oos['max_dd']:.1f} | {json.dumps(p)}")

    robust = [w for w in wf_results if w["robust"]]
    print()
    print("=" * 80)
    print(f"ROBUST configs (profitable OOS): {len(robust)} / {len(wf_results)} tested")
    print("=" * 80)

    if robust:
        for w in sorted(robust, key=lambda x: x["out_of_sample"]["profit_factor"], reverse=True):
            oos = w["out_of_sample"]
            ins = w["in_sample"]
            print(f"  {w['grid_strategy']}: "
                  f"OOS PF={oos['profit_factor']:.2f} | {oos['trades']} trades | "
                  f"WR={oos['win_rate']:.1f}% | PnL={oos['total_pnl']:+.1f} | "
                  f"DD={oos['max_dd']:.1f} | "
                  f"IS PF={ins['profit_factor']:.2f} PnL={ins['total_pnl']:+.1f} | "
                  f"{json.dumps(w['params'])}")
    else:
        print("  No robust configs found.")

    # =========================================================================
    # Side analysis: buy vs sell bias
    # =========================================================================
    print()
    print("=" * 80)
    print("SIDE ANALYSIS (does SOL dump harder than it pumps?)")
    print("=" * 80)

    # Look at top 5 overall configs, analyse buy vs sell trade breakdown
    for r in ranked[:5]:
        if r["score"] <= 0:
            break
        p = r["params"]
        sn = r["strategy"]
        if sn in ("EMA_Trail", "EMA_NoTrail"):
            strat = EMACrossover(
                fast=p["fast"], slow=p["slow"],
                sl_atr=p["sl_atr"], tp_atr=p["tp_atr"],
                trailing=p.get("trailing", False),
                trail_activation_atr=p.get("trail_activation_atr", 1.0),
                trail_distance_atr=p.get("trail_distance_atr", 1.0),
                session_filter=False, volatility_filter=True,
                atr_floor=0.3, atr_ceil=5.0, trend_filter=True,
                allowed_symbols=[SYM],
            )
            # Need custom precompute for correct fast/slow
            pc = ema_pc_cache.get((p["fast"], p["slow"]), pc_default)
        elif sn == "RSI_Extreme":
            strat = RSIMeanReversion(
                oversold=p["oversold"], overbought=p["overbought"],
                sl_atr=p["sl_atr"], tp_atr=p["tp_atr"],
                session_filter=False, volatility_filter=True,
                atr_floor=0.3, atr_ceil=5.0, trailing=False,
                allowed_symbols=[SYM],
            )
            pc = pc_default
        else:
            continue

        report = backtest_strategy(strat, df, SYM, precomputed_df=pc)
        from forextrader.strategies import Side
        buy_trades = [t for t in report.trades if t.side == Side.BUY]
        sell_trades = [t for t in report.trades if t.side == Side.SELL]

        buy_pnl = sum(t.pnl_pips for t in buy_trades)
        sell_pnl = sum(t.pnl_pips for t in sell_trades)
        buy_wins = sum(1 for t in buy_trades if t.pnl_pips > 0)
        sell_wins = sum(1 for t in sell_trades if t.pnl_pips > 0)

        print(f"\n  {sn} {json.dumps(p)}:")
        print(f"    BUY:  {len(buy_trades)} trades, {buy_wins} wins, PnL={buy_pnl:+.1f}")
        print(f"    SELL: {len(sell_trades)} trades, {sell_wins} wins, PnL={sell_pnl:+.1f}")

    print()
    print("=" * 80)

    # =========================================================================
    # Save results
    # =========================================================================
    out_path = DATA_DIR / "sol_optimization_momentum.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({
        "cost_model": "binance_futures",
        "cost_pips": 0.15,
        "bars": len(df),
        "date_range": f"{df.index[0]} to {df.index[-1]}",
        "grids": {
            "ema_trail": {"combos": combo_count, "with_trades": len(results_ema_trail)},
            "ema_notrail": {"combos": combo_count2, "with_trades": len(results_ema_notrail)},
            "rsi_extreme": {"combos": combo_count3, "with_trades": len(results_rsi)},
        },
        "total_profitable": len(profitable),
        "grid_search_top30": ranked[:30],
        "walk_forward": wf_results,
        "robust": robust,
    }, indent=2, default=str))
    print(f"Saved to {out_path}")
    print(f"Total time: {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
