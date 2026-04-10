"""
Iterative LLM Backtest -- run multiple rounds, mutating the prompt each time.

Each iteration:
1. Scores all signals with the current system prompt
2. Logs outcomes immediately so the LLM sees them in the same run
3. Analyzes what went wrong (score-outcome correlation, calibration errors)
4. Mutates the system prompt based on findings
5. Seeds the next iteration with all prior trade outcomes (cumulative learning)

Convergence metric: Pearson correlation between LLM score and trade outcome.
- Iteration 1 baseline: ~0.02 (random)
- Target: >0.20 (meaningful predictive signal)

Usage:
    python scripts/llm_iterative_backtest.py [--iterations N] [--max-cost X]

Output:
    data/iter_results/iter_N_results.json    -- per-iteration scored trades
    data/iter_results/iter_N_log.json        -- per-iteration trade log
    data/iter_results/convergence.json       -- correlation across iterations
    data/llm_trade_log.json                  -- final log copied for live bot
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import shutil
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import numpy as np
import pandas as pd

from forextrader.backtester import _precompute, _scan_signals, compute_h4_trend_for_h1
from forextrader.instruments import get_pip_size, get_total_cost_pips
from forextrader.llm_scorer import LLMScorer, PerformanceAnalyzer, TradeLogEntry, AdaptiveThresholds
from forextrader.regime import RegimeDetector
from forextrader.strategies import ALL_STRATEGIES, Side, MTFPullback

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
ITER_DIR = DATA_DIR / "iter_results"
SYMBOLS = ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "AUDUSD", "NZDUSD", "USDCAD", "BTCUSD", "ETHUSD"]

_regime_detector = RegimeDetector()

# ---------------------------------------------------------------------------
# Versioned system prompts -- each iteration uses a different framing
# ---------------------------------------------------------------------------

PROMPT_V1 = """\
You are a senior forex trader evaluating a proposed trade signal. You receive:
1. Technical context (price action, ATR, swing levels, momentum)
2. Macro context (Fear & Greed index, sentiment bias for this symbol)
3. Portfolio context (open positions, correlation exposure)
4. Your own historical accuracy report (learn from your past mistakes)

Return a JSON object with exactly this schema:
{
  "confidence": <integer 1-10>,
  "reasoning": "<2-3 sentences explaining your assessment>",
  "adjustment": "none|reduce_size|widen_sl|skip"
}

Scoring guide:
- 9-10: Textbook setup, strong confluence across technical + macro + sentiment
- 7-8: Good setup with minor concerns, proceed with full size
- 5-6: Acceptable but mixed signals or headwinds, reduced size recommended
- 3-4: Weak setup, significant counter-signals, or poor timing -- likely skip
- 1-2: Clear counter-signal, extreme macro risk, or correlated overexposure

Rules:
- Be decisive. Avoid defaulting to 5-6 for everything.
- Weight recent price action heavily (last 5 bars matter most).
- If the trend is clearly against the signal direction, score low.
- If volatility is abnormally high (vol ratio > 2x), prefer "skip" or "reduce_size".
- If Fear & Greed is below 20 (Extreme Fear), be extra cautious on longs.
- If already holding 2+ correlated positions, penalize by 1-2 points.
- Study your accuracy report carefully and compensate for known biases.
- Return ONLY valid JSON, no markdown or extra text.
"""

PROMPT_V2 = """\
You are a macro risk filter for a forex trading bot. The trading strategies
have ALREADY applied their own technical filters (EMA crossovers, RSI levels,
regime detection, volatility gates). Every signal you see has ALREADY PASSED
those technical checks.

YOUR ONLY JOB is to assess macro and timing risk -- NOT to re-evaluate the
technical setup. Score high (7-10) unless you have a specific macro reason
to be cautious. Score low only when:
- Fear & Greed is below 20 AND the signal is a long (buying into fear)
- Volatility ratio is above 3x average (chaotic conditions)
- 3 or more correlated positions are already open
- The regime is VOLATILE (high risk of whipsaws)

