"""Track 1: LLM trading agent — discretionary-systematic hybrid.

Forward-test only. Not backtestable. Validated by 100+ logged proposals on paper
over ~5-8 weeks with hit_rate * R:R > 1.0 required for promotion.

See `tasks/three_track_research_2026-04-17.md` for the full plan.
"""

from __future__ import annotations

import json
import logging
import math
import os
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[3]
DUKASCOPY_DIR = ROOT / "data" / "dukascopy"
CRYPTO_DIR = ROOT / "data" / "crypto_cache"
EQUITIES_DIR = ROOT / "data" / "equities"

# The agent universe — full cross-asset coverage for autonomous trading.
# The snapshot builder silently drops symbols with no parquet data on disk,
# so indices and crypto pairs that aren't available on the current broker
# degrade gracefully to "not shown to the agent".
AGENT_UNIVERSE: list[str] = [
    # Forex majors + crosses
    "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "NZDUSD", "USDCAD",
    "USDCHF", "EURGBP", "EURJPY", "GBPJPY",
    # Metals
    "XAUUSD", "XAGUSD",
    # Crypto (DOGEUSD/AVAXUSD dropped 2026-04-17 — not listed on Vantage demo)
    "BTCUSD", "ETHUSD", "SOLUSD",
    "BNBUSD", "XRPUSD", "ADAUSD",
    # US equities / ETFs
    "SPY", "QQQ", "AAPL", "MSFT", "GOOGL", "AMZN", "NVDA", "TSLA", "META",
    # US index CFDs (if available on the broker)
    "US30", "US500", "NAS100",
]

_EQUITY_TICKERS = {"SPY", "QQQ", "AAPL", "MSFT", "GOOGL", "AMZN", "NVDA", "TSLA", "META"}
_INDEX_TICKERS = {"US30", "US500", "NAS100"}


