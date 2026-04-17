"""Fetch Dukascopy bars for FX strategies and cache as parquet.

Dukascopy provides ~23 years of free FX/metals data. We use the BID series
(matches MT5 broker-feed convention closely enough for backtest use; spreads
are deducted separately via get_total_cost_pips).

Output: data/dukascopy/{SYMBOL}_{TF}.parquet -- pandas DataFrame with
[open, high, low, close, volume] indexed by tz-naive UTC timestamps.

Matrix is driven by TARGETS below. The research shortlist (2026-04-15) needs:
  - London breakout (#1):        EURUSD, GBPUSD, EURGBP @ H1
  - Carry + trend (#2):          AUDJPY, NZDJPY        @ D1
  - Regime-conditional MR (#3):  EURGBP, AUDNZD, USDCHF @ H1
  - Post-FOMC MR (#4):           USDJPY, EURUSD, XAUUSD @ H1
  - DXY-filtered EURUSD (#5):    EURUSD                 @ H4
                                 DXY                    @ H4

Existing Phase 3 parquets (AUDUSD/NZDUSD/USDJPY/XAUUSD @ H4) are preserved
because we skip any output file that already exists.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.chdir(str(ROOT))

import dukascopy_python
from dukascopy_python.instruments import (
    INSTRUMENT_CMD_ENERGY_E_LIGHT,
    INSTRUMENT_CMD_METALS_COPPER_CMD_USD,
    INSTRUMENT_CMD_METALS_XPT_CMD_USD,
    INSTRUMENT_FX_CROSSES_AUD_JPY,
    INSTRUMENT_FX_CROSSES_AUD_NZD,
    INSTRUMENT_FX_CROSSES_EUR_GBP,
    INSTRUMENT_FX_CROSSES_NZD_JPY,
    INSTRUMENT_FX_MAJORS_AUD_USD,
    INSTRUMENT_FX_MAJORS_EUR_USD,
    INSTRUMENT_FX_MAJORS_GBP_USD,
    INSTRUMENT_FX_MAJORS_NZD_USD,
    INSTRUMENT_FX_MAJORS_USD_CHF,
    INSTRUMENT_FX_MAJORS_USD_JPY,
    INSTRUMENT_FX_METALS_XAG_USD,
    INSTRUMENT_FX_METALS_XAU_USD,
    INSTRUMENT_IDX_AMERICA_DOLLAR_IDX_USD,
)

SYMBOL_MAP = {
    "USDJPY": INSTRUMENT_FX_MAJORS_USD_JPY,
    "AUDUSD": INSTRUMENT_FX_MAJORS_AUD_USD,
    "NZDUSD": INSTRUMENT_FX_MAJORS_NZD_USD,
    "XAUUSD": INSTRUMENT_FX_METALS_XAU_USD,
    "EURUSD": INSTRUMENT_FX_MAJORS_EUR_USD,
    "GBPUSD": INSTRUMENT_FX_MAJORS_GBP_USD,
    "USDCHF": INSTRUMENT_FX_MAJORS_USD_CHF,
    "EURGBP": INSTRUMENT_FX_CROSSES_EUR_GBP,
    "AUDJPY": INSTRUMENT_FX_CROSSES_AUD_JPY,
    "NZDJPY": INSTRUMENT_FX_CROSSES_NZD_JPY,
    "AUDNZD": INSTRUMENT_FX_CROSSES_AUD_NZD,
    "DXY":    INSTRUMENT_IDX_AMERICA_DOLLAR_IDX_USD,
    # Commodity transfer (2026-04-16)
    "XAGUSD": INSTRUMENT_FX_METALS_XAG_USD,
    "XPTUSD": INSTRUMENT_CMD_METALS_XPT_CMD_USD,
    "WTIUSD": INSTRUMENT_CMD_ENERGY_E_LIGHT,
    "CUUSD":  INSTRUMENT_CMD_METALS_COPPER_CMD_USD,
}

INTERVAL_MAP = {
    "H1": dukascopy_python.INTERVAL_HOUR_1,
    "H4": dukascopy_python.INTERVAL_HOUR_4,
    "D1": dukascopy_python.INTERVAL_DAY_1,
}

# (symbol, timeframe) combinations required by the 2026-04-15 shortlist.
# Phase-3 H4 set is kept here so a fresh checkout can rebuild the full cache;
# the main() loop skips any parquet that already exists.
TARGETS: list[tuple[str, str]] = [
    # Phase 3 (existing)
    ("USDJPY", "H4"),
    ("AUDUSD", "H4"),
    ("NZDUSD", "H4"),
    ("XAUUSD", "H4"),
    # Shortlist additions
    ("EURUSD", "H1"),
    ("EURUSD", "H4"),
    ("GBPUSD", "H1"),
    ("GBPUSD", "H4"),
    ("EURGBP", "H1"),
    ("AUDJPY", "H4"),
    ("AUDJPY", "D1"),
    ("NZDJPY", "H4"),
    ("NZDJPY", "D1"),
    ("AUDNZD", "H1"),
    ("USDCHF", "H1"),
    ("USDJPY", "H1"),
    ("XAUUSD", "H1"),
    ("DXY",    "H4"),
    # Commodity transfer (2026-04-16) — need H1 for DELTA20_ER, H1+H4 for MTFPullback
    ("XAGUSD", "H1"),
    ("XAGUSD", "H4"),
    ("XPTUSD", "H1"),
    ("XPTUSD", "H4"),
    ("WTIUSD", "H1"),
    ("WTIUSD", "H4"),
    ("CUUSD",  "H1"),
    ("CUUSD",  "H4"),
]

# Pairs where we prefer to resample H4 -> D1 if a native D1 fetch fails/empty.
D1_FROM_H4_FALLBACK = {"AUDJPY", "NZDJPY"}


def resample_h4_to_d1(df_h4: pd.DataFrame) -> pd.DataFrame:
    """Resample H4 OHLCV bars to D1 (UTC day boundaries)."""
    agg = {"open": "first", "high": "max", "low": "min", "close": "last"}
    if "volume" in df_h4.columns:
        agg["volume"] = "sum"
    out = df_h4.resample("1D").agg(agg).dropna(subset=["open", "high", "low", "close"])
    return out

START = datetime(2003, 5, 1)
END = datetime(2026, 4, 14)

OUT_DIR = Path("data/dukascopy")


def fetch_one(symbol: str, tf: str) -> pd.DataFrame:
    """Fetch bars for a (symbol, timeframe) from Dukascopy, return tidy DataFrame."""
    print(f"  fetching {symbol} {tf} from {START.date()} to {END.date()}...", flush=True)
    df = dukascopy_python.fetch(
        instrument=SYMBOL_MAP[symbol],
        interval=INTERVAL_MAP[tf],
        offer_side=dukascopy_python.OFFER_SIDE_BID,
        start=START,
        end=END,
        max_retries=3,
    )
    if df is None or df.empty:
        print(f"  WARN: empty result for {symbol} {tf}", flush=True)
        return pd.DataFrame()

    df = df.rename(columns={"openBid": "open", "highBid": "high", "lowBid": "low",
                            "closeBid": "close", "volumeBid": "volume"})
    if "open" not in df.columns:
        df.columns = [c.lower() for c in df.columns]
    keep = [c for c in ["open", "high", "low", "close", "volume"] if c in df.columns]
    df = df[keep].copy()
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    df = df.sort_index()
    df = df[~df.index.duplicated(keep="first")]
    return df


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    results: list[tuple[str, str, str, str, int, str]] = []
    for symbol, tf in TARGETS:
        out = OUT_DIR / f"{symbol}_{tf}.parquet"
        if out.exists():
            df = pd.read_parquet(out)
            print(f"  {symbol} {tf} already cached: {len(df)} bars "
                  f"({df.index[0]} -> {df.index[-1]})", flush=True)
            results.append((symbol, tf, str(df.index[0]), str(df.index[-1]), len(df), "cached"))
            continue
        try:
            df = fetch_one(symbol, tf)
        except Exception as e:  # noqa: BLE001
            print(f"  ERROR fetching {symbol} {tf}: {e!r}", flush=True)
            df = pd.DataFrame()
            if not (tf == "D1" and symbol in D1_FROM_H4_FALLBACK):
                results.append((symbol, tf, "-", "-", 0, f"error:{type(e).__name__}"))
                continue
        if df.empty and tf == "D1" and symbol in D1_FROM_H4_FALLBACK:
            h4_path = OUT_DIR / f"{symbol}_H4.parquet"
            if h4_path.exists():
                print(f"  resampling {symbol} H4 -> D1 (native D1 empty)", flush=True)
                df_h4 = pd.read_parquet(h4_path)
                df = resample_h4_to_d1(df_h4)
            else:
                print(f"  cannot resample {symbol} D1: {h4_path} missing", flush=True)
        if df.empty:
            print(f"  SKIP write for {symbol} {tf} (empty)", flush=True)
            results.append((symbol, tf, "-", "-", 0, "empty"))
            continue
        df.to_parquet(out)
        print(f"  saved {symbol} {tf}: {len(df)} bars "
              f"({df.index[0]} -> {df.index[-1]}) -> {out}", flush=True)
        results.append((symbol, tf, str(df.index[0]), str(df.index[-1]), len(df), "fetched"))

    # Summary table
    print("\n=== SUMMARY ===", flush=True)
    print(f"{'symbol':<8} {'tf':<4} {'first':<22} {'last':<22} {'rows':>8}  status", flush=True)
    for sym, tf, first, last, n, status in results:
        print(f"{sym:<8} {tf:<4} {first:<22} {last:<22} {n:>8}  {status}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
