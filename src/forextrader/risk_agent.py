"""Portfolio-level risk envelope agent (Claude Opus + tool use).

Runs periodically (e.g. hourly). Observes open positions, strategy performance,
market sentiment, and upcoming events; writes data/risk_config.json that
runner.py consumes at signal-gate time.

This is intentionally a tier ABOVE the per-signal supervisor:
  * supervisor.approve() -- tactical, per-signal: is THIS trade OK right now?
  * risk_agent            -- strategic, per-envelope: what's our overall posture?

Tool design: exactly one write tool (write_risk_config). Everything else is
read-only. The agent observes freely and acts through one narrow channel.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

try:
    from anthropic import Anthropic
    from anthropic.types import Message, ToolUseBlock, TextBlock
    _ANTHROPIC_AVAILABLE = True
except ImportError:
    Anthropic = None  # type: ignore
    _ANTHROPIC_AVAILABLE = False

log = logging.getLogger(__name__)

RISK_CONFIG_FILENAME = "risk_config.json"
DEFAULT_EXPIRY_HOURS = 2
MAX_TOOL_TURNS = 12


SYSTEM_PROMPT = """\
You are the portfolio risk manager for an automated multi-strategy forex + crypto
trading bot. Per-signal entry quality is already scored by another LLM. YOUR job
is to set the overall risk envelope: per-symbol size multipliers, any symbols
to block, and a global multiplier.

You have read-only tools to observe:
  * open_positions        -- what's live right now
  * strategy_performance  -- historical profit factor per strategy/symbol
  * market_sentiment      -- cached analyst biases and fear/greed
  * daily_risk_status     -- consecutive losses, today's P&L, circuit-breaker state
  * upcoming_events       -- economic calendar for next 12h
  * recent_decisions      -- last 50 supervisor decisions (approved/skipped/resized)

And ONE write tool:
  * write_risk_config     -- commits your decisions. Call this exactly once at the end.

RULES:
  1. Default to 1.0 multipliers and no blocks. Only deviate when you have evidence.
  2. Blocking a symbol means NO new entries on it until the next agent run. Use
     sparingly -- e.g. high-impact event within 2 hours, or PF trending < 0.8.
  3. Multipliers are floats in [0.0, 1.5]. >1.0 only when a symbol has PF floor
     > 1.3 on recent OOS and no adverse events pending.
  4. Global multiplier in [0.3, 1.0]. Drop below 1.0 when regime is volatile,
     daily losses are accumulating, or multiple USD events loom.
  5. Be concise in your reasoning -- this is logged for later review.
  6. Use 2-5 tool calls typically. Do not loop indefinitely.
  7. If tools return empty/missing data, default to conservative 1.0 and note the
     gap in reasoning. Never fabricate data.