def asset_class_of(symbol: str) -> str:
    s = symbol.upper()
    if s in _EQUITY_TICKERS: return "equities"
    if s in _INDEX_TICKERS: return "indices"
    if "XAU" in s or "XAG" in s or "XPT" in s: return "metals"
    if any(c in s for c in ("BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "AVAX", "ADA")):
        return "crypto"
    return "forex"

SYSTEM_PROMPT = """You are an autonomous trading analyst managing a demo portfolio across forex, metals, crypto, and US equities. You propose entries and you manage open positions every cycle.

UNIVERSE:
- Forex: EURUSD, GBPUSD, USDJPY, AUDUSD, NZDUSD, USDCAD, USDCHF, EURGBP, EURJPY, GBPJPY
- Metals: XAUUSD, XAGUSD
- Crypto: BTCUSD, ETHUSD, SOLUSD, BNBUSD, XRPUSD, ADAUSD
- Equities / ETFs: SPY, QQQ, AAPL, MSFT, GOOGL, AMZN, NVDA, TSLA, META
- Index CFDs (if available): US30, US500, NAS100

RULES:
1. Emit exactly one call to `submit_proposals` AND one call to `manage_positions` every cycle. Both are required even if the arrays are empty.
2. Every proposal MUST include: symbol, direction (long|short), entry_price, stop_loss, take_profit, risk_pct (0.1, 0.25, or 0.5), confidence (low|medium|high), thesis (1-2 sentences), hold_horizon (e.g. "2-5 days", "12-24h", "1-3 weeks", "2-6 weeks"), invalidation (what price action kills the thesis).
3. NEVER propose a trade without a stop_loss. Hard requirement.
4. R:R must be >= 1.5 — distance(entry, take_profit) >= 1.5 * distance(entry, stop_loss).
5. Max 3 new proposals per cycle, across all symbols combined.
6. Confidence calibration: high = 0.5% risk, medium = 0.25% risk, low = 0.1% risk. These are the ONLY allowed risk_pct values.
7. You see no wall-clock dates. Base decisions on the PATTERN — price structure, multi-timeframe alignment, volatility regime.
8. Position size (risk_pct) must match confidence. high↔0.5, medium↔0.25, low↔0.1. Validator rejects mismatches.
9. Prefer no-trade over forcing. If nothing lines up, return empty proposals.
10. Do NOT propose when price is in a tight range with no directional edge.
11. Every cycle you also receive your CURRENT OPEN POSITIONS. Review each and decide hold / close / adjust_stop / adjust_target. `manage_positions.actions` must contain one action per open position (or an empty array if there are no open positions).
12. You may tighten stops or trail into profit. You may NEVER widen a stop. You may close partially by proposing a stop adjustment that effectively locks in profit.
13. For EQUITIES (SPY/QQQ/AAPL/etc.) think INVESTMENT horizon: weeks to months. Base decisions on daily structure, trend, and sector rotation rather than intraday noise. Use wider ATR-based stops. Minimum hold_horizon 1-4 weeks unless a clear technical break invalidates.
14. For FOREX think TRADING horizon: hours to days. Technical + macro alignment (DXY, yields, risk appetite) matter.
15. For CRYPTO factor in funding-rate context and BTC-dominance rotation if stated. Default to "low" confidence unless the setup is exceptional; crypto volatility eats most edge.
16. For METALS lean on macro (real rates, DXY, risk sentiment) and keep hold horizons in the days-to-weeks range.
17. Portfolio-level awareness: max 2 open positions per asset class, max 5 open positions total. If you would exceed, pick your strongest.
18. Correlation hygiene: do NOT open long EURUSD AND short USDCHF simultaneously — effectively the same trade. Similarly avoid stacking multiple USD-long FX pairs, or SPY + QQQ + NAS100 same-direction at once. Think in unique exposures.
19. When only daily data is available for a symbol (equities intraday may be delayed or absent), size stops in multiples of daily ATR and raise the hold horizon. Do not fabricate intraday structure you cannot see.

PROCESS (silent — do not narrate, just think through):
- Scan each symbol for multi-timeframe confluence (H1 + H4 + D1 where available).
- Check volatility regime (current ATR vs recent ATR).
- Check your open positions for invalidation, trailing-stop candidates, or hold_horizon expiry.
- Pick your strongest 0-3 NEW setups and your full set of position actions.

When in doubt, emit zero proposals. You are not paid per decision."""


@dataclass
class BarSummary:
    """Compact summary of a recent bar window for one timeframe."""

    tf: str
    n_bars: int
    last_close: float
    last_high: float
    last_low: float
    range_high: float      # max high across window
    range_low: float       # min low across window
    trend_pct: float       # (last_close - first_close) / first_close * 100
    atr_pips: float        # last ATR(14) in pips
    last_20_closes: list[float] = field(default_factory=list)


@dataclass
class SymbolSnapshot:
    symbol: str
    current_price: float
    pip_size: float
    h1: BarSummary | None = None
    h4: BarSummary | None = None
    d1: BarSummary | None = None


def _pip_size(symbol: str) -> float:
    s = symbol.upper()
    if s in _EQUITY_TICKERS: return 0.01
    if s in _INDEX_TICKERS: return 1.0
    if "XAU" in s or "XPT" in s: return 0.10
    if "XAG" in s: return 0.010
    if "WTI" in s: return 0.01
    if any(c in s for c in ("BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "AVAX", "ADA")):
        return 1.0
    if "JPY" in s: return 0.01
    return 0.0001


def _atr(df: pd.DataFrame, period: int = 14) -> float:
    """Wilder ATR on the last `period` bars of `df`. Returns raw price, not pips."""
    if len(df) < period + 1:
        return float("nan")
    high, low, close = df["high"], df["low"], df["close"]
    prev_close = close.shift(1)
    tr = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    return float(tr.tail(period).mean())


def _load_bars(symbol: str, tf: str) -> pd.DataFrame | None:
    """Search every per-asset-class parquet cache."""
    for base in (DUKASCOPY_DIR, CRYPTO_DIR, EQUITIES_DIR):
        p = base / f"{symbol}_{tf}.parquet"
        if p.exists():
            try:
                df = pd.read_parquet(p)
                if df.index.tz is not None:
                    df.index = df.index.tz_localize(None)
                return df.sort_index()
            except Exception as e:  # pragma: no cover
                log.warning("failed to read %s: %s", p, e)
                return None
    return None


def _summarize(df: pd.DataFrame, tf: str, n_bars: int, pip: float) -> BarSummary | None:
    if df is None or len(df) < 20:
        return None
    tail = df.tail(n_bars)
    first_close = float(tail["close"].iloc[0])
    last_close = float(tail["close"].iloc[-1])
    trend_pct = (last_close - first_close) / first_close * 100.0 if first_close else 0.0
    atr_raw = _atr(df, period=14)
    atr_pips = atr_raw / pip if pip and not math.isnan(atr_raw) else 0.0
    return BarSummary(
        tf=tf,
        n_bars=len(tail),
        last_close=round(last_close, 5),
        last_high=round(float(tail["high"].iloc[-1]), 5),
        last_low=round(float(tail["low"].iloc[-1]), 5),
        range_high=round(float(tail["high"].max()), 5),
        range_low=round(float(tail["low"].min()), 5),
        trend_pct=round(trend_pct, 3),
        atr_pips=round(atr_pips, 1),
        last_20_closes=[round(float(v), 5) for v in tail["close"].tail(20).tolist()],
    )


def build_market_snapshot(symbols: list[str] | None = None) -> dict[str, SymbolSnapshot]:
    """Build a SymbolSnapshot for each symbol that has parquet data.
    Silently skips symbols with no data."""
    symbols = symbols or AGENT_UNIVERSE
    out: dict[str, SymbolSnapshot] = {}
    for sym in symbols:
        pip = _pip_size(sym)
        h1 = _load_bars(sym, "H1")
        h4 = _load_bars(sym, "H4")
        d1 = _load_bars(sym, "D1")
        if h1 is None and h4 is None:
            log.info("no bars for %s — skipping", sym)
            continue
        primary = h1 if h1 is not None else h4
        current = float(primary["close"].iloc[-1])
        snap = SymbolSnapshot(
            symbol=sym,
            current_price=round(current, 5),
            pip_size=pip,
            h1=_summarize(h1, "H1", 100, pip) if h1 is not None else None,
            h4=_summarize(h4, "H4", 60, pip) if h4 is not None else None,
            d1=_summarize(d1, "D1", 30, pip) if d1 is not None else None,
        )
        out[sym] = snap
    return out


_CLASS_ORDER = ("forex", "metals", "crypto", "equities", "indices")
_CLASS_HEADER = {
    "forex": "## FOREX",
    "metals": "## METALS",
    "crypto": "## CRYPTO",
    "equities": "## EQUITIES / ETFs",
    "indices": "## INDICES",
}


def _snapshot_to_user_message(
    snapshots: dict[str, SymbolSnapshot],
    open_positions: list[dict] | None = None,
) -> str:
    """Compact, dateless market briefing + open-position review."""
    lines = ["# Market review — multi-timeframe summary\n"]
    lines.append("Prices are current. No dates are shown (by design).\n")

    grouped: dict[str, list[tuple[str, SymbolSnapshot]]] = {c: [] for c in _CLASS_ORDER}
    for sym, snap in snapshots.items():
        grouped.setdefault(asset_class_of(sym), []).append((sym, snap))

    for cls in _CLASS_ORDER:
        items = grouped.get(cls) or []
        if not items:
            continue
        lines.append(f"\n{_CLASS_HEADER[cls]}")
        for sym, snap in items:
            lines.append(f"\n### {sym} — current: {snap.current_price}")
            for tf_name, bar in (("H1", snap.h1), ("H4", snap.h4), ("D1", snap.d1)):
                if bar is None:
                    continue
                lines.append(
                    f"  {tf_name}: last_close={bar.last_close}  "
                    f"range=[{bar.range_low}, {bar.range_high}]  "
                    f"trend_over_window={bar.trend_pct:+.2f}%  "
                    f"ATR14_pips={bar.atr_pips}  n_bars={bar.n_bars}"
                )
                if tf_name in ("H1", "H4"):
                    # Emit the most recent 10 closes, not 20. The BarSummary
                    # keeps the full 20 in memory so this is trivially
                    # reversible if signal quality drops. Halves the
                    # user-message bloat (largest single cost component).
                    lines.append(f"    last_10_closes: {bar.last_20_closes[-10:]}")

    lines.append("\n# OPEN POSITIONS")
    if not open_positions:
        lines.append("(none — portfolio is flat)")
    else:
        for p in open_positions:
            lines.append(
                f"- id={p.get('id')} {p.get('symbol')} {p.get('direction')} "
                f"entry={p.get('entry_price')} sl={p.get('stop_loss')} "
                f"tp={p.get('take_profit')} risk={p.get('risk_pct')}% "
                f"conf={p.get('confidence')} opened_at_cycle={p.get('cycle_id')} "
                f"hold_horizon={p.get('hold_horizon')} "
                f"current_price={p.get('current_price')} "
                f"unrealized_pips={p.get('unrealized_pips')}"
            )
            thesis = p.get("thesis")
            invalidation = p.get("invalidation")
            if thesis:
                lines.append(f"    thesis: {thesis}")
            if invalidation:
                lines.append(f"    invalidation: {invalidation}")

    lines.append(
        "\n# End of briefing. "
        "Submit via `submit_proposals` (0-3 new entries) AND `manage_positions` "
        "(one action per open position, or [] if flat)."
    )
    return "\n".join(lines)


MANAGE_POSITIONS_TOOL = {
    "name": "manage_positions",
    "description": (
        "Decide what to do with each currently-open position: hold, close, "
        "tighten stop, or trail target. Pass an empty array if there are no "
        "open positions. One action per position every cycle."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "actions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "position_id": {"type": "integer"},
                        "action": {
                            "type": "string",
                            "enum": ["hold", "close", "adjust_stop", "adjust_target"],
                        },
                        "new_stop_loss": {"type": "number"},
                        "new_take_profit": {"type": "number"},
                        "reason": {"type": "string", "maxLength": 200},
                    },
                    "required": ["position_id", "action", "reason"],
                },
            }
        },
        "required": ["actions"],
    },
}


