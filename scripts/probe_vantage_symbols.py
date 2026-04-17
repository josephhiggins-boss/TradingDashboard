"""Enumerate every symbol the Vantage MT5 demo offers and build an agent→broker map.

Run once at integration time; re-run whenever the agent universe changes or the
broker adds/removes instruments.

Output: data/vantage_symbol_map.json
    {
      "generated_utc": "...",
      "server": "VantageInternational-Demo",
      "login": 24856673,
      "total_broker_symbols": N,
      "map": {
        "EURUSD": "EURUSD",        # direct match
        "NAS100": "USTECm",        # best guess (there may be several candidates)
        "SPY":    null,            # broker doesn't list it
        ...
      },
      "candidates": {
        "NAS100": ["USTECm", "NAS100.r", ...],
        ...
      },
      "all_symbols": ["#AAPL", "AUDCADm", "BTCUSDm", "USTECm", ...]  # full broker catalog
    }

Hand-edit `map` afterwards if the auto-pick is wrong; `broker_symbols.py` will
consume this file directly.
"""
from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

# Ensure forextrader package is importable when running the script directly.
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from forextrader import mt5_bridge  # noqa: E402
from forextrader.config import load_config  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("probe_vantage")

# Agent universe — keep in sync with `_agent_asset_class` in the dashboard and
# whatever `trading_agent.py` actually quotes. Equity tickers are from the
# `instruments_equities.py` catalog.
AGENT_UNIVERSE: dict[str, list[str]] = {
    # FX majors / crosses
    "EURUSD":  ["EURUSD"],
    "GBPUSD":  ["GBPUSD"],
    "USDJPY":  ["USDJPY"],
    "USDCHF":  ["USDCHF"],
    "USDCAD":  ["USDCAD"],
    "AUDUSD":  ["AUDUSD"],
    "NZDUSD":  ["NZDUSD"],
    "EURGBP":  ["EURGBP"],
    "EURJPY":  ["EURJPY"],
    "GBPJPY":  ["GBPJPY"],
    # Metals
    "XAUUSD":  ["XAUUSD", "GOLD"],
    "XAGUSD":  ["XAGUSD", "SILVER"],
    # Indices (Vantage/MT5 brokers use different aliases)
    "US30":    ["US30", "DJ30", "WS30", "DOW", "USA30"],
    "US500":   ["US500", "SPX500", "SP500", "USA500"],
    "NAS100":  ["NAS100", "USTEC", "US100", "USATECH", "NQ100", "NDX", "USA100"],
    "UK100":   ["UK100", "FTSE100"],
    "GER40":   ["GER40", "DE40", "DAX", "GER30"],
    # Commodities (not all on Vantage demo)
    "USOIL":   ["USOIL", "WTI", "CL", "OIL"],
    "UKOIL":   ["UKOIL", "BRENT"],
    # Crypto (Vantage MT5 lists a subset)
    "BTCUSD":  ["BTCUSD"],
    "ETHUSD":  ["ETHUSD"],
    "SOLUSD":  ["SOLUSD"],
    "BNBUSD":  ["BNBUSD"],
    "XRPUSD":  ["XRPUSD"],
    "DOGEUSD": ["DOGEUSD", "DOGE"],
    "AVAXUSD": ["AVAXUSD", "AVAX"],
    "ADAUSD":  ["ADAUSD", "ADA"],
    # US equities — Vantage demo offers both the plain ticker (RTH) and a `.24H`
    # extended-hours stream with the full company name (e.g. `AMAZON.24H`,
    # `NVIDIA.24H`). We prefer the plain ticker; if it doesn't exist we fall
    # back to the 24h variant so the agent can still quote AMZN/NVDA.
    "SPY":     ["SPY"],
    "QQQ":     ["QQQ"],
    "AAPL":    ["AAPL", "AAPL.24H"],
    "MSFT":    ["MSFT", "MSFT.24H"],
    "GOOGL":   ["GOOGL", "GOOG", "GOOG.24H", "GOOGL.24H"],
    "AMZN":    ["AMZN", "AMAZON.24H"],
    "NVDA":    ["NVDA", "NVIDIA.24H"],
    "TSLA":    ["TSLA", "TSLA.24H"],
    "META":    ["META", "META.24H", "FB"],
    "NFLX":    ["NFLX", "NFLX.24H"],
    "COIN":    ["COIN", "COIN.24H"],
    "PLTR":    ["PLTR", "PLTR.24H"],
}