Output budget: you will hit a turn limit. Call write_risk_config as soon as you
have enough information to act -- perfect data is not required.
"""


TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_open_positions",
        "description": "Return currently open trading positions with side, P&L in pips, age, and strategy.",
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "get_strategy_performance",
        "description": (
            "Return bootstrap profit-factor stats per (strategy, symbol). "
            "Includes PF, PF floor (5th percentile), sample size, and win rate."
        ),
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "get_market_sentiment",
        "description": (
            "Return the latest cached market analyst output: per-asset bias "
            "(bullish/bearish/neutral) with confidence, fear & greed index, "
            "and flagged risk events. This is produced by a separate news LLM -- "
            "do not re-analyze news, just consume this."
        ),
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "get_daily_risk_status",
        "description": (
            "Return today's risk metrics: consecutive stop-losses, wins/losses, "
            "total P&L pips, and whether the hard circuit-breaker has tripped."
        ),
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "get_upcoming_events",
        "description": (
            "Return high-impact economic events in the next N hours per symbol."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "hours_ahead": {
                    "type": "number",
                    "description": "Lookahead window in hours (default 12).",
                    "default": 12,
                },
            },
            "required": [],
        },
    },
    {
        "name": "get_recent_decisions",
        "description": (
            "Return the last ~50 supervisor decisions (signal -> approve/skip/resize) "
            "with reasoning. Useful for spotting a symbol being repeatedly skipped "
            "or a strategy drifting."
        ),
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "write_risk_config",
        "description": (
            "Commit the risk envelope. Call this ONCE when you're ready to act. "
            "After this, the session ends and the config takes effect on the next "
            "runner loop."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "global_multiplier": {
                    "type": "number",
                    "description": "Lot size multiplier applied to all symbols. Range [0.3, 1.0].",
                },
                "symbol_multipliers": {
                    "type": "object",
                    "description": (
                        "Per-symbol lot multipliers. Applied on top of global_multiplier. "
                        "Any symbol not listed defaults to 1.0. Range [0.0, 1.5]."
                    ),
                    "additionalProperties": {"type": "number"},
                },
                "blocked_symbols": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Symbols that should receive NO new entries until the next agent run.",
                },
                "summary": {
                    "type": "string",
                    "description": "One-sentence overall posture statement.",
                },
                "reasoning": {
                    "type": "string",
                    "description": "2-5 sentence rationale for the chosen envelope.",
                },
                "expires_hours": {
                    "type": "number",
                    "description": "How long this config remains valid (default 2 hours).",
                    "default": DEFAULT_EXPIRY_HOURS,
                },
            },
            "required": [
                "global_multiplier",
                "symbol_multipliers",
                "blocked_symbols",
                "summary",
                "reasoning",
            ],
        },
    },
]


@dataclass
class RiskConfig:
    generated_at: str
    expires_at: str
    global_multiplier: float
    symbol_multipliers: dict[str, float]
    blocked_symbols: list[str]
    summary: str
    reasoning: str
    model: str
    tool_calls_used: int = 0
    token_usage: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "expires_at": self.expires_at,
            "global_multiplier": self.global_multiplier,
            "symbol_multipliers": self.symbol_multipliers,
            "blocked_symbols": self.blocked_symbols,
            "summary": self.summary,
            "reasoning": self.reasoning,
            "model": self.model,
            "tool_calls_used": self.tool_calls_used,
            "token_usage": self.token_usage,
        }

    @staticmethod
    def default(model: str = "none") -> RiskConfig:
        now = datetime.now(timezone.utc)
        return RiskConfig(
            generated_at=now.isoformat(timespec="seconds"),
            expires_at=(now + timedelta(hours=DEFAULT_EXPIRY_HOURS)).isoformat(timespec="seconds"),
            global_multiplier=1.0,
            symbol_multipliers={},
            blocked_symbols=[],
            summary="Default permissive posture (no agent run).",
            reasoning="No Claude run performed; using defaults.",
            model=model,
        )


def load_risk_config(data_dir: Path) -> RiskConfig | None:
    """Read the current risk config from disk. Returns None if missing or expired."""
    path = data_dir / RISK_CONFIG_FILENAME
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        log.exception("Failed to parse risk_config.json")
        return None

    expires_raw = raw.get("expires_at")
    if expires_raw:
        try:
            expires = datetime.fromisoformat(expires_raw)
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > expires:
                log.info("risk_config expired at %s -- treating as absent", expires_raw)
                return None
        except Exception:
            log.warning("Could not parse risk_config expires_at=%r", expires_raw)

    return RiskConfig(
        generated_at=raw.get("generated_at", ""),
        expires_at=raw.get("expires_at", ""),
        global_multiplier=float(raw.get("global_multiplier", 1.0)),
        symbol_multipliers={k: float(v) for k, v in raw.get("symbol_multipliers", {}).items()},
        blocked_symbols=list(raw.get("blocked_symbols", [])),
        summary=raw.get("summary", ""),
        reasoning=raw.get("reasoning", ""),
        model=raw.get("model", "unknown"),
        tool_calls_used=int(raw.get("tool_calls_used", 0)),
        token_usage=dict(raw.get("token_usage", {})),
    )


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(v)))


class _ToolRegistry:
    """Read-only tool handlers backed by the existing ForexTrader data directory.

    Each tool returns a small JSON-serializable dict. When a data source is
    missing we return {"error": "..."} rather than raising -- the agent is
    allowed to see that a tool came back empty and adjust.
    """

    def __init__(
        self,
        data_dir: Path,
        symbols: list[str],
        calendar: Any | None = None,
        sentiment: Any | None = None,
        risk_guard: Any | None = None,
    ) -> None:
        self._data_dir = data_dir
        self._symbols = symbols
        self._calendar = calendar
        self._sentiment = sentiment
        self._risk_guard = risk_guard

    def dispatch(self, name: str, args: dict[str, Any]) -> Any:
        handler = {
            "get_open_positions": self._get_open_positions,
            "get_strategy_performance": self._get_strategy_performance,
            "get_market_sentiment": self._get_market_sentiment,
            "get_daily_risk_status": self._get_daily_risk_status,
            "get_upcoming_events": self._get_upcoming_events,
            "get_recent_decisions": self._get_recent_decisions,
        }.get(name)
        if handler is None:
            return {"error": f"unknown tool {name}"}
        try:
            return handler(args)
        except Exception as exc:
            log.exception("Tool %s failed", name)
            return {"error": f"{type(exc).__name__}: {exc}"}

    def _load_json(self, filename: str) -> Any | None:
        path = self._data_dir / filename
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            log.warning("Failed to parse %s", filename, exc_info=True)
            return None

    def _get_open_positions(self, _: dict[str, Any]) -> dict[str, Any]:
        raw = self._load_json("open_positions.json")
        if raw is None:
            return {"positions": [], "note": "open_positions.json not found"}
        positions = []
        for p in raw if isinstance(raw, list) else []:
            positions.append({
                "symbol": p.get("symbol"),
                "side": p.get("side"),
                "pnl_pips": round(float(p.get("pnl_pips", 0.0)), 1),
                "age_hours": p.get("age_hours"),
                "strategy": p.get("strategy"),
                "volume": p.get("volume"),
            })
        return {"positions": positions, "count": len(positions)}

    def _get_strategy_performance(self, _: dict[str, Any]) -> dict[str, Any]:
        raw = self._load_json("bootstrap_pf.json")
        if raw is None:
            return {"performance": [], "note": "bootstrap_pf.json not found -- run bootstrap_pf.py"}
        items = raw.get("results") if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            return {"performance": [], "note": "unexpected bootstrap_pf.json shape"}

        def _pick(r: dict, *keys, default=0.0):
            for k in keys:
                if k in r and r[k] is not None:
                    return r[k]
            return default

        out = []
        for r in items:
            pf = float(_pick(r, "pf_point", "pf", "profit_factor", default=0))
            floor = float(_pick(r, "p5", "pf_floor_p5", "floor", default=0))
            out.append({
                "strategy": r.get("strategy"),
                "symbol": r.get("symbol"),
                "timeframe": r.get("timeframe"),
                "oos_period": r.get("oos_period"),
                "trades": _pick(r, "n", "trades", default=0),
                "profit_factor": round(pf, 2),
                "pf_floor_p5": round(floor, 2),
                "pf_median_p50": round(float(_pick(r, "p50", default=0)), 2),
                "pct_below_1": round(float(_pick(r, "pct_below_1", default=0)), 1),
                "win_rate_pct": round(float(_pick(r, "win_rate", "wr", default=0)), 1),
                "total_pnl_pips": _pick(r, "total_pnl_pips", default=None),
            })
        return {"performance": out, "count": len(out)}

    def _get_market_sentiment(self, _: dict[str, Any]) -> dict[str, Any]:
        """Read cached analyst output. We consume, never re-analyze."""
        if self._sentiment is not None:
            try:
                state = self._sentiment.get_state()
                latest = getattr(self._sentiment, "latest_llm_analysis", None)
                biases = {}
                if latest is not None:
                    for sym, b in getattr(latest, "asset_biases", {}).items():
                        biases[sym] = {
                            "bias": getattr(b, "bias", "neutral"),
                            "confidence": getattr(b, "confidence", 0),
                            "reasoning": getattr(b, "reasoning", ""),
                        }
                return {
                    "source": "live_sentiment_engine",
                    "fear_greed_value": getattr(state, "fear_greed_value", None),
                    "fear_greed_label": getattr(state, "fear_greed_label", None),
                    "biases": biases,
                    "risk_events": list(getattr(latest, "risk_events", []) if latest else []),
                    "timestamp": getattr(latest, "timestamp", None) if latest else None,
                }
            except Exception:
                log.exception("Failed to read live sentiment")

        sentiment_snapshot = self._load_json("sentiment_snapshot.json")
        if sentiment_snapshot is not None:
            return {"source": "snapshot_file", **sentiment_snapshot}

        db_path = self._data_dir / "sentiment.db"
        if db_path.exists():
            try:
                with sqlite3.connect(db_path) as conn:
                    conn.row_factory = sqlite3.Row
                    cur = conn.cursor()
                    tables = [r[0] for r in cur.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()]
                    if "llm_analysis" in tables:
                        row = cur.execute(
                            "SELECT * FROM llm_analysis ORDER BY timestamp DESC LIMIT 1"
                        ).fetchone()
                        if row:
                            data = dict(row)
                            raw_json = data.get("raw_json") or data.get("json")
                            if raw_json:
                                parsed = json.loads(raw_json)
                                return {"source": "sentiment_db", "timestamp": data.get("timestamp"), **parsed}
                            return {"source": "sentiment_db", **data}
            except Exception:
                log.exception("Failed to query sentiment.db")

        return {"biases": {}, "note": "no sentiment data available"}

    def _get_daily_risk_status(self, _: dict[str, Any]) -> dict[str, Any]:
        if self._risk_guard is not None:
            try:
                return {"source": "live", **self._risk_guard.daily_stats}
            except Exception:
                log.exception("Failed to read risk_guard")

        decisions = self._load_json("decision_log.json") or []
        today = datetime.now(timezone.utc).date().isoformat()
        today_decisions = [d for d in decisions if str(d.get("ts", "")).startswith(today)]
        approved = sum(1 for d in today_decisions if d.get("action") == "go")
        skipped = sum(1 for d in today_decisions if d.get("action") == "skip")
        resized = sum(1 for d in today_decisions if d.get("action") == "resize")
        return {
            "source": "decision_log_fallback",
            "today": today,
            "total_decisions_today": len(today_decisions),
            "approved": approved,
            "skipped": skipped,
            "resized": resized,
            "note": "risk_guard not available; derived from decision_log.json",
        }

    def _get_upcoming_events(self, args: dict[str, Any]) -> dict[str, Any]:
        hours = float(args.get("hours_ahead", 12))
        if self._calendar is None:
            return {"events": [], "note": "calendar filter not wired -- provide CalendarFilter in agent construction"}
        events_by_symbol: dict[str, list[dict[str, Any]]] = {}
        for sym in self._symbols:
            try:
                blocked, reason = self._calendar.has_upcoming_event(sym, lookahead_hours=hours)
                if blocked or reason:
                    events_by_symbol.setdefault(sym, []).append({
                        "blocked_now": blocked,
                        "description": reason,
                    })
            except TypeError:
                try:
                    blocked, reason = self._calendar.has_upcoming_event(sym)
                    if blocked or reason:
                        events_by_symbol.setdefault(sym, []).append({
                            "blocked_now": blocked,
                            "description": reason,
                        })
                except Exception:
                    continue
            except Exception:
                continue
        return {"hours_ahead": hours, "events_by_symbol": events_by_symbol}

    def _get_recent_decisions(self, _: dict[str, Any]) -> dict[str, Any]:
        decisions = self._load_json("decision_log.json") or []
        trimmed = decisions[-50:]
        per_symbol: dict[str, dict[str, int]] = {}
        for d in trimmed:
            s = d.get("symbol", "?")
            act = d.get("action", "?")
            per_symbol.setdefault(s, {"go": 0, "skip": 0, "resize": 0}).setdefault(act, 0)
            per_symbol[s][act] = per_symbol[s].get(act, 0) + 1
        return {
            "count": len(trimmed),
            "per_symbol_summary": per_symbol,
            "recent": [
                {
                    "ts": d.get("ts"),
                    "symbol": d.get("symbol"),
                    "strategy": d.get("strategy"),
                    "side": d.get("side"),
                    "action": d.get("action"),
                    "reason": d.get("reason"),
                    "regime": d.get("regime"),
                    "llm_score": d.get("llm_score"),
                }
                for d in trimmed[-20:]
            ],
        }


class RiskAgent:
    """Claude-powered portfolio risk envelope agent."""

    def __init__(
        self,
        api_key: str,
        data_dir: Path,
        symbols: list[str],
        model: str = "claude-opus-4-6",
        max_tokens: int = 4096,
        max_turns: int = MAX_TOOL_TURNS,
        calendar: Any | None = None,
        sentiment: Any | None = None,
        risk_guard: Any | None = None,
    ) -> None:
        if not _ANTHROPIC_AVAILABLE:
            raise RuntimeError(
                "anthropic package not installed. Add 'anthropic>=0.40' and reinstall."
            )
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is empty -- cannot run risk agent.")

        self._client = Anthropic(api_key=api_key)
        self._data_dir = data_dir
        self._model = model
        self._max_tokens = max_tokens
        self._max_turns = max_turns
        self._registry = _ToolRegistry(
            data_dir=data_dir,
            symbols=symbols,
            calendar=calendar,
            sentiment=sentiment,
            risk_guard=risk_guard,
        )

    def run(self, extra_context: str = "") -> RiskConfig:
        """Run one agent session. Writes risk_config.json and returns it."""
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        user_prompt = (
            f"Current time: {now}\n\n"
            "Gather the information you need and then call write_risk_config ONCE "
            "with your decided envelope. Keep tool use to 2-5 calls.\n"
        )
        if extra_context.strip():
            user_prompt += f"\nOperator note: {extra_context.strip()}\n"

        messages: list[dict[str, Any]] = [
            {"role": "user", "content": user_prompt},
        ]

        committed: dict[str, Any] | None = None
        tool_calls_used = 0
        input_tokens = 0
        output_tokens = 0

        for turn in range(self._max_turns):
            resp: Message = self._client.messages.create(
                model=self._model,
                max_tokens=self._max_tokens,
                system=SYSTEM_PROMPT,
                tools=TOOLS,
                messages=messages,
            )
            input_tokens += resp.usage.input_tokens if resp.usage else 0
            output_tokens += resp.usage.output_tokens if resp.usage else 0

            assistant_blocks = resp.content
            messages.append({"role": "assistant", "content": assistant_blocks})

            tool_uses = [b for b in assistant_blocks if isinstance(b, ToolUseBlock)]

            if not tool_uses:
                log.info(
                    "Agent returned text without tool call on turn %d; ending loop",
                    turn,
                )
                break

            tool_results = []
            terminated = False
            for tu in tool_uses:
                tool_calls_used += 1
                if tu.name == "write_risk_config":
                    committed = dict(tu.input) if isinstance(tu.input, dict) else {}
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": tu.id,
                        "content": "risk_config committed; session ending.",
                    })
                    terminated = True
                    continue

                result = self._registry.dispatch(tu.name, tu.input if isinstance(tu.input, dict) else {})
                try:
                    content_str = json.dumps(result, default=str)
                except Exception:
                    content_str = str(result)
                if len(content_str) > 12000:
                    content_str = content_str[:12000] + "... [truncated]"
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": tu.id,
                    "content": content_str,
                })

            messages.append({"role": "user", "content": tool_results})

            if terminated:
                break

        if committed is None:
            log.warning("Agent finished without calling write_risk_config; using defaults")
            cfg = RiskConfig.default(model=self._model)
            cfg.tool_calls_used = tool_calls_used
            cfg.token_usage = {"input": input_tokens, "output": output_tokens}
            cfg.reasoning = "Agent did not commit a config; fell back to defaults."
            self._write(cfg)
            return cfg

        cfg = self._build_config(committed, tool_calls_used, input_tokens, output_tokens)
        self._write(cfg)
        return cfg

    def _build_config(
        self,
        committed: dict[str, Any],
        tool_calls_used: int,
        input_tokens: int,
        output_tokens: int,
    ) -> RiskConfig:
        now = datetime.now(timezone.utc)
        expires_hours = float(committed.get("expires_hours", DEFAULT_EXPIRY_HOURS))
        expires_hours = _clamp(expires_hours, 0.25, 24.0)

        raw_symbol_mult = committed.get("symbol_multipliers") or {}
        symbol_multipliers = {
            str(k): _clamp(v, 0.0, 1.5) for k, v in raw_symbol_mult.items()
            if isinstance(v, (int, float))
        }
        blocked = [str(s) for s in (committed.get("blocked_symbols") or [])]
        global_mult = _clamp(committed.get("global_multiplier", 1.0), 0.3, 1.0)

        return RiskConfig(
            generated_at=now.isoformat(timespec="seconds"),
            expires_at=(now + timedelta(hours=expires_hours)).isoformat(timespec="seconds"),
            global_multiplier=global_mult,
            symbol_multipliers=symbol_multipliers,
            blocked_symbols=blocked,
            summary=str(committed.get("summary", ""))[:500],
            reasoning=str(committed.get("reasoning", ""))[:2000],
            model=self._model,
            tool_calls_used=tool_calls_used,
            token_usage={"input": input_tokens, "output": output_tokens},
        )

    def _write(self, cfg: RiskConfig) -> None:
        path = self._data_dir / RISK_CONFIG_FILENAME
        self._data_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cfg.to_dict(), indent=2), encoding="utf-8")
        log.info(
            "risk_agent wrote %s | global=%.2f | blocked=%s | tokens=in:%d/out:%d",
            path.name,
            cfg.global_multiplier,
            cfg.blocked_symbols,
            cfg.token_usage.get("input", 0),
            cfg.token_usage.get("output", 0),
        )