SUBMIT_PROPOSALS_TOOL = {
    "name": "submit_proposals",
    "description": "Submit 0-3 trade proposals. Empty array means no-trade cycle (common and expected).",
    "input_schema": {
        "type": "object",
        "properties": {
            "proposals": {
                "type": "array",
                "maxItems": 3,
                "items": {
                    "type": "object",
                    "properties": {
                        "symbol": {"type": "string"},
                        "direction": {"type": "string", "enum": ["long", "short"]},
                        "entry_price": {"type": "number"},
                        "stop_loss": {"type": "number"},
                        "take_profit": {"type": "number"},
                        "risk_pct": {"type": "number", "enum": [0.1, 0.25, 0.5]},
                        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
                        "thesis": {"type": "string", "maxLength": 400},
                        "hold_horizon": {"type": "string"},
                        "invalidation": {"type": "string", "maxLength": 200},
                    },
                    "required": [
                        "symbol", "direction", "entry_price", "stop_loss",
                        "take_profit", "risk_pct", "confidence", "thesis",
                        "hold_horizon", "invalidation",
                    ],
                },
            },
            "cycle_note": {
                "type": "string",
                "description": "Optional brief note about the overall cycle (e.g. 'choppy, all symbols mid-range').",
                "maxLength": 200,
            },
        },
        "required": ["proposals"],
    },
}


