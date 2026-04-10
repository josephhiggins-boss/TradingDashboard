"""
Per-signal LLM confidence scoring using GPT-4o.

Evaluates each trade signal individually with rich context:
- Technical: 20-bar price action, ATR, swing levels, momentum
- Macro: Fear & Greed index, sentiment bias, regime
- Portfolio: open positions, correlation exposure
- Self-learning: per-strategy, per-symbol, per-regime accuracy tracking

Returns a 1-10 score with reasoning and position adjustment.
Adaptive thresholds self-tune based on historical accuracy.

Cost: ~$0.02/call (~$0.42/month at 21 trades/month).
"""

from __future__ import annotations

import json
import logging
import math
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

SCORER_SYSTEM_PROMPT = """\
You are a disciplined forex risk filter. Strategies already passed trend/volatility checks.

YOUR JOB (in order of importance):

1) SL/TP REALISM — The context includes LONG LOOKBACK range (max high / min low over hundreds of bars),
   where price sits in that range, and TP distance in ATR. If Take Profit sits far beyond recent
   traded range (e.g. would require a multi-month breakout the context does not support), treat that
   as HIGH RISK: lower the score and prefer "skip" or "reduce_size". Do NOT ignore unrealistic TPs.

2) MACRO & EVENT RISK — "Upcoming economic events" and headlines in the context are the SAME risk
   picture the bot uses. If high-impact news is imminent for the relevant currencies, be conservative
   (lower score or "skip"). Sentiment and Fear & Greed still apply as below.

3) REGIME / PORTFOLIO — As before.

Do NOT re-argue EMA cross timing or RSI entries. DO judge TP/SL plausibility vs the given history
and scheduled events.

REGIME adjustments:
  TRENDING_UP + BUY:          +1
  TRENDING_DOWN + SELL:       +1
  TRENDING_UP + SELL:         -2
  TRENDING_DOWN + BUY:        -2
  RANGING + trend strategy:   -3
  RANGING + mean-reversion:   +1
  VOLATILE (any direction):   -3

MACRO (Fear & Greed):
  F&G < 20 + BUY:    -2
  F&G > 80 + SELL:   -2
  F&G 20-40 + BUY:   -1
  F&G 60-80 + SELL:  -1
  Sentiment aligned with signal: +1
  Sentiment against signal:      -1

VOLATILITY (ATR vs its average in context):
  ratio > 3.0x:   -2
  ratio > 2.0x:   -1

PORTFOLIO:
  3+ correlated USD exposures:  -3
  2 correlated:                 -1

Clamp score 1–10. Map to adjustment:
  score <= 2: "skip"
  score 3-4:  "reduce_size"
  score 5-6:  "widen_sl"
  score >= 7: "none"

If macro/history blocks are empty, default score 7, adjustment "none".

Return JSON only:
{
  "confidence": <integer 1-10>,
  "reasoning": "<1-2 short factors; mention TP/history or news if relevant>",
  "adjustment": "none|reduce_size|widen_sl|skip"
}
"""


@dataclass
class ScoreResult:
    confidence: int
    reasoning: str
    adjustment: str
    latency_ms: float = 0.0
    tokens_used: int = 0

    @staticmethod
    def default() -> ScoreResult:
        return ScoreResult(
            confidence=7,
            reasoning="LLM timeout/error, defaulting to cautious proceed",
            adjustment="reduce_size",
        )

    @staticmethod
    def from_json(raw: str) -> ScoreResult:
        data = json.loads(raw)
        return ScoreResult(
            confidence=max(1, min(10, int(data.get("confidence", 5)))),
            reasoning=data.get("reasoning", ""),
            adjustment=data.get("adjustment", "none"),
        )


@dataclass
class TradeLogEntry:
    timestamp: str
    symbol: str
    strategy: str
    side: str
    entry_price: float
    sl: float
    tp: float
    atr: float
    regime: str
    llm_score: int
    llm_reasoning: str
    llm_adjustment: str
    outcome: str = ""
    pnl_pips: float = 0.0
    context_summary: str = ""
    fear_greed: int = 0
    sentiment_bias: str = ""
    open_position_count: int = 0
    correlated_exposure: str = ""
    #: "live" = forward bot scoring; "llm_backtest" / "llm_iterative" = offline scripts (simulated outcomes).
    entry_source: str = "live"


