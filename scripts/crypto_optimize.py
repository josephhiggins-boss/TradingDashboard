"""
Crypto Strategy Optimizer — grid search + walk-forward on BTCUSD & ETHUSD.

Tests:
  1. EMA Crossover with varied SL/TP, volatility bounds, trailing
  2. RSI Mean Reversion (no session filter, wider thresholds for 24/7 markets)
  3. Bollinger Breakout (crypto squeezes tend to be explosive)

Walk-forward: 67% train / 33% test on each winning config.

Usage:
    cd ForexTrader
    PYTHONPATH=src python scripts/crypto_optimize.py [--bars 5000]
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from itertools import product
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import numpy as np
import pandas as pd

from forextrader.backtester import (
    BacktestReport, _precompute, backtest_strategy, walk_forward_test,
)
from forextrader.instruments import get_pip_size, get_total_cost_pips
from forextrader.strategies import (
    EMACrossover, RSIMeanReversion, BollingerBreakout, Strategy,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
CRYPTO_SYMBOLS = ["BTCUSD", "ETHUSD"]


# ─── Parameter grids ────────────────────────────────────────────────
# Crypto characteristics: 24/7, high vol, wider ATR, no session gating.

EMA_GRID = {
    "fast": [5, 8, 13],
    "slow": [21, 34, 55],
    "sl_atr": [1.5, 2.0, 2.5, 3.0],
    "tp_atr": [3.0, 4.0, 5.0, 6.0, 8.0],
    "trailing": [False, True],
    "atr_floor": [0.3, 0.5],
    "atr_ceil": [3.0, 4.0, 5.0],
}

RSI_GRID = {
    "oversold": [25, 30],
    "overbought": [70, 75],
    "sl_atr": [1.0, 1.5, 2.0],
    "tp_atr": [2.0, 2.5, 3.0, 4.0],
    "atr_floor": [0.3, 0.5],
    "atr_ceil": [3.0, 4.0],
}

BB_GRID = {
    "squeeze_threshold": [0.02, 0.03, 0.04],
    "sl_atr": [1.5, 2.0, 2.5],
    "tp_atr": [3.0, 4.0, 5.0, 6.0],
    "atr_floor": [0.3, 0.5],
    "atr_ceil": [3.0, 4.0],
}


def build_ema_variants() -> list[EMACrossover]:
    """Generate EMA crossover parameter combos for crypto."""
    variants: list[EMACrossover] = []
    for fast, slow, sl, tp, trail, af, ac in product(
        EMA_GRID["fast"], EMA_GRID["slow"], EMA_GRID["sl_atr"],
        EMA_GRID["tp_atr"], EMA_GRID["trailing"],
        EMA_GRID["atr_floor"], EMA_GRID["atr_ceil"],
    ):
        if fast >= slow or tp <= sl:
            continue
        variants.append(EMACrossover(
            fast=fast, slow=slow,
            sl_atr=sl, tp_atr=tp,
            trailing=trail,
            trail_activation_atr=1.0,
            trail_distance_atr=1.0,
            session_filter=False,
            volatility_filter=True,
            atr_floor=af,
            atr_ceil=ac,
            trend_filter=True,
            allowed_symbols=CRYPTO_SYMBOLS,
        ))
    return variants


def build_rsi_variants() -> list[RSIMeanReversion]:
    """Generate RSI mean reversion combos for crypto."""
    variants: list[RSIMeanReversion] = []
    for os_, ob, sl, tp, af, ac in product(
        RSI_GRID["oversold"], RSI_GRID["overbought"],
        RSI_GRID["sl_atr"], RSI_GRID["tp_atr"],
        RSI_GRID["atr_floor"], RSI_GRID["atr_ceil"],
    ):
        if tp <= sl:
            continue
        variants.append(RSIMeanReversion(
            oversold=os_, overbought=ob,
            sl_atr=sl, tp_atr=tp,
            session_filter=False,
            volatility_filter=True,
            atr_floor=af, atr_ceil=ac,
            trailing=False,
            allowed_symbols=CRYPTO_SYMBOLS,
        ))
    return variants


def build_bb_variants() -> list[BollingerBreakout]:
    """Generate Bollinger Breakout combos for crypto."""
    variants: list[BollingerBreakout] = []
    for sq, sl, tp, af, ac in product(
        BB_GRID["squeeze_threshold"], BB_GRID["sl_atr"],
        BB_GRID["tp_atr"], BB_GRID["atr_floor"], BB_GRID["atr_ceil"],
    ):
        if tp <= sl:
            continue
        variants.append(BollingerBreakout(
            squeeze_threshold=sq,
            sl_atr=sl, tp_atr=tp,
            session_filter=False,
            trailing=False,
        ))
    return variants


def quick_backtest(strategy: Strategy, df: pd.DataFrame, symbol: str,
                   pc: pd.DataFrame) -> BacktestReport:
    """Backtest a single strategy on precomputed data."""
    return backtest_strategy(strategy, df, symbol, precomputed_df=pc)


def rank_results(results: list[dict]) -> list[dict]:
    """Rank by a composite score: PF * sqrt(trades) * (1 - DD/PnL ratio)."""
    for r in results:
        trades = r["trades"]
        pf = r["profit_factor"]
        pnl = r["total_pnl_pips"]
        dd = r["max_drawdown_pips"]
        if trades < 8 or pnl <= 0 or pf <= 1.0:
            r["score"] = 0
        else:
            dd_ratio = dd / pnl if pnl > 0 else 999
            r["score"] = round(pf * (trades ** 0.5) * max(0, 1 - dd_ratio * 0.3), 2)
    return sorted(results, key=lambda x: x["score"], reverse=True)


def main():
    parser = argparse.ArgumentParser(description="Crypto strategy optimizer")
    parser.add_argument("--bars", type=int, default=5000,
                        help="H4 bars to fetch (default 5000 ~ 3 years)")
    parser.add_argument("--top-n", type=int, default=10,
                        help="Walk-forward the top N results per strategy/symbol")
    args = parser.parse_args()

    # Connect to MT5
    from forextrader.config import load_config
    from forextrader import mt5_bridge

    cfg = load_config()
    if not mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path):
        log.error("Failed to connect to MT5")
        sys.exit(1)

    for sym in CRYPTO_SYMBOLS:
        mt5_bridge.symbol_select(sym)

    # Fetch data
    data: dict[str, dict] = {}
    for symbol in CRYPTO_SYMBOLS:
        log.info("Fetching %s H4 data (%d bars)...", symbol, args.bars)
        df = mt5_bridge.get_rates(symbol, timeframe="H4", count=args.bars)
        if df is None or df.empty or len(df) < 400:
            log.warning("Insufficient data for %s (%d bars)", symbol, len(df) if df is not None else 0)
            continue
        log.info("  %s: %d bars from %s to %s", symbol, len(df),
                 df.index[0].strftime("%Y-%m-%d"), df.index[-1].strftime("%Y-%m-%d"))
        pc = _precompute(df)
        data[symbol] = {"df": df, "pc": pc}

    mt5_bridge.disconnect()

    if not data:
        log.error("No data available. Is MT5 running with crypto CFDs enabled?")
        sys.exit(1)

    # ── Phase 1: Grid search (in-sample on full data) ──────────────
    all_results: list[dict] = []

    ema_variants = build_ema_variants()
    rsi_variants = build_rsi_variants()
    bb_variants = build_bb_variants()
    total_combos = (len(ema_variants) + len(rsi_variants) + len(bb_variants)) * len(data)
    log.info("Grid search: %d EMA + %d RSI + %d BB variants x %d symbols = %d combos",
             len(ema_variants), len(rsi_variants), len(bb_variants), len(data), total_combos)

    for symbol, d in data.items():
        df, pc = d["df"], d["pc"]
        log.info("=" * 60)
        log.info("Optimizing %s...", symbol)

        # EMA Crossover
        log.info("  EMA Crossover: %d variants...", len(ema_variants))
        for i, strat in enumerate(ema_variants):
            report = quick_backtest(strat, df, symbol, pc)
            if report.total_trades > 0:
                all_results.append({
                    "strategy": "EMA_Crossover",
                    "symbol": symbol,
                    "params": {
                        "fast": strat.fast, "slow": strat.slow,
                        "sl_atr": strat.sl_atr, "tp_atr": strat.tp_atr,
                        "trailing": strat.trailing,
                        "atr_floor": strat.atr_floor, "atr_ceil": strat.atr_ceil,
                    },
                    "trades": report.total_trades,
                    "wins": report.wins,
                    "losses": report.losses,
                    "win_rate": round(report.win_rate, 1),
                    "total_pnl_pips": report.total_pnl_pips,
                    "profit_factor": round(report.profit_factor, 2),
                    "max_drawdown_pips": report.max_drawdown_pips,
                    "avg_pnl": round(report.avg_pnl, 1),
                })
            if (i + 1) % 200 == 0:
                log.info("    %d/%d done...", i + 1, len(ema_variants))

        # RSI Mean Reversion
        log.info("  RSI MeanReversion: %d variants...", len(rsi_variants))
        for i, strat in enumerate(rsi_variants):
            report = quick_backtest(strat, df, symbol, pc)
            if report.total_trades > 0:
                all_results.append({
                    "strategy": "RSI_MeanReversion",
                    "symbol": symbol,
                    "params": {
                        "oversold": strat.oversold, "overbought": strat.overbought,
                        "sl_atr": strat.sl_atr, "tp_atr": strat.tp_atr,
                        "atr_floor": strat.atr_floor, "atr_ceil": strat.atr_ceil,
                    },
                    "trades": report.total_trades,
                    "wins": report.wins,
                    "losses": report.losses,
                    "win_rate": round(report.win_rate, 1),
                    "total_pnl_pips": report.total_pnl_pips,
                    "profit_factor": round(report.profit_factor, 2),
                    "max_drawdown_pips": report.max_drawdown_pips,
                    "avg_pnl": round(report.avg_pnl, 1),
                })
            if (i + 1) % 100 == 0:
                log.info("    %d/%d done...", i + 1, len(rsi_variants))

        # Bollinger Breakout
        log.info("  BB Breakout: %d variants...", len(bb_variants))
        for i, strat in enumerate(bb_variants):
            report = quick_backtest(strat, df, symbol, pc)
            if report.total_trades > 0:
                all_results.append({
                    "strategy": "BB_Breakout",
                    "symbol": symbol,
                    "params": {
                        "squeeze": strat.squeeze_threshold,
                        "sl_atr": strat.sl_atr, "tp_atr": strat.tp_atr,
                    },
                    "trades": report.total_trades,
                    "wins": report.wins,
                    "losses": report.losses,
                    "win_rate": round(report.win_rate, 1),
                    "total_pnl_pips": report.total_pnl_pips,
                    "profit_factor": round(report.profit_factor, 2),
                    "max_drawdown_pips": report.max_drawdown_pips,
                    "avg_pnl": round(report.avg_pnl, 1),
                })

    # ── Rank and print top results ──────────────────────────────────
    ranked = rank_results(all_results)
    profitable = [r for r in ranked if r["score"] > 0]

    log.info("\n" + "=" * 70)
    log.info("GRID SEARCH COMPLETE: %d total combos, %d profitable", len(all_results), len(profitable))
    log.info("=" * 70)

    # Print top results per symbol per strategy
    for symbol in CRYPTO_SYMBOLS:
        for strat_name in ["EMA_Crossover", "RSI_MeanReversion", "BB_Breakout"]:
            subset = [r for r in ranked if r["symbol"] == symbol and r["strategy"] == strat_name and r["score"] > 0]
            if not subset:
                log.info("  %s %s: no profitable configs", symbol, strat_name)
                continue
            log.info("\n  TOP 5 — %s %s:", symbol, strat_name)
            for r in subset[:5]:
                log.info(
                    "    PF=%.2f | %d trades | WR=%.1f%% | PnL=%+.1f | DD=%.1f | Score=%.1f | %s",
                    r["profit_factor"], r["trades"], r["win_rate"],
                    r["total_pnl_pips"], r["max_drawdown_pips"], r["score"],
                    json.dumps(r["params"]),
                )

    # ── Phase 2: Walk-forward on top N per symbol/strategy ──────────
    log.info("\n" + "=" * 70)
    log.info("PHASE 2: Walk-forward validation on top %d per group", args.top_n)
    log.info("=" * 70)

    # Reconnect MT5 for walk-forward (need fresh data split)
    wf_results: list[dict] = []
    for symbol in CRYPTO_SYMBOLS:
        if symbol not in data:
            continue
        df = data[symbol]["df"]

        for strat_name in ["EMA_Crossover", "RSI_MeanReversion", "BB_Breakout"]:
            subset = [r for r in ranked if r["symbol"] == symbol and r["strategy"] == strat_name and r["score"] > 0]
            top = subset[:args.top_n]
            if not top:
                continue

            log.info("\n  Walk-forward: %s %s (%d configs)", symbol, strat_name, len(top))

            for r in top:
                p = r["params"]
                if strat_name == "EMA_Crossover":
                    strat = EMACrossover(
                        fast=p["fast"], slow=p["slow"],
                        sl_atr=p["sl_atr"], tp_atr=p["tp_atr"],
                        trailing=p["trailing"],
                        session_filter=False,
                        volatility_filter=True,
                        atr_floor=p["atr_floor"], atr_ceil=p["atr_ceil"],
                        trend_filter=True,
                        allowed_symbols=CRYPTO_SYMBOLS,
                    )
                elif strat_name == "RSI_MeanReversion":
                    strat = RSIMeanReversion(
                        oversold=p["oversold"], overbought=p["overbought"],
                        sl_atr=p["sl_atr"], tp_atr=p["tp_atr"],
                        session_filter=False,
                        volatility_filter=True,
                        atr_floor=p["atr_floor"], atr_ceil=p["atr_ceil"],
                        trailing=False,
                        allowed_symbols=CRYPTO_SYMBOLS,
                    )
                elif strat_name == "BB_Breakout":
                    strat = BollingerBreakout(
                        squeeze_threshold=p["squeeze"],
                        sl_atr=p["sl_atr"], tp_atr=p["tp_atr"],
                        session_filter=False,
                        trailing=False,
                        allowed_symbols=CRYPTO_SYMBOLS,
                    )
                else:
                    continue

                wf = walk_forward_test(df, symbol, strat, train_ratio=0.67)
                wf["params"] = p
                wf["in_sample_score"] = r["score"]
                wf_results.append(wf)

                oos = wf["out_of_sample"]
                robust_tag = "ROBUST" if wf["robust"] else "FRAGILE"
                log.info(
                    "    %s | OOS: %d trades PF=%.2f PnL=%+.1f DD=%.1f | %s",
                    robust_tag, oos["trades"], oos["profit_factor"],
                    oos["total_pnl"], oos["max_dd"],
                    json.dumps(p),
                )

    # ── Save results ────────────────────────────────────────────────
    output = {
        "grid_search": {
            "total_combos": len(all_results),
            "profitable": len(profitable),
            "top_results": ranked[:50],
        },
        "walk_forward": wf_results,
        "robust_configs": [wf for wf in wf_results if wf["robust"]],
    }

    out_path = DATA_DIR / "crypto_optimization.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(output, indent=2))
    log.info("\nResults saved to %s", out_path)

    # ── Final summary ───────────────────────────────────────────────
    robust = [wf for wf in wf_results if wf["robust"]]
    print("\n" + "=" * 70)
    print(f"CRYPTO OPTIMIZATION COMPLETE")
    print(f"  Grid combos tested: {len(all_results)}")
    print(f"  Profitable in-sample: {len(profitable)}")
    print(f"  Walk-forward tested: {len(wf_results)}")
    print(f"  ROBUST (profitable OOS): {len(robust)}")
    print("=" * 70)

    if robust:
        print("\nROBUST CONFIGS (copy to strategies.py):")
        for wf in sorted(robust, key=lambda x: x["out_of_sample"]["profit_factor"], reverse=True):
            oos = wf["out_of_sample"]
            print(f"\n  {wf['strategy']} on {wf['symbol']}:")
            print(f"    Params: {json.dumps(wf['params'])}")
            print(f"    OOS: {oos['trades']} trades, PF={oos['profit_factor']:.2f}, "
                  f"WR={oos['win_rate']:.1f}%, PnL={oos['total_pnl']:+.1f}, DD={oos['max_dd']:.1f}")
    else:
        print("\nNo robust configs found. Consider:")
        print("  - More bars (--bars 8000)")
        print("  - Wider parameter ranges")
        print("  - Different timeframes")

    print("=" * 70)


if __name__ == "__main__":
    main()
