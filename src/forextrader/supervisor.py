"""AI Trade Supervisor -- gate between signal generation and execution.

Combines economic calendar, market regime, correlation, and LLM per-signal
confidence scoring into a single approve() call that returns go / skip / resize.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from forextrader.calendar_filter import CalendarFilter
from forextrader.regime import Regime, RegimeDetector
from forextrader.strategies import Side, Signal

log = logging.getLogger(__name__)

_DECISION_LOG_MAX = 200


@dataclass
class Approval:
    action: str  # "go", "skip", "resize"
    reason: str = ""
    factor: float = 1.0  # lot size multiplier (only meaningful for "resize")


# Correlation groups: positions that share the same USD directional exposure.
# Taking 2+ positions in the same group doubles your risk on that currency.
_CORRELATION_GROUPS: dict[str, list[tuple[str, Side]]] = {
    "USD_LONG": [
        ("EURUSD", Side.SELL),
        ("GBPUSD", Side.SELL),
        ("AUDUSD", Side.SELL),
        ("NZDUSD", Side.SELL),
        ("USDJPY", Side.BUY),
        ("USDCAD", Side.BUY),
        ("USDCHF", Side.BUY),
        ("XAUUSD", Side.SELL),
        ("BTCUSD", Side.SELL),
        ("ETHUSD", Side.SELL),
    ],
    "USD_SHORT": [
        ("EURUSD", Side.BUY),
        ("GBPUSD", Side.BUY),
        ("AUDUSD", Side.BUY),
        ("NZDUSD", Side.BUY),
        ("USDJPY", Side.SELL),
        ("USDCAD", Side.SELL),
        ("USDCHF", Side.SELL),
        ("XAUUSD", Side.BUY),
        ("BTCUSD", Side.BUY),
        ("ETHUSD", Side.BUY),
    ],
}

MAX_PER_CORRELATION_GROUP = 2


class TradeSupervisor:
    """Central gate that every signal must pass before execution."""

    def __init__(
        self,
        calendar: CalendarFilter | None = None,
        regime_detector: RegimeDetector | None = None,
        sentiment: Any | None = None,
        llm_scorer: Any | None = None,
        openai_api_key: str | None = None,
        buffer_before_hours: float = 4.0,
        buffer_after_hours: float = 1.0,
        data_dir: Path | None = None,
        llm_history_lookback_bars: int = 400,
        llm_max_atr_beyond_extreme: float = 1.5,
    ) -> None:
        self._calendar = calendar or CalendarFilter(
            buffer_before_hours=buffer_before_hours,
            buffer_after_hours=buffer_after_hours,
        )
        self._regime = regime_detector or RegimeDetector()
        self._sentiment = sentiment
        self._llm_scorer = llm_scorer
        if self._llm_scorer is None and openai_api_key:
            from forextrader.llm_scorer import LLMScorer
            self._llm_scorer = LLMScorer(api_key=openai_api_key)
        self._data_dir = data_dir or Path("data")
        self._decision_log_path = self._data_dir / "decision_log.json"
        self._last_regime: dict[str, str] = {}
        self._llm_history_lookback_bars = llm_history_lookback_bars
        self._llm_max_atr_beyond_extreme = llm_max_atr_beyond_extreme

    def close(self) -> None:
        self._calendar.close()

    def approve(
        self,
        signal: Signal,
        df: pd.DataFrame,
        open_positions: set[str] | None = None,
        open_sides: dict[str, Side] | None = None,
    ) -> Approval:
        """Run all checks on a signal. Returns Approval with action and reason.

        Args:
            signal: The trade signal to evaluate.
            df: OHLC DataFrame for the signal's symbol (used for regime detection).
            open_positions: Set of symbols with open positions.
            open_sides: Map of symbol -> Side for open positions (for correlation check).
        """
        # 1. Economic calendar filter
        blocked, reason = self._calendar.has_upcoming_event(signal.symbol)
        if blocked:
            result = Approval(action="skip", reason=f"Calendar: {reason}")
            self._log_decision(signal, result, gate="calendar", regime="unknown")
            return result

        # 2. Market regime filter
        regime = self._regime.detect(df)
        self._last_regime[signal.symbol] = regime.value
        if not self._regime.is_compatible(signal.strategy, regime):
            result = Approval(
                action="skip",
                reason=f"Regime: {regime.value} incompatible with {signal.strategy}",
            )
            self._log_decision(signal, result, gate="regime", regime=regime.value)
            return result

        # 3. Correlation guard
        if open_sides:
            corr_result = self._check_correlation(signal, open_sides)
            if corr_result is not None:
                self._log_decision(signal, corr_result, gate="correlation", regime=regime.value)
                return corr_result

        # 4. LLM per-signal confidence scorer (replaces old sentiment check)
        llm_score = None
        llm_reasoning = None
        if self._llm_scorer is not None:
            llm_result = self._score_with_llm(signal, df, regime)
            if llm_result is not None:
                llm_score = self._last_llm_score
                llm_reasoning = self._last_llm_reasoning
                self._log_decision(
                    signal,
                    llm_result,
                    gate="llm",
                    regime=regime.value,
                    llm_score=llm_score,
                    llm_reasoning=llm_reasoning,
                    llm_adjustment=self._last_llm_adjustment,
                )
                return llm_result
        elif self._sentiment is not None:
            llm_result = self._check_llm_sentiment(signal)
            if llm_result is not None:
                self._log_decision(signal, llm_result, gate="llm_sentiment", regime=regime.value)
                return llm_result

        final = Approval(
            action="go",
            reason=f"Approved (regime={regime.value})",
        )
        self._log_decision(
            signal,
            final,
            gate="approved",
            regime=regime.value,
            llm_score=llm_score,
            llm_reasoning=llm_reasoning,
            llm_adjustment=None,
        )
        return final

    def _check_correlation(
        self,
        signal: Signal,
        open_sides: dict[str, Side],
    ) -> Approval | None:
        """Block if too many positions in the same correlation group."""
        for group_name, members in _CORRELATION_GROUPS.items():
            # Is the new signal in this group?
            signal_in_group = (signal.symbol, signal.side) in members
            if not signal_in_group:
                continue

            count = 0
            for sym, side in open_sides.items():
                if (sym, side) in members:
                    count += 1

            if count >= MAX_PER_CORRELATION_GROUP:
                return Approval(
                    action="skip",
                    reason=f"Correlation: {count} positions already in {group_name} group",
                )

        return None

    _last_llm_score: int | None = None
    _last_llm_reasoning: str | None = None
    _last_llm_adjustment: str | None = None

    def _score_with_llm(
        self, signal: Signal, df: pd.DataFrame, regime: Regime,
    ) -> Approval | None:
        """Use the per-signal LLM scorer to evaluate trade quality."""
        from forextrader.llm_scorer import ScoreResult, TradeLogEntry

        calendar_info = ""
        blocked, reason = self._calendar.has_upcoming_event(signal.symbol)
        if reason:
            calendar_info = reason

        news: list[str] = []
        fear_greed: dict | None = None
        sentiment_bias: dict | None = None
        if self._sentiment is not None:
            state = self._sentiment.get_state()
            news = [h.title for h in state.headlines[:5] if signal.symbol in getattr(h, 'relevant_assets', [])]
            fear_greed = {
                "value": state.fear_greed_value,
                "label": state.fear_greed_label,
            }
            asset_score = state.asset_scores.get(signal.symbol)
            if asset_score is not None:
                bias = "bullish" if asset_score > 0.1 else ("bearish" if asset_score < -0.1 else "neutral")
                sentiment_bias = {"bias": bias, "score": round(asset_score, 2)}

        open_positions: list[dict] = []
        try:
            op_path = self._data_dir / "open_positions.json"
            if op_path.exists():
                raw = json.loads(op_path.read_text(encoding="utf-8"))
                open_positions = [
                    {"symbol": p.get("symbol"), "side": p.get("side"), "pnl_pips": p.get("pnl_pips", 0)}
                    for p in raw
                ]
        except Exception:
            pass

        correlated_count = sum(1 for p in open_positions if "USD" in p.get("symbol", ""))
        corr_desc = f"{correlated_count} USD-correlated positions open" if correlated_count else ""

        result: ScoreResult = self._llm_scorer.score_signal(
            signal, df,
            regime=regime.value,
            calendar_events=calendar_info,
            news_headlines=news if news else None,
            fear_greed=fear_greed,
            sentiment_bias=sentiment_bias,
            open_positions=open_positions if open_positions else None,
            history_lookback=self._llm_history_lookback_bars,
            max_atr_beyond_extreme=self._llm_max_atr_beyond_extreme,
        )

        self._last_llm_score = result.confidence
        self._last_llm_reasoning = result.reasoning
        self._last_llm_adjustment = result.adjustment

        self._llm_scorer.log_trade(TradeLogEntry(
            timestamp=datetime.now(timezone.utc).isoformat(),
            symbol=signal.symbol,
            strategy=signal.strategy,
            side=signal.side.value,
            entry_price=signal.price,
            sl=signal.sl,
            tp=signal.tp,
            atr=signal.atr,
            regime=regime.value,
            llm_score=result.confidence,
            llm_reasoning=result.reasoning,
            llm_adjustment=result.adjustment,
            fear_greed=fear_greed.get("value", 0) if fear_greed else 0,
            sentiment_bias=sentiment_bias.get("bias", "") if sentiment_bias else "",
            open_position_count=len(open_positions),
            correlated_exposure=corr_desc,
            entry_source="live",
        ))

        # Use adaptive thresholds instead of hardcoded values
        t = self._llm_scorer.thresholds

        if result.confidence <= t.skip_at_or_below or result.adjustment == "skip":
            return Approval(
                action="skip",
                reason=f"LLM score {result.confidence}/10: {result.reasoning}",
            )

        if result.confidence <= t.resize_at_or_below or result.adjustment == "reduce_size":
            return Approval(
                action="resize",
                factor=0.5,
                reason=f"LLM score {result.confidence}/10 (half size): {result.reasoning}",
            )

        if result.adjustment == "widen_sl":
            return Approval(
                action="go",
                reason=f"LLM score {result.confidence}/10 (widen SL +0.5 ATR): {result.reasoning}",
            )

        return Approval(
            action="go",
            reason=f"LLM score {result.confidence}/10: {result.reasoning}",
        )

    def _check_llm_sentiment(self, signal: Signal) -> Approval | None:
        """Use LLM analysis to skip or resize trades."""
        latest = getattr(self._sentiment, "latest_llm_analysis", None)
        if latest is None:
            return None

        biases = getattr(latest, "asset_biases", {})
        bias = biases.get(signal.symbol)
        if bias is None:
            return None

        opposes = getattr(bias, "opposes", None)
        if opposes is None or not callable(opposes):
            return None

        confidence = getattr(bias, "confidence", 0)
        if opposes(signal.side.value):
            if confidence >= 70:
                return Approval(
                    action="skip",
                    reason=(
                        f"LLM: {bias.bias} on {signal.symbol} "
                        f"({confidence}% confidence: {getattr(bias, 'reasoning', '')})"
                    ),
                )
            if confidence >= 50:
                return Approval(
                    action="resize",
                    factor=0.5,
                    reason=(
                        f"LLM: moderate {bias.bias} on {signal.symbol} "
                        f"({confidence}% confidence) -- half size"
                    ),
                )

        return None

    def _log_decision(
        self,
        signal: Signal,
        approval: Approval,
        gate: str,
        regime: str,
        llm_score: int | None = None,
        llm_reasoning: str | None = None,
        llm_adjustment: str | None = None,
    ) -> None:
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "symbol": signal.symbol,
            "strategy": signal.strategy,
            "side": signal.side.value,
            "action": approval.action,
            "reason": approval.reason,
            "gate": gate,
            "regime": regime,
            "llm_score": llm_score,
            "llm_reasoning": llm_reasoning,
            "entry": round(signal.price, 5),
            "sl": round(signal.sl, 5),
            "tp": round(signal.tp, 5),
        }
        if llm_adjustment is not None:
            entry["llm_adjustment"] = llm_adjustment
        try:
            entries: list[dict] = []
            if self._decision_log_path.exists():
                raw = self._decision_log_path.read_text(encoding="utf-8")
                entries = json.loads(raw) if raw.strip() else []
            entries.append(entry)
            if len(entries) > _DECISION_LOG_MAX:
                entries = entries[-_DECISION_LOG_MAX:]
            self._decision_log_path.parent.mkdir(parents=True, exist_ok=True)
            self._decision_log_path.write_text(
                json.dumps(entries, indent=None, ensure_ascii=False), encoding="utf-8",
            )
        except Exception:
            log.debug("Failed to write decision log", exc_info=True)

    @property
    def regime_detector(self) -> RegimeDetector:
        return self._regime

    @property
    def calendar(self) -> CalendarFilter:
        return self._calendar

    @property
    def llm_scorer(self) -> Any:
        return self._llm_scorer

    @property
    def last_regime(self) -> dict[str, str]:
        return self._last_regime