@dataclass
class AdaptiveThresholds:
    """Dynamic score thresholds that self-tune based on actual performance."""
    skip_at_or_below: int = 2
    resize_at_or_below: int = 4
    go_above: int = 4

    def to_dict(self) -> dict:
        return {
            "skip_at_or_below": self.skip_at_or_below,
            "resize_at_or_below": self.resize_at_or_below,
            "go_above": self.go_above,
        }

    @staticmethod
    def from_dict(d: dict) -> AdaptiveThresholds:
        return AdaptiveThresholds(
            skip_at_or_below=d.get("skip_at_or_below", 2),
            resize_at_or_below=d.get("resize_at_or_below", 4),
            go_above=d.get("go_above", 4),
        )


class PerformanceAnalyzer:
    """Analyzes trade log to produce detailed accuracy reports and adaptive thresholds."""

    def __init__(self, trade_log: list[dict]) -> None:
        self._log = trade_log

    def build_report(self) -> str:
        """Build a comprehensive performance report for the LLM to learn from."""
        resolved = [t for t in self._log if t.get("outcome")]
        if len(resolved) < 10:
            return ""

        lines: list[str] = [f"\n=== YOUR ACCURACY REPORT ({len(resolved)} resolved trades) ===\n"]

        # Overall calibration
        recent = resolved[-100:]
        avg_score = sum(t.get("llm_score", 5) for t in recent) / len(recent)
        actual_wr = sum(1 for t in recent if t.get("pnl_pips", 0) > 0) / len(recent) * 100
        lines.append(f"Recent {len(recent)} trades: avg score {avg_score:.1f}, actual WR {actual_wr:.0f}%")
        if avg_score >= 7 and actual_wr < 45:
            lines.append("WARNING: You are OVERSCORING. Your high scores don't match outcomes. Be stricter.")
        elif avg_score <= 4 and actual_wr > 55:
            lines.append("NOTE: You are UNDERSCORING. Many trades you rated low actually won. Be more generous.")

        # Per-score-band accuracy
        bands = {"high (7-10)": (7, 10), "mid (5-6)": (5, 6), "low (1-4)": (1, 4)}
        for label, (lo, hi) in bands.items():
            band = [t for t in recent if lo <= t.get("llm_score", 0) <= hi]
            if not band:
                continue
            wins = sum(1 for t in band if t.get("pnl_pips", 0) > 0)
            wr = wins / len(band) * 100
            avg_pnl = sum(t.get("pnl_pips", 0) for t in band) / len(band)
            lines.append(f"  Score {label}: {len(band)} trades, {wr:.0f}% WR, avg {avg_pnl:+.1f} pips")

        # Per-strategy accuracy
        strat_data: dict[str, list[dict]] = defaultdict(list)
        for t in resolved:
            strat_data[t.get("strategy", "?")].append(t)

        lines.append("\nPer-strategy breakdown:")
        for strat, trades in sorted(strat_data.items()):
            high = [t for t in trades if t.get("llm_score", 0) >= 7]
            low = [t for t in trades if t.get("llm_score", 0) <= 4]
            high_wr = (sum(1 for t in high if t.get("pnl_pips", 0) > 0) / len(high) * 100) if high else 0
            low_wr = (sum(1 for t in low if t.get("pnl_pips", 0) > 0) / len(low) * 100) if low else 0
            total_wr = sum(1 for t in trades if t.get("pnl_pips", 0) > 0) / len(trades) * 100
            lines.append(
                f"  {strat}: {len(trades)} trades, {total_wr:.0f}% WR | "
                f"high-score WR: {high_wr:.0f}% ({len(high)}t) | low-score WR: {low_wr:.0f}% ({len(low)}t)"
            )

        # Per-symbol accuracy
        sym_data: dict[str, list[dict]] = defaultdict(list)
        for t in resolved:
            sym_data[t.get("symbol", "?")].append(t)

        lines.append("\nPer-symbol breakdown:")
        for sym, trades in sorted(sym_data.items()):
            total_wr = sum(1 for t in trades if t.get("pnl_pips", 0) > 0) / len(trades) * 100
            avg_pnl = sum(t.get("pnl_pips", 0) for t in trades) / len(trades)
            scores = [t.get("llm_score", 5) for t in trades]
            outcomes = [1 if t.get("pnl_pips", 0) > 0 else 0 for t in trades]
            corr = _correlation(scores, outcomes)
            lines.append(
                f"  {sym}: {len(trades)} trades, {total_wr:.0f}% WR, avg {avg_pnl:+.1f}p | "
                f"score-outcome correlation: {corr:+.2f}"
            )

        # Per-regime accuracy
        regime_data: dict[str, list[dict]] = defaultdict(list)
        for t in resolved:
            regime_data[t.get("regime", "?")].append(t)

        lines.append("\nPer-regime breakdown:")
        for regime, trades in sorted(regime_data.items()):
            high = [t for t in trades if t.get("llm_score", 0) >= 7]
            high_wr = (sum(1 for t in high if t.get("pnl_pips", 0) > 0) / len(high) * 100) if high else 0
            total_wr = sum(1 for t in trades if t.get("pnl_pips", 0) > 0) / len(trades) * 100
            lines.append(
                f"  {regime}: {len(trades)} trades, {total_wr:.0f}% WR | "
                f"high-score WR: {high_wr:.0f}% ({len(high)}t)"
            )

        # Top 5 worst misses (high score but big loss)
        scored_losses = [
            t for t in resolved
            if t.get("llm_score", 0) >= 7 and t.get("pnl_pips", 0) < -20
        ]
        scored_losses.sort(key=lambda t: t.get("pnl_pips", 0))
        if scored_losses:
            lines.append("\nWorst misses (you scored 7+ but lost big):")
            for t in scored_losses[:5]:
                lines.append(
                    f"  Score {t['llm_score']}: {t.get('side','')} {t.get('symbol','')} "
                    f"({t.get('strategy','')}) in {t.get('regime','')} -> {t['pnl_pips']:+.1f}p"
                )

        # Trades you skipped that would have won
        skipped_wins = [
            t for t in resolved
            if t.get("llm_score", 0) <= 3 and t.get("pnl_pips", 0) > 30
        ]
        if skipped_wins:
            lines.append(f"\nMissed opportunities (scored <=3 but would have won big): {len(skipped_wins)} trades")
            for t in skipped_wins[:3]:
                lines.append(
                    f"  Score {t['llm_score']}: {t.get('side','')} {t.get('symbol','')} "
                    f"({t.get('strategy','')}) in {t.get('regime','')} -> {t['pnl_pips']:+.1f}p"
                )

        return "\n".join(lines)

    def compute_thresholds(self) -> AdaptiveThresholds:
        """Compute adaptive thresholds from actual performance data."""
        resolved = [t for t in self._log if t.get("outcome")]
        if len(resolved) < 30:
            return AdaptiveThresholds()

        recent = resolved[-200:]
        thresholds = AdaptiveThresholds()

        high = [t for t in recent if t.get("llm_score", 0) >= 7]
        mid = [t for t in recent if 5 <= t.get("llm_score", 0) <= 6]
        low = [t for t in recent if t.get("llm_score", 0) <= 4]

        high_wr = (sum(1 for t in high if t.get("pnl_pips", 0) > 0) / len(high) * 100) if high else 50
        low_wr = (sum(1 for t in low if t.get("pnl_pips", 0) > 0) / len(low) * 100) if low else 50
        mid_wr = (sum(1 for t in mid if t.get("pnl_pips", 0) > 0) / len(mid) * 100) if mid else 50

        # If high-score WR drops below 45%, raise the go threshold
        if high_wr < 45 and len(high) >= 10:
            thresholds.resize_at_or_below = 5
            thresholds.go_above = 5
            log.info("Adaptive thresholds: raised go to >5 (high-score WR %.0f%%)", high_wr)
        elif high_wr < 40 and len(high) >= 10:
            thresholds.resize_at_or_below = 6
            thresholds.go_above = 6
            log.info("Adaptive thresholds: raised go to >6 (high-score WR %.0f%%)", high_wr)

        # If low-score WR rises above 40%, the model is too conservative
        if low_wr > 40 and len(low) >= 10:
            thresholds.skip_at_or_below = 1
            log.info("Adaptive thresholds: lowered skip to <=1 (low-score WR %.0f%%)", low_wr)

        # If mid-range performs well, let more through
        if mid_wr > 50 and len(mid) >= 10:
            thresholds.resize_at_or_below = 3
            thresholds.go_above = 3
            log.info("Adaptive thresholds: lowered resize to <=3 (mid-score WR %.0f%%)", mid_wr)

        # Bounds
        thresholds.skip_at_or_below = max(1, min(5, thresholds.skip_at_or_below))
        thresholds.resize_at_or_below = max(2, min(6, thresholds.resize_at_or_below))
        thresholds.go_above = max(2, min(8, thresholds.go_above))

        return thresholds