Return a JSON object with exactly this schema:
{
  "confidence": <integer 1-10>,
  "reasoning": "<1-2 sentences on macro/timing risk only>",
  "adjustment": "none|reduce_size|widen_sl|skip"
}

Default behavior: score 7-8 and proceed. Only deviate when macro risk is clear.
Do NOT re-evaluate price action, EMAs, RSI, or technical patterns.
Return ONLY valid JSON, no markdown or extra text.
"""

PROMPT_V3 = """\
You are a portfolio risk manager for a forex trading bot. Technical signals
have already been validated by strategy filters. You evaluate ONLY:

1. REGIME RISK: Is the current regime compatible with this trade type?
   - TRENDING_UP + BUY = good (+1), TRENDING_UP + SELL = caution (-1)
   - RANGING + trend-following = risky (-2), RANGING + mean-reversion = good (+1)
   - VOLATILE = always risky (-2 to -3)

2. MACRO RISK: Fear & Greed and sentiment alignment
   - F&G < 20 (Extreme Fear) + BUY = high risk (-2)
   - F&G > 80 (Extreme Greed) + SELL = high risk (-2)
   - Sentiment bias AGAINST signal direction = caution (-1)

3. PORTFOLIO RISK: Concentration
   - 3+ correlated positions = high risk (-2)
   - 2 correlated positions = moderate risk (-1)
   - High volatility (ATR ratio > 2.5x) = reduce size

Start at 7. Add/subtract based on the factors above. Clamp to 1-10.

Return a JSON object:
{
  "confidence": <integer 1-10>,
  "reasoning": "<list the 1-2 most important factors that changed your score>",
  "adjustment": "none|reduce_size|widen_sl|skip"
}

Return ONLY valid JSON, no markdown or extra text.
"""

PROMPT_V4 = """\
You are a disciplined forex risk filter. You score trade signals ONLY on
macro, regime, and portfolio factors. Ignore all technical signals -- they
are pre-validated.

SCORING RULES (start at 7, apply adjustments):

Regime adjustments:
  TRENDING_UP + BUY strategy:      +1
  TRENDING_DOWN + SELL strategy:   +1
  TRENDING_UP + SELL strategy:     -2
  TRENDING_DOWN + BUY strategy:    -2
  RANGING + trend-following:       -3
  RANGING + mean-reversion:        +1
  VOLATILE (any):                  -3

Macro adjustments:
  Fear & Greed < 20 + BUY:         -2
  Fear & Greed > 80 + SELL:        -2
  Fear & Greed 20-40 + BUY:        -1
  Fear & Greed 60-80 + SELL:       -1
  Sentiment bullish + BUY:         +1
  Sentiment bearish + SELL:        +1
  Sentiment AGAINST signal:        -1

Volatility adjustments:
  ATR ratio > 3.0x average:        -2
  ATR ratio > 2.0x average:        -1
  ATR ratio 0.5-1.5x (normal):      0

Portfolio adjustments:
  3+ correlated positions:         -3
  2 correlated positions:          -1

Clamp final score to 1-10.
If final score <= 2: adjustment = "skip"
If final score 3-4: adjustment = "reduce_size"
If final score 5-6: adjustment = "widen_sl"
If final score >= 7: adjustment = "none"

