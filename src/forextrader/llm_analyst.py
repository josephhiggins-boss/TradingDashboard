"""
LLM-powered market analysis using GPT-4o-mini.

Accepts a batch of news headlines and returns structured per-asset
sentiment with confidence scores. Designed to run twice daily
(before London and before NY session).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from openai import OpenAI

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """\
You are a senior forex, commodities, and crypto market analyst. You will receive a batch
of recent financial news headlines. Analyse them and return a JSON object with
exactly this schema:

{
  "summary": "<3-sentence overall market summary>",
  "asset_biases": {
    "EURUSD": {"bias": "bullish|bearish|neutral", "confidence": 0-100, "reasoning": "<1 sentence>"},
    "GBPUSD": {"bias": "bullish|bearish|neutral", "confidence": 0-100, "reasoning": "<1 sentence>"},
    "USDJPY": {"bias": "bullish|bearish|neutral", "confidence": 0-100, "reasoning": "<1 sentence>"},
    "XAUUSD": {"bias": "bullish|bearish|neutral", "confidence": 0-100, "reasoning": "<1 sentence>"},
    "AUDUSD": {"bias": "bullish|bearish|neutral", "confidence": 0-100, "reasoning": "<1 sentence>"},
    "BTCUSD": {"bias": "bullish|bearish|neutral", "confidence": 0-100, "reasoning": "<1 sentence>"},
    "ETHUSD": {"bias": "bullish|bearish|neutral", "confidence": 0-100, "reasoning": "<1 sentence>"}
  },
  "risk_events": ["<upcoming event that could cause volatility>", ...]
}

Rules:
- bias must be exactly one of: "bullish", "bearish", "neutral"
- confidence is 0-100 where 0=no opinion, 100=extreme conviction
- Only set confidence above 70 when headlines strongly and consistently point one direction
- If headlines are mixed or irrelevant for an asset, use "neutral" with low confidence
- risk_events should list 0-5 upcoming events (rate decisions, NFP, CPI, etc.)
- Return ONLY valid JSON, no markdown fences or extra text
"""


@dataclass
class AssetBias:
    bias: str       # "bullish", "bearish", "neutral"
    confidence: int  # 0-100
    reasoning: str

    def opposes(self, side: str) -> bool:
        """True if this bias opposes the given trade direction with high confidence."""
        if self.confidence < 70:
            return False
        if side == "BUY" and self.bias == "bearish":
            return True
        if side == "SELL" and self.bias == "bullish":
            return True
        return False


@dataclass
class AnalysisResult:
    summary: str
    asset_biases: dict[str, AssetBias]
    risk_events: list[str]
    timestamp: str
    raw_json: str = ""

    @staticmethod
    def from_json(raw: str, ts: str | None = None) -> AnalysisResult:
        data = json.loads(raw)
        biases = {}
        for sym, obj in data.get("asset_biases", {}).items():
            biases[sym] = AssetBias(
                bias=obj.get("bias", "neutral"),
                confidence=int(obj.get("confidence", 0)),
                reasoning=obj.get("reasoning", ""),
            )
        return AnalysisResult(
            summary=data.get("summary", ""),
            asset_biases=biases,
            risk_events=data.get("risk_events", []),
            timestamp=ts or datetime.now(timezone.utc).isoformat(),
            raw_json=raw,
        )


class LLMAnalyst:
    """Calls GPT-4o-mini to produce structured market sentiment analysis."""

    def __init__(self, api_key: str, model: str = "gpt-4o-mini") -> None:
        self._client = OpenAI(api_key=api_key)
        self._model = model

    def analyze(self, headlines: list[str]) -> AnalysisResult:
        """Send headlines to GPT-4o-mini and parse the JSON response."""
        if not headlines:
            return AnalysisResult(
                summary="No headlines available.",
                asset_biases={},
                risk_events=[],
                timestamp=datetime.now(timezone.utc).isoformat(),
            )

        headline_block = "\n".join(f"- {h}" for h in headlines[:60])
        user_msg = (
            f"Current UTC time: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')}\n\n"
            f"Headlines ({len(headlines)}):\n{headline_block}"
        )

        log.info("LLM analysis: sending %d headlines to %s", len(headlines), self._model)

        response = self._client.chat.completions.create(
            model=self._model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_msg},
            ],
            response_format={"type": "json_object"},
            temperature=0.3,
            max_tokens=1000,
        )

        raw = response.choices[0].message.content or "{}"
        log.info("LLM analysis complete: %d tokens used", response.usage.total_tokens if response.usage else 0)

        result = AnalysisResult.from_json(raw)
        result.raw_json = raw
        return result