def _variants(sym: str) -> set[str]:
    """Canonical variants of a broker symbol: itself, lowercase-m-stripped, #-stripped.

    We consciously DO NOT uppercase-M-strip because real tickers end in `M`
    (IBM, JPM, GM, CRM). Lowercase `m` suffix IS the Vantage/retail-MT5
    micro convention.
    """
    s = sym.strip()
    out = {s.upper()}
    if s.endswith("m") and len(s) > 1:
        out.add(s[:-1].upper())
    if s.endswith("+") and len(s) > 1:
        out.add(s[:-1].upper())
    if s.startswith("#"):
        out.add(s[1:].upper())
    return out


def find_candidates(agent_sym: str, aliases: list[str],
                    broker_symbols: set[str]) -> list[str]:
    """Every broker symbol whose canonical variant matches any alias."""
    wanted = {a.upper() for a in aliases}
    hits = []
    for b in broker_symbols:
        if _variants(b) & wanted:
            hits.append(b)
    # Prefer exact match (no decorator) first, then shortest, then alphabetical.
    hits.sort(key=lambda x: (x.upper() not in wanted, len(x), x))
    return hits


def pick_best(candidates: list[str], aliases: list[str]) -> str | None:
    """Pick the best single candidate. Exact alias > first listed variant."""
    if not candidates:
        return None
    upper_aliases = {a.upper() for a in aliases}
    # Respect the order of aliases — first match in alias order wins.
    for alias in aliases:
        al_up = alias.upper()
        for c in candidates:
            if c.upper() == al_up:
                return c
    # Fallback: anything whose canonical variant matches.
    for c in candidates:
        if _variants(c) & upper_aliases:
            return c
    return candidates[0]


def main() -> int:
    cfg = load_config()
    ok = mt5_bridge.connect(
        login=int(cfg.mt5_login),
        password=cfg.mt5_password,
        server=cfg.mt5_server,
    )
    if not ok:
        log.error("MT5 connect failed — check .env credentials and terminal path.")
        return 1

    try:
        account = mt5_bridge.account_info()
        log.info("Logged in: server=%s login=%s balance=%.2f %s",
                 account.get("server"), account.get("login"),
                 account.get("balance"), account.get("currency"))

        raw = mt5_bridge.symbols_get()
        broker_symbols = sorted({s["name"] for s in raw if s.get("name")})
        log.info("Broker lists %d total symbols", len(broker_symbols))

        broker_set = set(broker_symbols)
        chosen: dict[str, str | None] = {}
        candidates: dict[str, list[str]] = {}
        for agent_sym, aliases in AGENT_UNIVERSE.items():
            cands = find_candidates(agent_sym, aliases, broker_set)
            candidates[agent_sym] = cands
            pick = pick_best(cands, aliases)
            chosen[agent_sym] = pick
            marker = "OK " if pick else "--- "
            log.info("%s %-8s -> %s   (candidates: %s)",
                     marker, agent_sym, pick or "NOT FOUND",
                     ", ".join(cands[:5]) if cands else "(none)")

        out = {
            "generated_utc": datetime.now(timezone.utc).isoformat(),
            "server": account.get("server"),
            "login": account.get("login"),
            "currency": account.get("currency"),
            "balance": account.get("balance"),
            "total_broker_symbols": len(broker_symbols),
            "map": chosen,
            "candidates": candidates,
            "all_symbols": broker_symbols,
        }
        out_path = REPO_ROOT / "data" / "vantage_symbol_map.json"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(out, indent=2), encoding="utf-8")
        log.info("Wrote %s (%d KB)", out_path, out_path.stat().st_size // 1024)

        mapped = sum(1 for v in chosen.values() if v)
        log.info("Mapped %d / %d agent symbols", mapped, len(chosen))
        return 0
    finally:
        mt5_bridge.disconnect()


if __name__ == "__main__":
    sys.exit(main())