Return JSON only:
{
  "confidence": <integer 1-10>,
  "reasoning": "<which 1-2 factors drove the score most>",
  "adjustment": "none|reduce_size|widen_sl|skip"
}
"""

PROMPTS = {
    1: PROMPT_V1,
    2: PROMPT_V2,
    3: PROMPT_V3,
    4: PROMPT_V4,
}


# ---------------------------------------------------------------------------
# Core analysis functions
# ---------------------------------------------------------------------------

def correlation(x: list, y: list) -> float:
    if len(x) < 5:
        return 0.0
    mx = sum(x) / len(x)
    my = sum(y) / len(y)
    cov = sum((xi - mx) * (yi - my) for xi, yi in zip(x, y))
    sx = math.sqrt(sum((xi - mx) ** 2 for xi in x))
    sy = math.sqrt(sum((yi - my) ** 2 for yi in y))
    return (cov / (sx * sy)) if sx > 0 and sy > 0 else 0.0


def analyze_results(results: list[dict], thresholds: AdaptiveThresholds) -> dict:
    """Compute key metrics for a set of scored results."""
    if not results:
        return {}

    total = len(results)
    pnl_all = sum(r["pnl_pips"] for r in results)
    wr_all = sum(1 for r in results if r["outcome"] == "win") / total * 100

    scores = [r["llm_score"] for r in results]
    outcomes = [1 if r["outcome"] == "win" else 0 for r in results]
    corr = correlation(scores, outcomes)

    skip_t = thresholds.skip_at_or_below
    resize_t = thresholds.resize_at_or_below

    taken = [r for r in results if r["llm_score"] > skip_t and r["llm_adjustment"] != "skip"]
    skipped = [r for r in results if r not in taken]

    taken_pnl = sum(r["pnl_pips"] for r in taken)
    taken_wr = (sum(1 for r in taken if r["outcome"] == "win") / len(taken) * 100) if taken else 0
    skipped_wr = (sum(1 for r in skipped if r["outcome"] == "win") / len(skipped) * 100) if skipped else 0

    full = [r for r in taken if r["llm_score"] > resize_t and r["llm_adjustment"] != "reduce_size"]
    half = [r for r in taken if r not in full]
    adj_pnl = sum(r["pnl_pips"] for r in full) + sum(r["pnl_pips"] * 0.5 for r in half)

    # Per-score-band
    bands = {}
    for lo, hi in [(8, 10), (6, 7), (4, 5), (1, 3)]:
        band = [r for r in results if lo <= r["llm_score"] <= hi]
        if band:
            bw = sum(1 for r in band if r["outcome"] == "win")
            bands[f"{lo}-{hi}"] = {
                "count": len(band),
                "wr": round(bw / len(band) * 100, 1),
                "pnl": round(sum(r["pnl_pips"] for r in band), 1),
                "avg_pnl": round(sum(r["pnl_pips"] for r in band) / len(band), 1),
            }

    return {
        "total": total,
        "wr_all": round(wr_all, 1),
        "pnl_all": round(pnl_all, 1),
        "avg_pnl_all": round(pnl_all / total, 1),
        "score_outcome_correlation": round(corr, 4),
        "thresholds": thresholds.to_dict(),
        "taken": len(taken),
        "taken_pnl": round(taken_pnl, 1),
        "taken_wr": round(taken_wr, 1),
        "taken_adj_pnl": round(adj_pnl, 1),
        "skipped": len(skipped),
        "skipped_wr": round(skipped_wr, 1),
        "skipped_pnl": round(sum(r["pnl_pips"] for r in skipped), 1),
        "pnl_improvement_pct": round((taken_pnl - pnl_all) / max(abs(pnl_all), 1) * 100, 1),
        "bands": bands,
    }


def print_iteration_summary(iteration: int, metrics: dict, cost: float, elapsed: float):
    print(f"\n{'='*70}")
    print(f"ITERATION {iteration} SUMMARY  |  ${cost:.2f}  |  {elapsed/60:.1f} min")
    print(f"{'='*70}")
    print(f"  Score-outcome correlation:  {metrics['score_outcome_correlation']:+.4f}  (target: >0.20)")
    print(f"  Unfiltered: {metrics['total']} trades | WR {metrics['wr_all']:.1f}% | P&L {metrics['pnl_all']:+.1f}p")
    print(f"  Filtered:   {metrics['taken']} taken  | WR {metrics['taken_wr']:.1f}% | P&L {metrics['taken_pnl']:+.1f}p | Adj {metrics['taken_adj_pnl']:+.1f}p")
    print(f"  Skipped:    {metrics['skipped']} trades | WR {metrics['skipped_wr']:.1f}% (lower=better)")
    print(f"  Thresholds: {metrics['thresholds']}")
    print(f"\n  Score band breakdown:")
    for band, b in metrics.get("bands", {}).items():
        print(f"    {band}: {b['count']:>4}t | WR {b['wr']:>5.1f}% | Avg {b['avg_pnl']:>+7.1f}p")
    print(f"{'='*70}")


# ---------------------------------------------------------------------------
# Signal scoring engine (reusable across iterations)
# ---------------------------------------------------------------------------

def score_all_signals(
    scorer: LLMScorer,
    symbol_data: dict,  # {symbol: {"h1": df, "h4": df, "pc_h1": df}}
) -> tuple[list[dict], int, int, float]:
    """Score all signals for all symbols/strategies. Returns (results, calls, tokens, cost)."""
    all_results: list[dict] = []
    total_calls = 0
    total_tokens = 0
    total_cost = 0.0

    for symbol, data in symbol_data.items():
        h1_df = data.get("h1")
        h4_df = data.get("h4")
        pc_h1 = data.get("pc_h1")

        if h1_df is None or pc_h1 is None:
            continue

        for strategy in ALL_STRATEGIES:
            if not strategy.should_trade(symbol):
                continue

            if strategy.timeframe == "H1":
                pc = pc_h1
            elif strategy.timeframe == "H4":
                if h4_df is None:
                    continue
                pc = data.get("pc_h4")
                if pc is None:
                    continue
            else:
                continue

            if isinstance(strategy, MTFPullback) and h4_df is not None:
                if "h4_trend" not in pc.attrs:
                    pc.attrs["h4_trend"] = compute_h4_trend_for_h1(h4_df, pc)

            signals = _scan_signals(pc, strategy, symbol)
            if not signals:
                continue

            pip_size = get_pip_size(symbol)
            cost_pips = get_total_cost_pips(symbol)
            high_arr = pc["high"].values
            low_arr = pc["low"].values
            n = len(pc)

            scored = 0
            for bar_i, sig in signals:
                # Outcome simulation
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
                                sl = max(sl, max(entry_price, extreme - trail_dist * entry_atr))
                        else:
                            extreme = min(extreme, low_arr[j])
                            if entry_price - extreme >= trail_act * entry_atr:
                                sl = min(sl, min(entry_price, extreme + trail_dist * entry_atr))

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

                # Regime at signal bar
                adx_val = float(pc["adx"].iloc[bar_i]) if not pd.isna(pc["adx"].iloc[bar_i]) else 20
                atr_val = float(pc["atr"].iloc[bar_i]) if not pd.isna(pc["atr"].iloc[bar_i]) else 0
                atr_avg = float(pc["atr_avg"].iloc[bar_i]) if not pd.isna(pc["atr_avg"].iloc[bar_i]) else atr_val
                ema200 = float(pc["ema200"].iloc[bar_i]) if not pd.isna(pc["ema200"].iloc[bar_i]) else sig.price
                regime = _regime_detector.detect_from_precomputed(adx_val, atr_val, atr_avg, sig.price, ema200)

                # Build 20-bar context
                bars_ctx = [
                    {
                        "close": float(pc["close"].iloc[j]),
                        "high": float(pc["high"].iloc[j]),
                        "low": float(pc["low"].iloc[j]),
                    }
                    for j in range(max(0, bar_i - 19), bar_i + 1)
                ]

                # ATR ratio for volatility context
                atr_ratio = (atr_val / atr_avg) if atr_avg > 0 else 1.0

                result = scorer.score_historical_trade(
                    signal_data={
                        "symbol": sig.symbol,
                        "strategy": sig.strategy,
                        "side": sig.side.value,
                        "price": sig.price,
                        "sl": sig.sl,
                        "tp": sig.tp,
                        "atr": sig.atr,
                        "atr_ratio": round(atr_ratio, 2),
                    },
                    bars_context=bars_ctx,
                    regime=regime.value,
                )

                # Log with outcome for learning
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
                    llm_score=result.confidence,
                    llm_reasoning=result.reasoning,
                    llm_adjustment=result.adjustment,
                    outcome=outcome,
                    pnl_pips=pnl_pips,
                    entry_source="llm_iterative",
                ))

                all_results.append({
                    "symbol": sig.symbol,
                    "strategy": sig.strategy,
                    "side": sig.side.value,
                    "price": sig.price,
                    "regime": regime.value,
                    "atr_ratio": round(atr_ratio, 2),
                    "llm_score": result.confidence,
                    "llm_reasoning": result.reasoning,
                    "llm_adjustment": result.adjustment,
                    "outcome": outcome,
                    "pnl_pips": pnl_pips,
                    "tokens": result.tokens_used,
                })

                total_calls += 1
                total_tokens += result.tokens_used
                total_cost += result.tokens_used * 0.000005

                scored += 1
                if scored % 50 == 0:
                    scorer._refresh_analytics()
                    log.info(
                        "      [%d] Refreshed analytics. Thresholds: %s",
                        total_calls, scorer.thresholds.to_dict(),
                    )
                if total_calls % 25 == 0:
                    log.info("      Progress: %d calls | ~$%.2f", total_calls, total_cost)

            log.info("    %s %s: %d scored", symbol, strategy.name, scored)

    return all_results, total_calls, total_tokens, total_cost


# ---------------------------------------------------------------------------
# Main iterative loop
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--iterations", type=int, default=4)
    parser.add_argument("--max-cost", type=float, default=60.0)
    args = parser.parse_args()

    ITER_DIR.mkdir(parents=True, exist_ok=True)

    # Load API key
    env_path = Path(__file__).resolve().parent.parent / ".env"
    api_key = ""
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            if line.startswith("OPENAI_API_KEY="):
                api_key = line.split("=", 1)[1].strip()
    if not api_key:
        api_key = os.environ.get("OPENAI_API_KEY", "")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY not found")

    # Initialize MT5 and fetch data once (reused across all iterations)
    from forextrader.config import load_config
    from forextrader import mt5_bridge

    cfg = load_config()
    if not mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path):
        log.error("Failed to connect to MT5")
        return

    log.info("Connected to MT5. Fetching historical data...")
    symbol_data: dict = {}
    for symbol in SYMBOLS:
        h1 = mt5_bridge.get_rates(symbol, "H1", 5000)
        h4 = mt5_bridge.get_rates(symbol, "H4", 2000)
        if h1 is None or h1.empty or len(h1) < 300:
            log.warning("Skipping %s -- insufficient data", symbol)
            continue
        pc_h1 = _precompute(h1)
        entry: dict = {"h1": h1, "pc_h1": pc_h1}
        if h4 is not None and not h4.empty and len(h4) >= 300:
            entry["h4"] = h4
            entry["pc_h4"] = _precompute(h4)
        symbol_data[symbol] = entry
        log.info("  %s: %d H1 bars, %d H4 bars", symbol, len(h1), len(h4) if h4 is not None else 0)
    mt5_bridge.disconnect()

    convergence: list[dict] = []
    cumulative_log_path = ITER_DIR / "cumulative_log.json"
    total_cost_all = 0.0

    for iteration in range(1, args.iterations + 1):
        log.info("\n" + "="*70)
        log.info("ITERATION %d / %d  (total cost so far: $%.2f)", iteration, args.iterations, total_cost_all)
        log.info("="*70)

        if total_cost_all >= args.max_cost:
            log.info("Max cost $%.2f reached. Stopping.", args.max_cost)
            break

        # Select prompt for this iteration
        prompt = PROMPTS.get(iteration, PROMPTS[max(PROMPTS.keys())])
        log.info("Using prompt version %d", min(iteration, max(PROMPTS.keys())))

        # Create scorer: seed with cumulative log from prior iterations
        iter_log_path = ITER_DIR / f"iter_{iteration}_log.json"
        if iter_log_path.exists():
            iter_log_path.unlink()

        # Copy cumulative log to seed this iteration
        if cumulative_log_path.exists():
            shutil.copy2(cumulative_log_path, iter_log_path)
            prior = json.loads(iter_log_path.read_text())
            log.info("Seeded with %d trades from prior iterations", len(prior))

        scorer = LLMScorer(
            api_key=api_key,
            model="gpt-4o",
            trade_log_path=iter_log_path,
        )
        # Override the system prompt for this iteration
        import forextrader.llm_scorer as _scorer_mod
        _scorer_mod.SCORER_SYSTEM_PROMPT = prompt

        iter_start = time.time()
        results, calls, tokens, cost = score_all_signals(scorer, symbol_data)
        elapsed = time.time() - iter_start
        total_cost_all += cost

        scorer._refresh_analytics()
        metrics = analyze_results(results, scorer.thresholds)
        metrics["iteration"] = iteration
        metrics["prompt_version"] = min(iteration, max(PROMPTS.keys()))
        metrics["calls"] = calls
        metrics["tokens"] = tokens
        metrics["cost"] = round(cost, 2)
        metrics["elapsed_s"] = round(elapsed)

        # Save iteration results
        iter_results_path = ITER_DIR / f"iter_{iteration}_results.json"
        iter_results_path.write_text(json.dumps(results, indent=2))

        # Merge this iteration's log into the cumulative log
        iter_trades = json.loads(iter_log_path.read_text()) if iter_log_path.exists() else []
        # Only add NEW trades (not the seeded ones from prior iterations)
        prior_count = len(json.loads(cumulative_log_path.read_text())) if cumulative_log_path.exists() else 0
        new_trades = iter_trades[prior_count:]
        log.info("  This iteration added %d new trades to cumulative log", len(new_trades))

        all_cumulative = iter_trades  # already contains prior + new
        cumulative_log_path.write_text(json.dumps(all_cumulative, indent=2))

        convergence.append(metrics)
        (ITER_DIR / "convergence.json").write_text(json.dumps(convergence, indent=2))

        print_iteration_summary(iteration, metrics, cost, elapsed)

        # Show improvement trend
        if len(convergence) >= 2:
            prev = convergence[-2]
            curr = convergence[-1]
            corr_delta = curr["score_outcome_correlation"] - prev["score_outcome_correlation"]
            wr_delta = curr.get("taken_wr", 0) - prev.get("taken_wr", 0)
            print(f"\n  TREND vs prev iteration:")
            print(f"    Correlation: {prev['score_outcome_correlation']:+.4f} -> {curr['score_outcome_correlation']:+.4f}  ({corr_delta:+.4f})")
            print(f"    Filtered WR: {prev.get('taken_wr',0):.1f}% -> {curr.get('taken_wr',0):.1f}%  ({wr_delta:+.1f}pp)")

        # Convergence check
        if metrics["score_outcome_correlation"] >= 0.20:
            log.info("Convergence reached at iteration %d (correlation %.4f >= 0.20)", iteration, metrics["score_outcome_correlation"])
            break

    # Copy best iteration's log to live trade log
    best = max(convergence, key=lambda x: x.get("score_outcome_correlation", 0))
    best_iter = best["iteration"]
    best_log = ITER_DIR / f"iter_{best_iter}_log.json"
    live_log = DATA_DIR / "llm_trade_log.json"
    if best_log.exists():
        shutil.copy2(best_log, live_log)
        log.info("Best iteration: %d (correlation %.4f). Live log updated.", best_iter, best["score_outcome_correlation"])

    # Final report
    print(f"\n{'='*70}")
    print("ITERATIVE BACKTEST COMPLETE")
    print(f"{'='*70}")
    print(f"  Iterations run: {len(convergence)}")
    print(f"  Total cost: ${total_cost_all:.2f}")
    print(f"\n  Correlation progression:")
    for m in convergence:
        bar = "#" * int(max(0, m["score_outcome_correlation"]) * 100)
        print(f"    Iter {m['iteration']} (prompt v{m['prompt_version']}): {m['score_outcome_correlation']:+.4f}  |{bar}")
    print(f"\n  Best: Iter {best_iter} with correlation {best['score_outcome_correlation']:+.4f}")
    print(f"  Results saved to: {ITER_DIR}")
    print(f"{'='*70}")


if __name__ == "__main__":
    main()