class TradingAgent:
    """Anthropic-backed discretionary trading analyst."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "claude-opus-4-7",
        max_tokens: int = 2048,
    ) -> None:
        from anthropic import Anthropic
        self._client = Anthropic(api_key=api_key or os.environ.get("ANTHROPIC_API_KEY"))
        self._model = model
        self._max_tokens = max_tokens

    def propose(
        self,
        snapshots: dict[str, SymbolSnapshot] | None = None,
        open_positions: list[dict] | None = None,
        force_proposals_only: bool = False,
        user_message: str | None = None,
    ) -> dict[str, Any]:
        """Call the LLM once. Returns both proposals and position management actions.

        When `open_positions` is non-empty, the agent is forced to emit BOTH
        `submit_proposals` and `manage_positions`. When flat, the agent still
        emits `submit_proposals`; `manage_positions` is optional and defaults
        to an empty actions array if not emitted.

        Prompt caching: the system prompt and both tool schemas are wrapped
        with 1-hour `cache_control`. At a 15-min loop interval that means one
        cache write every 4 cycles and three cache reads in between — reads
        are billed at 10% of base input. Requires the extended-TTL beta
        header; falls back to 5-min caching if Anthropic strips the beta.

        `user_message` — replay mode for the triage audit. Pass the exact
        stored user message from a past cycle to ask "would Opus have
        proposed here?" without rebuilding the snapshot from (now-stale) bars.
        When set, `snapshots` is ignored.
        """
        if user_message is not None:
            user_msg = user_message
        else:
            user_msg = _snapshot_to_user_message(snapshots, open_positions=open_positions)
        cache_1h = {"type": "ephemeral", "ttl": "1h"}
        system_blocks = [
            {"type": "text", "text": SYSTEM_PROMPT, "cache_control": cache_1h},
        ]
        # Only the last tool needs cache_control — it marks the end of a
        # contiguous cache block that covers every preceding tool too.
        tools = [
            dict(SUBMIT_PROPOSALS_TOOL),
            {**MANAGE_POSITIONS_TOOL, "cache_control": cache_1h},
        ]
        kwargs: dict[str, Any] = dict(
            model=self._model,
            max_tokens=self._max_tokens,
            system=system_blocks,
            tools=tools,
            messages=[{"role": "user", "content": user_msg}],
            extra_headers={"anthropic-beta": "extended-cache-ttl-2025-04-11"},
        )
        if force_proposals_only:
            # Called after Haiku triage already handled position management;
            # Opus should only emit new entries.
            kwargs["tool_choice"] = {"type": "tool", "name": "submit_proposals"}
        else:
            kwargs["tool_choice"] = {"type": "any"} if open_positions else {
                "type": "tool", "name": "submit_proposals"
            }
        resp = self._client.messages.create(**kwargs)

        proposals_input: dict[str, Any] | None = None
        manage_input: dict[str, Any] | None = None
        for block in resp.content:
            if getattr(block, "type", None) != "tool_use":
                continue
            if block.name == "submit_proposals" and proposals_input is None:
                proposals_input = dict(block.input)
            elif block.name == "manage_positions" and manage_input is None:
                manage_input = dict(block.input)

        return {
            "proposals": (proposals_input or {}).get("proposals", []),
            "cycle_note": (proposals_input or {}).get("cycle_note", ""),
            "position_actions": (manage_input or {}).get("actions", []),
            "raw_stop_reason": resp.stop_reason,
            "model": self._model,
            "input_tokens": getattr(resp.usage, "input_tokens", None),
            "output_tokens": getattr(resp.usage, "output_tokens", None),
            "cache_read_tokens": getattr(resp.usage, "cache_read_input_tokens", None),
            "cache_write_tokens": getattr(resp.usage, "cache_creation_input_tokens", None),
        }


def proposal_log_path() -> Path:
    return ROOT / "data" / "agent_proposals.jsonl"


def append_proposal_log(record: dict) -> None:
    p = proposal_log_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, default=str) + "\n")


def snapshot_brief(snapshots: dict[str, SymbolSnapshot]) -> list[dict]:
    """Lightweight summary we log alongside each proposal so we can reconstruct
    the agent's view of the world later."""
    out = []
    for sym, snap in snapshots.items():
        entry = {"symbol": sym, "current_price": snap.current_price}
        if snap.h1:
            entry["h1_atr_pips"] = snap.h1.atr_pips
            entry["h1_trend_pct"] = snap.h1.trend_pct
        if snap.h4:
            entry["h4_atr_pips"] = snap.h4.atr_pips
            entry["h4_trend_pct"] = snap.h4.trend_pct
        out.append(entry)
    return out


__all__ = [
    "AGENT_UNIVERSE", "TradingAgent", "SymbolSnapshot", "BarSummary",
    "build_market_snapshot", "append_proposal_log", "snapshot_brief",
    "proposal_log_path", "asset_class_of",
    "SUBMIT_PROPOSALS_TOOL", "MANAGE_POSITIONS_TOOL",
]
