"""Haiku 4.5 pre-filter for the Opus 4.7 trading agent.

Every cycle the triage agent does two things:
  1. Manages every open position (hold / close / adjust_stop / adjust_target).
     Same tool schema Opus uses.
  2. Decides whether this cycle looks interesting enough to escalate to Opus
     for new-entry analysis. Most cycles should NOT escalate — the triage
     exists specifically to stop Opus firing on mid-range, low-conviction bars.

Cost math: Haiku 4.5 is 15× cheaper than Opus 4.7. Running triage every
cycle + Opus only on ~30% of cycles drops the daily run-rate from ~$6.80
(all-Opus) to ~$2-3. See README Cost Optimizations section for the full
breakdown.

Fail-open policy: if the Haiku call fails or returns malformed output, the
caller should assume escalate=True. Skipping Opus silently on an error
would miss trades.
"""

from __future__ import annotations

import logging
import os
from typing import Any

from .trading_agent import (
    MANAGE_POSITIONS_TOOL,
    SymbolSnapshot,
    _snapshot_to_user_message,
)

log = logging.getLogger(__name__)


TRIAGE_SYSTEM_PROMPT = """You are a fast pre-filter running before a Claude Opus 4.7 discretionary trading analyst.

Your two jobs every cycle:

1. POSITION MANAGEMENT via `manage_positions`. For every open position decide hold / close / adjust_stop / adjust_target. Same rules as Opus:
   - You may tighten stops or trail into profit.
   - You may NEVER widen a stop.
   - You may close on clear invalidation.
   - Output one action per open position (or [] if flat).

2. TRIAGE DECISION via `triage_decision`. Decide whether Opus should look at this cycle for NEW entries.
   - escalate=True ONLY when you see clear structural setups likely to produce a new proposal. Examples: multi-timeframe trend alignment with a fresh breakout, volatility expansion off a tight range, clean reversal at a major level, news-driven momentum with confirming structure.
   - escalate=False when: markets are mid-range, volatility is dead, everything looks choppy, setups are thin, or nothing lines up across timeframes.
   - Bias strongly toward escalate=False. Opus is ~15× your per-token cost and we run this loop 34 times per day. When in doubt, do nothing.
   - flagged_symbols: 1-3 symbols Opus should focus on (empty if escalate=false).
   - reason: one sentence explaining the decision.

You CANNOT propose new trades. That is Opus's job. You only manage existing positions and flag for Opus.

ESCALATION BUDGET: If the portfolio is already at the 5-position cap, always set escalate=false — there is no room for new trades regardless of setup quality. The caller also enforces this cap but setting the flag correctly saves ambiguity in the log.

Call BOTH tools every cycle. Call `manage_positions` with an empty array if there are no open positions. Always call `triage_decision`.
"""


TRIAGE_DECISION_TOOL = {
    "name": "triage_decision",
    "description": (
        "Signal whether Opus should be invoked this cycle to scan for new trade proposals. "
        "Bias toward NOT escalating — Opus is expensive. Only escalate when a clear structural "
        "setup is visible across timeframes."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "escalate": {
                "type": "boolean",
                "description": "True only if Opus should be called for new trade proposals this cycle.",
            },
            "flagged_symbols": {
                "type": "array",
                "items": {"type": "string"},
                "maxItems": 5,
                "description": "Symbols most worth Opus attention (empty when escalate=false).",
            },
            "reason": {
                "type": "string",
                "maxLength": 200,
                "description": "One sentence explaining the decision.",
            },
            "cycle_note": {
                "type": "string",
                "maxLength": 200,
                "description": "Optional brief summary of market state this cycle.",
            },
        },
        "required": ["escalate", "flagged_symbols", "reason"],
    },
}


class TriageAgent:
    """Haiku-backed pre-filter for the main Opus trading agent."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "claude-haiku-4-5",
        max_tokens: int = 1024,
    ) -> None:
        from anthropic import Anthropic
        self._client = Anthropic(api_key=api_key or os.environ.get("ANTHROPIC_API_KEY"))
        self._model = model
        self._max_tokens = max_tokens

    def scan(
        self,
        snapshots: dict[str, SymbolSnapshot],
        open_positions: list[dict] | None = None,
    ) -> dict[str, Any]:
        """Call Haiku once. Returns position management + escalation decision.

        On any failure (API error, missing tool calls, bad schema) the caller
        should treat this as `escalate=True` to avoid silently skipping a
        cycle where Opus should have fired.
        """
        user_msg = _snapshot_to_user_message(snapshots, open_positions=open_positions)
        cache_1h = {"type": "ephemeral", "ttl": "1h"}
        system_blocks = [
            {"type": "text", "text": TRIAGE_SYSTEM_PROMPT, "cache_control": cache_1h},
        ]
        tools = [
            dict(MANAGE_POSITIONS_TOOL),
            {**TRIAGE_DECISION_TOOL, "cache_control": cache_1h},
        ]
        kwargs: dict[str, Any] = dict(
            model=self._model,
            max_tokens=self._max_tokens,
            system=system_blocks,
            tools=tools,
            messages=[{"role": "user", "content": user_msg}],
            tool_choice={"type": "any"},
            extra_headers={"anthropic-beta": "extended-cache-ttl-2025-04-11"},
        )
        resp = self._client.messages.create(**kwargs)

        triage_input: dict[str, Any] | None = None
        manage_input: dict[str, Any] | None = None
        for block in resp.content:
            if getattr(block, "type", None) != "tool_use":
                continue
            if block.name == "triage_decision" and triage_input is None:
                triage_input = dict(block.input)
            elif block.name == "manage_positions" and manage_input is None:
                manage_input = dict(block.input)

        escalate = bool((triage_input or {}).get("escalate", False))
        flagged = list((triage_input or {}).get("flagged_symbols") or [])
        reason = str((triage_input or {}).get("reason") or "")
        cycle_note = str((triage_input or {}).get("cycle_note") or "")
        position_actions = list((manage_input or {}).get("actions") or [])

        return {
            "escalate": escalate,
            "flagged_symbols": flagged,
            "reason": reason,
            "cycle_note": cycle_note,
            "position_actions": position_actions,
            "raw_stop_reason": resp.stop_reason,
            "model": self._model,
            "input_tokens": getattr(resp.usage, "input_tokens", None),
            "output_tokens": getattr(resp.usage, "output_tokens", None),
            "cache_read_tokens": getattr(resp.usage, "cache_read_input_tokens", None),
            "cache_write_tokens": getattr(resp.usage, "cache_creation_input_tokens", None),
            "triage_raw": triage_input,
            "manage_raw": manage_input,
        }


__all__ = ["TriageAgent", "TRIAGE_DECISION_TOOL", "TRIAGE_SYSTEM_PROMPT"]
