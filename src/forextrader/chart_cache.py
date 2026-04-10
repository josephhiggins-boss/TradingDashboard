"""Write MT5 OHLC to JSON for the Trading Dashboard (broker-accurate candles)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from forextrader import mt5_bridge

log = logging.getLogger(__name__)


def symbols_for_chart_cache(cfg_symbols: list[str], paper: Any = None) -> list[str]:
    """
    Symbols that need OHLC on disk: config list plus any open MT5 / demo position.

    Open trades must be included even if a pair was removed from ``cfg.symbols``,
    and we use the broker's exact symbol string (e.g. ``USDJPY.r``) so MT5 rates resolve.
    """
    seen: set[str] = set()
    out: list[str] = []

    def add(raw: str | None) -> None:
        s = (raw or "").strip()
        if not s or s in seen:
            return
        seen.add(s)
        out.append(s)

    for s in cfg_symbols:
        add(s)

    try:
        for pos in mt5_bridge.positions_get():
            sym = pos.get("symbol")
            if sym:
                add(str(sym))
    except Exception:
        log.debug("chart_cache: positions_get failed", exc_info=True)

    if paper is not None:
        try:
            for p in paper.open_positions:
                sym = getattr(p, "symbol", None)
                if sym:
                    add(str(sym))
        except Exception:
            log.debug("chart_cache: paper positions failed", exc_info=True)

    return out


def write_m15_chart_cache(data_dir: Path, symbols: list[str], count: int = 2000) -> None:
    """
    Export M15 candles from MT5 to ``data/chart_cache/{SYMBOL}_M15.json``.

    The dashboard reads these files (same ``DASHBOARD_FOREX_DATA`` path) so the
    Entry/SL/TP chart uses broker prices, not Yahoo/TV indicative data.
    """
    cache_dir = data_dir / "chart_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    for symbol in symbols:
        try:
            df = mt5_bridge.get_rates(symbol, timeframe="M15", count=count)
        except Exception:  # noqa: BLE001
            log.debug("chart_cache: get_rates failed for %s", symbol, exc_info=True)
            continue
        if df is None or df.empty:
            log.debug("chart_cache: no M15 bars for %s", symbol)
            continue

        bars: list[dict[str, Any]] = []
        for idx, row in df.iterrows():
            try:
                o = float(row["open"])
                h = float(row["high"])
                low = float(row["low"])
                c = float(row["close"])
            except (TypeError, ValueError, KeyError):
                continue
            if pd.isna(o) or pd.isna(h) or pd.isna(low) or pd.isna(c):
                continue
            ts = int(pd.Timestamp(idx).timestamp())
            bars.append({"time": ts, "open": o, "high": h, "low": low, "close": c})

        if not bars:
            continue

        payload = {
            "source": "mt5",
            "symbol": symbol,
            "timeframe": "M15",
            "updated_utc": datetime.now(timezone.utc).isoformat(),
            "bars": bars,
        }
        path = cache_dir / f"{symbol}_M15.json"
        raw = json.dumps(payload, separators=(",", ":"))
        path.write_text(raw, encoding="utf-8")
        # Duplicate under base name (ledger / UI use EURUSD, USDJPY; MT5 may report USDJPY.r, EURUSD.a).
        if "." in symbol:
            base = symbol.split(".", 1)[0]
            if base and base != symbol:
                try:
                    (cache_dir / f"{base}_M15.json").write_text(raw, encoding="utf-8")
                except OSError:
                    log.debug("chart_cache: could not write alias for %s", base, exc_info=True)
