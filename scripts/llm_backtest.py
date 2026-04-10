"""
LLM Backtest -- Score all historical trade signals with GPT-4o.

Replays every signal from the backtester, scores each one with the
upgraded LLM scorer (rich context + performance report), then compares
"LLM-filtered" P&L vs unfiltered to measure the LLM's value-add.

The performance report evolves as trades are scored -- early trades have
no learning context, later trades benefit from accumulated accuracy data.

Usage:
    python scripts/llm_backtest.py

Output:
    data/llm_backtest_results.json  -- full scored trade log
    data/llm_trade_log.json         -- updated trade log for the live bot
    Console summary with comparison stats
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import numpy as np
import pandas as pd

from forextrader.backtester import (
    BacktestReport, _precompute, _scan_signals,
    compute_h4_trend_for_h1,
)
from forextrader.instruments import get_pip_size, get_total_cost_pips
from forextrader.llm_scorer import LLMScorer, TradeLogEntry, AdaptiveThresholds
from forextrader.regime import RegimeDetector, _adx
from forextrader.strategies import ALL_STRATEGIES, Side, MTFPullback

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SYMBOLS = ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "AUDUSD", "NZDUSD", "USDCAD", "BTCUSD", "ETHUSD"]

_regime_detector = RegimeDetector()


def load_api_key() -> str:
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            if line.startswith("OPENAI_API_KEY="):
                return line.split("=", 1)[1].strip()
    key = os.environ.get("OPENAI_API_KEY", "")
    if not key:
        raise RuntimeError("OPENAI_API_KEY not found in .env or environment")
    return key


def init_mt5() -> bool:
    """Initialize MT5 connection using .env credentials."""
    from forextrader.config import load_config
    cfg = load_config()
    from forextrader import mt5_bridge
    if not mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path):
        log.error("Failed to connect to MT5")
        return False
    log.info("Connected to MT5")
    return True


def fetch_data(symbol: str, timeframe: str, count: int) -> pd.DataFrame | None:
    """Fetch historical data from MT5."""
    try:
        from forextrader import mt5_bridge
        df = mt5_bridge.get_rates(symbol, timeframe=timeframe, count=count)
        if df is None or df.empty:
            return None
        return df
    except Exception as e:
        log.error("Failed to fetch %s %s: %s", symbol, timeframe, e)
        return None


def run_backtest():
    if not init_mt5():
        return
    api_key = load_api_key()
    log.info("Starting LLM backtest with GPT-4o")
    log.info("Symbols: %s", ", ".join(SYMBOLS))

    # Fresh scorer with empty log (clean slate for this backtest)
    backtest_log_path = DATA_DIR / "llm_backtest_log.json"
    if backtest_log_path.exists():
        backtest_log_path.unlink()

    scorer = LLMScorer(
        api_key=api_key,
        model="gpt-4o",
        trade_log_path=backtest_log_path,
    )

    all_results: list[dict] = []
    total_api_calls = 0
    total_tokens = 0
    total_cost = 0.0
    start_time = time.time()

    for symbol in SYMBOLS:
        log.info("=" * 60)
        log.info("Processing %s", symbol)

        h1_df = fetch_data(symbol, "H1", 5000)
        h4_df = fetch_data(symbol, "H4", 2000)

        if h1_df is None or len(h1_df) < 300:
            log.warning("Skipping %s -- insufficient H1 data", symbol)
            continue

        pc_h1 = _precompute(h1_df)

        for strategy in ALL_STRATEGIES:
            if not strategy.should_trade(symbol):
                continue

            log.info("  Strategy: %s (tf=%s)", strategy.name, strategy.timeframe)

            if strategy.timeframe == "H1":
                pc = pc_h1
                df = h1_df
            elif strategy.timeframe == "H4":
                if h4_df is None or len(h4_df) < 300:
                    log.warning("    Skipping -- insufficient H4 data")
                    continue
                pc = _precompute(h4_df)
                df = h4_df
            else:
                continue

            if isinstance(strategy, MTFPullback) and h4_df is not None:
                h4_trend = compute_h4_trend_for_h1(h4_df, pc)
                pc.attrs['h4_trend'] = h4_trend

            signals = _scan_signals(pc, strategy, symbol)
            if not signals:
                log.info("    No signals found")
                continue

            log.info("    Found %d signals -- scoring with GPT-4o...", len(signals))

            pip_size = get_pip_size(symbol)
            cost_pips = get_total_cost_pips(symbol)
            high_arr = pc["high"].values
            low_arr = pc["low"].values
            n = len(pc)

            scored_count = 0
            for sig_idx, (bar_i, sig) in enumerate(signals):
                # Build 20-bar context for the LLM
                ctx_start = max(0, bar_i - 19)
                bars_context = []
                for j in range(ctx_start, bar_i + 1):
                    bars_context.append({
                        "close": float(pc["close"].iloc[j]),
                        "high": float(pc["high"].iloc[j]),
                        "low": float(pc["low"].iloc[j]),
                    })

                # Detect regime at signal bar
                adx_val = float(pc["adx"].iloc[bar_i]) if not pd.isna(pc["adx"].iloc[bar_i]) else 20
                atr_val = float(pc["atr"].iloc[bar_i]) if not pd.isna(pc["atr"].iloc[bar_i]) else 0
                atr_avg = float(pc["atr_avg"].iloc[bar_i]) if not pd.isna(pc["atr_avg"].iloc[bar_i]) else atr_val
                ema200 = float(pc["ema200"].iloc[bar_i]) if not pd.isna(pc["ema200"].iloc[bar_i]) else sig.price
                regime = _regime_detector.detect_from_precomputed(
                    adx_val, atr_val, atr_avg, sig.price, ema200,
                )

                # Simulate the trade to get actual outcome
                entry_price = sig.price
                sl = sig.sl
                tp = sig.tp
                entry_atr = sig.atr
                trailing = sig.trailing
                trail_act = sig.trail_activation_atr
                trail_dist = sig.trail_distance_atr
                extreme = entry_price
                side = sig.side

                outcome = "timeout"
                pnl_pips = 0.0
                for j in range(bar_i + 1, n):
                    if trailing and entry_atr > 0:
                        if side == Side.BUY:
                            extreme = max(extreme, high_arr[j])
                            if extreme - entry_price >= trail_act * entry_atr:
                                new_sl = max(entry_price, extreme - trail_dist * entry_atr)
                                sl = max(sl, new_sl)
                        else:
                            extreme = min(extreme, low_arr[j])
                            if entry_price - extreme >= trail_act * entry_atr:
                                new_sl = min(entry_price, extreme + trail_dist * entry_atr)
                                sl = min(sl, new_sl)

                    exit_price = None
                    if side == Side.BUY:
                        if low_arr[j] <= sl:
                            exit_price = sl
                        elif high_arr[j] >= tp:
                            exit_price = tp
                    else:
                        if high_arr[j] >= sl:
                            exit_price = sl
                        elif low_arr[j] <= tp:
                            exit_price = tp

                    if exit_price is not None:
                        raw = ((exit_price - entry_price) / pip_size) if side == Side.BUY else ((entry_price - exit_price) / pip_size)
                        pnl_pips = round(raw - cost_pips, 1)
                        outcome = "win" if pnl_pips > 0 else "loss"
                        break

                if outcome == "timeout":
                    continue

                # Score with the LLM
                score_result = scorer.score_historical_trade(
                    signal_data={
                        "symbol": sig.symbol,
                        "strategy": sig.strategy,
                        "side": sig.side.value,
                        "price": sig.price,
                        "sl": sig.sl,
                        "tp": sig.tp,
                        "atr": sig.atr,
                    },
                    bars_context=bars_context,
                    regime=regime.value,
                )

                # Log the trade with outcome so the learning loop evolves
                scorer.log_trade(TradeLogEntry(
                    timestamp=str(pc.index[bar_i]),
                    symbol=sig.symbol,
                    strategy=sig.strategy,
                    side=sig.side.value,
                    entry_price=sig.price,
                    sl=sig.sl,
                    tp=sig.tp,
                    atr=sig.atr,
                    regime=regime.value,
                    llm_score=score_result.confidence,
                    llm_reasoning=score_result.reasoning,
                    llm_adjustment=score_result.adjustment,
                    outcome=outcome,
                    pnl_pips=pnl_pips,
                    entry_source="llm_backtest",
                ))

                # Trigger analytics rebuild every 50 trades
                scored_count += 1
                if scored_count % 50 == 0:
                    scorer._refresh_analytics()
                    log.info(
                        "    [%d/%d] Refreshed analytics. Thresholds: %s",
                        scored_count, len(signals), scorer.thresholds.to_dict(),
                    )

                total_api_calls += 1
                total_tokens += score_result.tokens_used
                total_cost += score_result.tokens_used * 0.000005  # rough GPT-4o cost

                all_results.append({
                    "symbol": sig.symbol,
                    "strategy": sig.strategy,
                    "side": sig.side.value,
                    "entry_price": sig.price,
                    "regime": regime.value,
                    "llm_score": score_result.confidence,
                    "llm_reasoning": score_result.reasoning,
                    "llm_adjustment": score_result.adjustment,
                    "outcome": outcome,
                    "pnl_pips": pnl_pips,
                    "latency_ms": round(score_result.latency_ms),
                    "tokens": score_result.tokens_used,
                })

                if total_api_calls % 25 == 0:
                    elapsed = time.time() - start_time
                    log.info(
                        "    Progress: %d calls, %d tokens, ~$%.2f, %.0fs elapsed",
                        total_api_calls, total_tokens, total_cost, elapsed,
                    )

            log.info(
                "    %s %s: scored %d trades", symbol, strategy.name, scored_count,
            )

    # Final analytics refresh
    scorer._refresh_analytics()

    elapsed_total = time.time() - start_time
    log.info("=" * 60)
    log.info("BACKTEST COMPLETE")
    log.info("Total API calls: %d", total_api_calls)
    log.info("Total tokens: %d", total_tokens)
    log.info("Estimated cost: $%.2f", total_cost)
    log.info("Total time: %.0f seconds (%.1f min)", elapsed_total, elapsed_total / 60)
    log.info("Final thresholds: %s", scorer.thresholds.to_dict())

    # Save full results
    results_path = DATA_DIR / "llm_backtest_results.json"
    results_path.write_text(json.dumps(all_results, indent=2))
    log.info("Results saved to %s", results_path)

    # Print comparison summary
    print_summary(all_results, scorer.thresholds)

    # Copy the backtest log as the new trade log for live use
    live_log_path = DATA_DIR / "llm_trade_log.json"
    if backtest_log_path.exists():
        import shutil
        shutil.copy2(backtest_log_path, live_log_path)
        log.info("Updated live trade log at %s", live_log_path)

    # Disconnect MT5
    try:
        from forextrader import mt5_bridge
        mt5_bridge.disconnect()
    except Exception:
        pass


def print_summary(results: list[dict], thresholds: AdaptiveThresholds):
    """Print a comprehensive comparison of LLM-filtered vs unfiltered results."""
    if not results:
        print("No results to summarize.")
        return

    print("\n" + "=" * 70)
    print("LLM BACKTEST RESULTS SUMMARY")
    print("=" * 70)

    # Unfiltered baseline
    total_trades = len(results)
    total_pnl = sum(r["pnl_pips"] for r in results)
    wins = sum(1 for r in results if r["outcome"] == "win")
    wr = wins / total_trades * 100 if total_trades else 0

    print(f"\nUNFILTERED (all {total_trades} trades taken):")
    print(f"  Win rate: {wr:.1f}%")
    print(f"  Total P&L: {total_pnl:+.1f} pips")
    print(f"  Avg P&L/trade: {total_pnl / total_trades:+.1f} pips")

    # LLM-filtered (using final adaptive thresholds)
    skip_threshold = thresholds.skip_at_or_below
    resize_threshold = thresholds.resize_at_or_below

    taken = [r for r in results if r["llm_score"] > skip_threshold and r["llm_adjustment"] != "skip"]
    taken_pnl = sum(r["pnl_pips"] for r in taken)
    taken_wins = sum(1 for r in taken if r["outcome"] == "win")
    taken_wr = taken_wins / len(taken) * 100 if taken else 0

    full_size = [r for r in taken if r["llm_score"] > resize_threshold and r["llm_adjustment"] != "reduce_size"]
    half_size = [r for r in taken if r not in full_size]
    adjusted_pnl = (
        sum(r["pnl_pips"] for r in full_size)
        + sum(r["pnl_pips"] * 0.5 for r in half_size)
    )

    skipped = [r for r in results if r not in taken]
    skip_pnl = sum(r["pnl_pips"] for r in skipped)
    skip_wins = sum(1 for r in skipped if r["outcome"] == "win")
    skip_wr = skip_wins / len(skipped) * 100 if skipped else 0

    print(f"\nLLM-FILTERED (thresholds: skip<={skip_threshold}, resize<={resize_threshold}):")
    print(f"  Taken: {len(taken)} trades ({len(taken)/total_trades*100:.0f}% of total)")
    print(f"  Win rate: {taken_wr:.1f}%")
    print(f"  Total P&L (equal size): {taken_pnl:+.1f} pips")
    print(f"  Total P&L (size-adjusted): {adjusted_pnl:+.1f} pips")
    print(f"  Avg P&L/trade: {taken_pnl / len(taken):+.1f} pips" if taken else "  Avg P&L/trade: N/A")

    print(f"\n  Skipped: {len(skipped)} trades")
    print(f"  Skipped WR: {skip_wr:.1f}% (lower = better filtering)")
    print(f"  Skipped P&L: {skip_pnl:+.1f} pips (negative = good -- avoided losses)")

    # Per-score-band breakdown
    print("\nPER-SCORE BAND:")
    for lo, hi, label in [(8, 10, "8-10"), (6, 7, "6-7"), (4, 5, "4-5"), (1, 3, "1-3")]:
        band = [r for r in results if lo <= r["llm_score"] <= hi]
        if not band:
            continue
        bw = sum(1 for r in band if r["outcome"] == "win")
        bwr = bw / len(band) * 100
        bpnl = sum(r["pnl_pips"] for r in band)
        bavg = bpnl / len(band)
        print(f"  Score {label}: {len(band):>4} trades | WR {bwr:>5.1f}% | Total {bpnl:>+8.1f}p | Avg {bavg:>+6.1f}p")

    # Per-strategy breakdown
    print("\nPER STRATEGY:")
    strats = sorted(set(r["strategy"] for r in results))
    for s in strats:
        st = [r for r in results if r["strategy"] == s]
        st_taken = [r for r in st if r["llm_score"] > skip_threshold and r["llm_adjustment"] != "skip"]
        if not st:
            continue
        wr_all = sum(1 for r in st if r["outcome"] == "win") / len(st) * 100
        pnl_all = sum(r["pnl_pips"] for r in st)
        wr_filtered = (sum(1 for r in st_taken if r["outcome"] == "win") / len(st_taken) * 100) if st_taken else 0
        pnl_filtered = sum(r["pnl_pips"] for r in st_taken)
        print(
            f"  {s:20s}: {len(st):>3}t | All: {wr_all:>5.1f}% WR {pnl_all:>+8.1f}p | "
            f"Filtered: {len(st_taken):>3}t {wr_filtered:>5.1f}% WR {pnl_filtered:>+8.1f}p"
        )

    # Per-symbol breakdown
    print("\nPER SYMBOL:")
    syms = sorted(set(r["symbol"] for r in results))
    for s in syms:
        st = [r for r in results if r["symbol"] == s]
        st_taken = [r for r in st if r["llm_score"] > skip_threshold and r["llm_adjustment"] != "skip"]
        if not st:
            continue
        wr_all = sum(1 for r in st if r["outcome"] == "win") / len(st) * 100
        pnl_all = sum(r["pnl_pips"] for r in st)
        wr_filtered = (sum(1 for r in st_taken if r["outcome"] == "win") / len(st_taken) * 100) if st_taken else 0
        pnl_filtered = sum(r["pnl_pips"] for r in st_taken)
        print(
            f"  {s:10s}: {len(st):>3}t | All: {wr_all:>5.1f}% WR {pnl_all:>+8.1f}p | "
            f"Filtered: {len(st_taken):>3}t {wr_filtered:>5.1f}% WR {pnl_filtered:>+8.1f}p"
        )

    # Value-add assessment
    print("\n" + "=" * 70)
    value_add = taken_pnl - total_pnl if total_pnl < taken_pnl else 0
    if taken_wr > wr and len(skipped) > 0 and skip_wr < wr:
        print("VERDICT: LLM filtering IMPROVES results")
        print(f"  Win rate improvement: {wr:.1f}% -> {taken_wr:.1f}% (+{taken_wr - wr:.1f}pp)")
        print(f"  P&L per trade improvement: {total_pnl/total_trades:+.1f} -> {taken_pnl/len(taken):+.1f}")
    elif taken_wr > wr:
        print("VERDICT: LLM filtering improves win rate but may reduce total P&L")
        print(f"  Win rate: {wr:.1f}% -> {taken_wr:.1f}%")
    else:
        print("VERDICT: LLM filtering needs more calibration")
        print(f"  Win rate: {wr:.1f}% -> {taken_wr:.1f}%")
    print("=" * 70)


if __name__ == "__main__":
    run_backtest()
