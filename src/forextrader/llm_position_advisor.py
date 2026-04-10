"""LLM advisor for managing open positions (hold / close / partial / SLTP)."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from openai import OpenAI

from forextrader.position_snapshot import PositionView

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """\
You manage OPEN forex trades. The strategy already entered; your job is risk management only.

Respond with JSON only (no markdown):
{
  "action": "hold" | "close_full" | "close_partial" | "set_levels",
  "close_fraction": 0.25,
  "new_sl": null,
  "new_tp": null,
  "reasoning": "brief",
  "confidence": 7
}

Rules:
- Default "hold" unless there is a clear reason to change something.
- If the user message includes "TP vs N-bar range" and shows the TP is far beyond recent
  highs/lows (multi-month unrealistic target), prefer "set_levels" to move TP to a sensible
  level near the stated sanity cap/floor unless the thesis is explicitly a major breakout.
- "close_full": exit now (e.g. thesis invalidated, major news, regime flip).
- "close_partial": take profit on part of the position; set close_fraction 0.2-0.5.
- "set_levels": adjust SL and/or TP — use absolute prices in new_sl / new_tp, or null to leave unchanged.
- Do not widen stops to hide losses; prefer tightening or closing if risk is wrong.
- If data is ambiguous, "hold".
"""


class LLMPositionAdvisor:
    def __init__(
        self,
        api_key: str,
        model: str = "gpt-4o-mini",
        timeout: float = 25.0,
    ) -> None:
        self._client = OpenAI(api_key=api_key, timeout=timeout)
        self._model = model

    def advise(
        self,
        pos: PositionView,
        *,
        bid: float,
        ask: float,
        pnl_pips: float,
        regime: str,
        macro_lines: str,
        bars_summary: str,
        history_context: str = "",
    ) -> dict[str, Any]:
        hist = f"{history_context}\n\n" if history_context.strip() else ""
        user = (
            f"=== POSITION ===\n"
            f"Symbol: {pos.symbol}  Side: {pos.side}  Volume: {pos.volume}\n"
            f"Entry: {pos.entry:.5f}  SL: {pos.sl:.5f}  TP: {pos.tp:.5f}\n"
            f"Strategy: {pos.strategy}  Demo: {pos.is_demo}\n"
            f"Current: bid={bid:.5f} ask={ask:.5f}  Unrealized ~ {pnl_pips:+.1f} pips\n"
            f"Regime: {regime}\n"
            f"{macro_lines}\n"
            f"{hist}"
            f"=== RECENT BARS (H1 summary) ===\n{bars_summary}\n"
        )
        t0 = time.perf_counter()
        try:
            resp = self._client.chat.completions.create(
                model=self._model,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user},
                ],
                temperature=0.2,
                max_tokens=400,
                response_format={"type": "json_object"},
            )
            raw = (resp.choices[0].message.content or "").strip()
            data = json.loads(raw)
            data["_latency_ms"] = (time.perf_counter() - t0) * 1000
            data["_tokens"] = (resp.usage.total_tokens if resp.usage else 0)
            return data
        except Exception:
            log.exception("LLM position advisor failed")
            return {
                "action": "hold",
                "close_fraction": 0.0,
                "new_sl": None,
                "new_tp": None,
                "reasoning": "advisor error, hold",
                "confidence": 5,
                "_latency_ms": (time.perf_counter() - t0) * 1000,
                "_tokens": 0,
            }
