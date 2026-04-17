"""Fetch FRED series via direct CSV (no fredapi dependency).

URL format: https://fred.stlouisfed.org/graph/fredgraph.csv?id={SERIES_ID}

Target series (per autonomous_research_plan_2026-04-17.md §H2, §H3):
  GVZCLS        — CBOE Gold ETF Volatility Index (IV on GLD)
  VIXCLS        — CBOE Volatility Index (IV on S&P 500)
  OVXCLS        — CBOE Crude Oil Volatility Index (IV on USO)
  BAMLH0A0HYM2  — ICE BofA US High Yield Option-Adjusted Spread
  DGS10         — 10-Year Treasury Yield
  DGS2          — 2-Year Treasury Yield
  DEXUSEU       — USD/EUR spot (for cross-check, we use Dukascopy)
  T10Y2Y        — 10Y-2Y spread (derived, but FRED has it directly)

Output: data/fred/{SERIES}.parquet with columns [date, value].
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pandas as pd
import requests

OUT_DIR = Path("data/fred")
OUT_DIR.mkdir(parents=True, exist_ok=True)

SERIES = ["GVZCLS", "VIXCLS", "OVXCLS", "BAMLH0A0HYM2", "DGS10", "DGS2", "T10Y2Y"]


def fetch(series_id: str) -> pd.DataFrame | None:
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    try:
        r = requests.get(url, timeout=60)
        if r.status_code != 200:
            print(f"  {series_id}: HTTP {r.status_code}", flush=True)
            return None
        df = pd.read_csv(io.BytesIO(r.content))
        # FRED CSV format: DATE column + SERIES_ID column. Value "." = missing.
        date_col = df.columns[0]
        val_col = df.columns[1]
        df = df.rename(columns={date_col: "date", val_col: "value"})
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
        df["value"] = pd.to_numeric(df["value"].replace(".", None), errors="coerce")
        df = df.dropna(subset=["date"]).reset_index(drop=True)
        return df
    except Exception as e:
        print(f"  {series_id}: fetch failed {e}", flush=True)
        return None


def main() -> int:
    print("Fetching FRED series...", flush=True)
    for s in SERIES:
        df = fetch(s)
        if df is None:
            continue
        path = OUT_DIR / f"{s}.parquet"
        df.to_parquet(path, index=False)
        print(f"  {s}: {len(df)} rows, {df['date'].min().date()}..{df['date'].max().date()} -> {path}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