def _correlation(x: list, y: list) -> float:
    """Pearson correlation between two lists. Returns 0 if insufficient data."""
    if len(x) < 5 or len(x) != len(y):
        return 0.0
    try:
        mx = sum(x) / len(x)
        my = sum(y) / len(y)
        cov = sum((xi - mx) * (yi - my) for xi, yi in zip(x, y))
        sx = math.sqrt(sum((xi - mx) ** 2 for xi in x))
        sy = math.sqrt(sum((yi - my) ** 2 for yi in y))
        if sx == 0 or sy == 0:
            return 0.0
        return cov / (sx * sy)
    except Exception:
        return 0.0


class LLMScorer:
    """Per-signal confidence scorer using GPT-4o with adaptive learning."""

    def __init__(
        self,
        api_key: str,
        model: str = "gpt-4o",
        timeout: float = 15.0,
        trade_log_path: Path | None = None,
    ) -> None:
        from openai import OpenAI
        self._client = OpenAI(api_key=api_key)
        self._model = model
        self._timeout = timeout
        self._log_path = trade_log_path or Path("data/llm_trade_log.json")
        self._trade_log: list[dict] = self._load_log()
        self._analyzer = PerformanceAnalyzer(self._trade_log)
        self._performance_report: str = self._analyzer.build_report()
        self._thresholds: AdaptiveThresholds = self._analyzer.compute_thresholds()

    @property
    def thresholds(self) -> AdaptiveThresholds:
        return self._thresholds

    def _load_log(self) -> list[dict]:
        if self._log_path.exists():
            try:
                return json.loads(self._log_path.read_text())
            except (json.JSONDecodeError, OSError):
                log.warning("Failed to load trade log, starting fresh")
        return []

    def _save_log(self) -> None:
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log_path.write_text(json.dumps(self._trade_log, indent=2))

    def _refresh_analytics(self) -> None:
        """Rebuild performance report and thresholds from current log."""
        self._analyzer = PerformanceAnalyzer(self._trade_log)
        self._performance_report = self._analyzer.build_report()
        self._thresholds = self._analyzer.compute_thresholds()

    def build_context(
        self,
        signal: Any,
        df: pd.DataFrame,
        regime: str = "",
        calendar_events: str = "",
        news_headlines: list[str] | None = None,
        fear_greed: dict | None = None,
        sentiment_bias: dict | None = None,
        open_positions: list[dict] | None = None,
        *,
        history_lookback: int = 400,
        max_atr_beyond_extreme: float = 1.5,
    ) -> str:
        """Build the context payload for the LLM from technical + macro data."""
        last_20 = df.iloc[-20:] if len(df) >= 20 else df

        close = last_20["close"].values
        high = last_20["high"].values
        low = last_20["low"].values

        swing_high = float(np.nanmax(high))
        swing_low = float(np.nanmin(low))
        trend_dir = "UP" if close[-1] > close[0] else "DOWN" if close[-1] < close[0] else "FLAT"

        recent_5 = close[-5:] if len(close) >= 5 else close
        momentum = "bullish" if recent_5[-1] > recent_5[0] else "bearish"

        from forextrader.sl_tp_sanity import history_range_stats
        from forextrader.strategies import Side, _atr
        atr_series = _atr(df, 14)
        current_atr = float(atr_series.iloc[-1]) if not pd.isna(atr_series.iloc[-1]) else 0
        avg_atr = float(atr_series.rolling(100).mean().iloc[-1]) if len(atr_series) >= 100 else current_atr
        vol_ratio = current_atr / avg_atr if avg_atr > 0 else 1.0

        sl_dist = abs(signal.price - signal.sl)
        tp_dist = abs(signal.tp - signal.price)
        rr_ratio = tp_dist / sl_dist if sl_dist > 0 else 0

        context = (
            f"=== SIGNAL ===\n"
            f"Symbol: {signal.symbol}\n"
            f"Strategy: {signal.strategy}\n"
            f"Signal: {signal.side} at {signal.price:.5f}\n"
            f"Stop Loss: {signal.sl:.5f} ({sl_dist:.5f} away)\n"
            f"Take Profit: {signal.tp:.5f} ({tp_dist:.5f} away)\n"
            f"Risk:Reward: 1:{rr_ratio:.1f}\n"
            f"ATR: {current_atr:.5f} (ratio to avg: {vol_ratio:.2f}x)\n"
        )

        context += (
            f"\n=== TECHNICAL (last 20 bars) ===\n"
            f"Swing high: {swing_high:.5f}\n"
            f"Swing low: {swing_low:.5f}\n"
            f"20-bar trend: {trend_dir}\n"
            f"Last 5 bars momentum: {momentum}\n"
        )
        if swing_high > swing_low:
            pct = (close[-1] - swing_low) / (swing_high - swing_low) * 100
            context += f"Price position in range: {pct:.0f}%\n"

        # Long lookback — same window as SL/TP clamp (TP vs historical extremes)
        if len(df) >= 30 and current_atr > 0:
            hi_lb, lo_lb, n_lb = history_range_stats(df, history_lookback)
            ext = max_atr_beyond_extreme * current_atr
            cap_buy = hi_lb + ext
            floor_sell = lo_lb - ext
            last_px = float(df["close"].iloc[-1])
            if hi_lb > lo_lb:
                pct_lb = (last_px - lo_lb) / (hi_lb - lo_lb) * 100
            else:
                pct_lb = 50.0
            context += (
                f"\n=== LONG LOOKBACK ({n_lb} bars, same idea as TP sanity clamp) ===\n"
                f"Range high: {hi_lb:.5f}\nRange low: {lo_lb:.5f}\n"
                f"Last close in this range: {pct_lb:.0f}% (0%=range low, 100%=range high)\n"
                f"Allowed extension past extreme for breakouts: ±{max_atr_beyond_extreme:.2f} ATR "
                f"(≈ ±{ext:.5f})\n"
            )
            if signal.side == Side.BUY:
                beyond = (signal.tp - hi_lb) / current_atr
                context += (
                    f"BUY: TP vs range high — {beyond:+.2f} ATR beyond high "
                    f"(≤0 means TP at/below recent high); clamp cap ≈ {cap_buy:.5f}\n"
                )
            elif signal.side == Side.SELL:
                beyond = (lo_lb - signal.tp) / current_atr
                context += (
                    f"SELL: TP vs range low — {beyond:+.2f} ATR beyond low "
                    f"(≤0 means TP at/above recent low); clamp floor ≈ {floor_sell:.5f}\n"
                )

        if regime:
            context += f"\n=== REGIME ===\nMarket regime: {regime}\n"

        # Macro context
        if fear_greed:
            fg_val = fear_greed.get("value", "?")
            fg_label = fear_greed.get("label", "?")
            context += f"\n=== MACRO ===\nFear & Greed Index: {fg_val} ({fg_label})\n"

        if sentiment_bias:
            bias = sentiment_bias.get("bias", "neutral")
            score = sentiment_bias.get("score", 0)
            context += f"Sentiment bias for {signal.symbol}: {bias} (score: {score:+.2f})\n"

        if calendar_events:
            context += f"Upcoming economic events: {calendar_events}\n"

        if news_headlines:
            context += "Recent headlines:\n" + "\n".join(f"  - {h}" for h in news_headlines[:5]) + "\n"

        # Portfolio context
        if open_positions:
            context += f"\n=== PORTFOLIO ===\nOpen positions ({len(open_positions)}):\n"
            for pos in open_positions[:6]:
                sym = pos.get("symbol", "?")
                side = pos.get("side", "?")
                pnl = pos.get("pnl_pips", 0)
                context += f"  {side} {sym}: {pnl:+.1f} pips\n"
        else:
            context += "\n=== PORTFOLIO ===\nNo open positions.\n"

        # Performance report (self-learning)
        if self._performance_report:
            context += self._performance_report

        return context

    def score_signal(
        self,
        signal: Any,
        df: pd.DataFrame,
        regime: str = "",
        calendar_events: str = "",
        news_headlines: list[str] | None = None,
        fear_greed: dict | None = None,
        sentiment_bias: dict | None = None,
        open_positions: list[dict] | None = None,
        *,
        history_lookback: int = 400,
        max_atr_beyond_extreme: float = 1.5,
    ) -> ScoreResult:
        """Score a signal using GPT-4o. Returns ScoreResult."""
        context = self.build_context(
            signal, df, regime, calendar_events, news_headlines,
            fear_greed, sentiment_bias, open_positions,
            history_lookback=history_lookback,
            max_atr_beyond_extreme=max_atr_beyond_extreme,
        )

        start = time.time()
        try:
            response = self._client.chat.completions.create(
                model=self._model,
                messages=[
                    {"role": "system", "content": SCORER_SYSTEM_PROMPT},
                    {"role": "user", "content": context},
                ],
                response_format={"type": "json_object"},
                temperature=0.2,
                max_tokens=300,
            )
            raw = response.choices[0].message.content or "{}"
            result = ScoreResult.from_json(raw)
            result.latency_ms = (time.time() - start) * 1000
            result.tokens_used = response.usage.total_tokens if response.usage else 0
            log.info(
                "LLM score for %s %s %s: %d/10 (%s) [%dms, %d tokens]",
                signal.side, signal.symbol, signal.strategy,
                result.confidence, result.adjustment,
                int(result.latency_ms), result.tokens_used,
            )
            return result
        except Exception:
            log.warning("LLM scoring failed, using default", exc_info=True)
            result = ScoreResult.default()
            result.latency_ms = (time.time() - start) * 1000
            return result

    def log_trade(self, entry: TradeLogEntry) -> None:
        """Append a trade entry to the persistent log."""
        self._trade_log.append({
            "timestamp": entry.timestamp,
            "symbol": entry.symbol,
            "strategy": entry.strategy,
            "side": entry.side,
            "entry_price": entry.entry_price,
            "sl": entry.sl,
            "tp": entry.tp,
            "atr": entry.atr,
            "regime": entry.regime,
            "llm_score": entry.llm_score,
            "llm_reasoning": entry.llm_reasoning,
            "llm_adjustment": entry.llm_adjustment,
            "outcome": entry.outcome,
            "pnl_pips": entry.pnl_pips,
            "context_summary": entry.context_summary,
            "fear_greed": entry.fear_greed,
            "sentiment_bias": entry.sentiment_bias,
            "open_position_count": entry.open_position_count,
            "correlated_exposure": entry.correlated_exposure,
            "entry_source": entry.entry_source,
        })
        self._save_log()

    def update_trade_outcome(self, symbol: str, strategy: str, outcome: str, pnl_pips: float) -> None:
        """Update the most recent unresolved trade for this symbol/strategy."""
        for entry in reversed(self._trade_log):
            if (entry.get("symbol") == symbol
                    and entry.get("strategy") == strategy
                    and not entry.get("outcome")):
                entry["outcome"] = outcome
                entry["pnl_pips"] = pnl_pips
                self._save_log()
                self._refresh_analytics()
                return

    def score_historical_trade(
        self,
        signal_data: dict,
        bars_context: list[dict],
        regime: str = "",
        fear_greed: dict | None = None,
        sentiment_bias: dict | None = None,
        open_positions: list[dict] | None = None,
    ) -> ScoreResult:
        """Score a historical backtest trade with full context."""
        close = [b["close"] for b in bars_context]
        high = [b["high"] for b in bars_context]
        low = [b["low"] for b in bars_context]

        swing_high = max(high) if high else 0
        swing_low = min(low) if low else 0
        trend_dir = "UP" if close[-1] > close[0] else "DOWN" if close[-1] < close[0] else "FLAT"
        recent_5 = close[-5:] if len(close) >= 5 else close
        momentum = "bullish" if recent_5[-1] > recent_5[0] else "bearish"

        sl_dist = abs(signal_data["price"] - signal_data["sl"])
        tp_dist = abs(signal_data["tp"] - signal_data["price"])
        rr_ratio = tp_dist / sl_dist if sl_dist > 0 else 0
        atr = signal_data.get("atr", 0)

        atr_ratio = signal_data.get("atr_ratio", 1.0)
        context = (
            f"=== SIGNAL ===\n"
            f"Symbol: {signal_data['symbol']}\n"
            f"Strategy: {signal_data['strategy']}\n"
            f"Signal: {signal_data['side']} at {signal_data['price']:.5f}\n"
            f"Stop Loss: {signal_data['sl']:.5f} ({sl_dist:.5f} away)\n"
            f"Take Profit: {signal_data['tp']:.5f} ({tp_dist:.5f} away)\n"
            f"Risk:Reward: 1:{rr_ratio:.1f}\n"
            f"ATR: {atr:.5f} (ratio to avg: {atr_ratio:.2f}x)\n"
            f"\n=== TECHNICAL (last 20 bars) ===\n"
            f"Swing high: {swing_high:.5f}\n"
            f"Swing low: {swing_low:.5f}\n"
            f"20-bar trend: {trend_dir}\n"
            f"Last 5 bars momentum: {momentum}\n"
        )
        if swing_high > swing_low:
            pct = (close[-1] - swing_low) / (swing_high - swing_low) * 100
            context += f"Price position in range: {pct:.0f}%\n"

        if regime:
            context += f"\n=== REGIME ===\nMarket regime: {regime}\n"

        if fear_greed:
            context += f"\n=== MACRO ===\nFear & Greed Index: {fear_greed.get('value', '?')} ({fear_greed.get('label', '?')})\n"

        if sentiment_bias:
            context += f"Sentiment bias: {sentiment_bias.get('bias', 'neutral')} (score: {sentiment_bias.get('score', 0):+.2f})\n"

        if open_positions:
            context += f"\n=== PORTFOLIO ===\nOpen positions: {len(open_positions)}\n"
        else:
            context += "\n=== PORTFOLIO ===\nNo open positions.\n"

        if self._performance_report:
            context += self._performance_report

        start = time.time()
        try:
            response = self._client.chat.completions.create(
                model=self._model,
                messages=[
                    {"role": "system", "content": SCORER_SYSTEM_PROMPT},
                    {"role": "user", "content": context},
                ],
                response_format={"type": "json_object"},
                temperature=0.2,
                max_tokens=300,
            )
            raw = response.choices[0].message.content or "{}"
            result = ScoreResult.from_json(raw)
            result.latency_ms = (time.time() - start) * 1000
            result.tokens_used = response.usage.total_tokens if response.usage else 0
            return result
        except Exception:
            log.warning("LLM historical scoring failed", exc_info=True)
            result = ScoreResult.default()
            result.latency_ms = (time.time() - start) * 1000
            return result
