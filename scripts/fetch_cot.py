"""Download CFTC Commitments of Traders historical data, parse, cache as parquet.

Sources: annual xls zips at https://www.cftc.gov/files/dea/history/dea_fut_xls_YYYY.zip
Each zip contains FUT86_YY.XLS with all contracts for that year.

Contract name → tradeable symbol map (commercial_net = commercial_long - commercial_short):
  EURO FX                      -> EURUSD
  BRITISH POUND                -> GBPUSD  (mapped to USD-terms: flip sign since GBP contract is GBP vs USD)
  JAPANESE YEN                 -> USDJPY  (JPY contract is JPY vs USD, USDJPY inverse so flip sign)
  AUSTRALIAN DOLLAR            -> AUDUSD
  NEW ZEALAND DOLLAR           -> NZDUSD
  CANADIAN DOLLAR              -> USDCAD  (flip)
  SWISS FRANC                  -> USDCHF  (flip)
  GOLD                         -> XAUUSD
  SILVER                       -> XAGUSD
  COPPER-GRADE #1              -> CUUSD
  PLATINUM                     -> XPTUSD
  WTI-PHYSICAL / CRUDE OIL LIGHT SWEET / CRUDE OIL, LIGHT SWEET-WTI-FINANCIAL
                               -> WTIUSD
  BITCOIN                      -> BTCUSD

Produces per-symbol parquet with columns: report_date, commercial_long,
commercial_short, commercial_net, noncommercial_long, noncommercial_short,
noncommercial_net, open_interest, comm_net_z52, comm_net_z156.

Report date = Tuesday of the week (snapshot date, NOT release date).
User of this data must lag by ≥3 days to respect Fri-afternoon release.
"""

from __future__ import annotations

import io
import sys
import zipfile
from pathlib import Path

import pandas as pd
import requests

OUT_DIR = Path("data/cot_cache")
RAW_DIR = Path("data/cot_raw")

# CFTC contract-name substring → tradeable symbol, with sign for commercial_net.
# Sign is +1 if positive commercial_net should be treated as "commercials long the
# tradeable symbol's base currency / asset". For XXXUSD pairs this matches directly.
# For USDXXX pairs (USDJPY, USDCAD, USDCHF) the CFTC contract is foreign currency
# vs USD, so long-foreign means short-USD-against-foreign, i.e. short USDXXX — flip.
CONTRACT_MAP = [
    ("EURO FX",             "EURUSD",  +1),
    ("BRITISH POUND",       "GBPUSD",  +1),
    ("JAPANESE YEN",        "USDJPY",  -1),
    ("AUSTRALIAN DOLLAR",   "AUDUSD",  +1),
    ("NEW ZEALAND DOLLAR",  "NZDUSD",  +1),
    ("CANADIAN DOLLAR",     "USDCAD",  -1),
    ("SWISS FRANC",         "USDCHF",  -1),
    ("GOLD",                "XAUUSD",  +1),
    ("SILVER",              "XAGUSD",  +1),
    ("COPPER- #1",          "CUUSD",   +1),
    ("COPPER",              "CUUSD",   +1),  # fallback
    ("PLATINUM",            "XPTUSD",  +1),
    ("CRUDE OIL, LIGHT SWEET", "WTIUSD", +1),
    ("WTI-PHYSICAL",        "WTIUSD",  +1),
    ("BITCOIN",             "BTCUSD",  +1),
]

START_YEAR = 2000
END_YEAR = 2026


def fetch_year(year: int) -> pd.DataFrame | None:
    """Return a DataFrame of all contracts for `year`, or None on failure."""
    url = f"https://www.cftc.gov/files/dea/history/dea_fut_xls_{year}.zip"
    local_zip = RAW_DIR / f"dea_fut_xls_{year}.zip"
    if not local_zip.exists():
        RAW_DIR.mkdir(parents=True, exist_ok=True)
        try:
            r = requests.get(url, timeout=60)
            if r.status_code != 200:
                print(f"  {year}: HTTP {r.status_code}", flush=True)
                return None
            local_zip.write_bytes(r.content)
        except Exception as e:
            print(f"  {year}: fetch failed {e}", flush=True)
            return None
    try:
        with zipfile.ZipFile(local_zip) as z:
            names = z.namelist()
            # find the xls inside
            xls_name = next((n for n in names if n.lower().endswith(".xls")), None)
            if xls_name is None:
                print(f"  {year}: no xls in zip; members={names}", flush=True)
                return None
            with z.open(xls_name) as f:
                data = f.read()
        df = pd.read_excel(io.BytesIO(data))
        return df
    except Exception as e:
        print(f"  {year}: parse failed {e}", flush=True)
        return None


def map_contract(name: str) -> tuple[str, int] | None:
    upper = name.upper()
    for pattern, symbol, sign in CONTRACT_MAP:
        if pattern in upper:
            return (symbol, sign)
    return None


def extract_symbol(df: pd.DataFrame, symbol: str, sign: int) -> pd.DataFrame:
    """Filter df for rows matching `symbol` via CONTRACT_MAP patterns. Return
    normalized columns."""
    # Column names from CFTC COT long-form. Accept both historical and modern variants.
    name_cols = [c for c in df.columns if "Market_and_Exchange" in c or "Market and Exchange" in c]
    if not name_cols:
        # older format may use 'CFTC Contract Market Code' + name in different column
        raise ValueError(f"Can't find market-name column in: {list(df.columns)[:10]}")
    name_col = name_cols[0]
    # Date column
    date_cols = [c for c in df.columns if "Report_Date_as_YYYY-MM-DD" in c or "Report_Date_as_MM_DD_YYYY" in c]
    if not date_cols:
        date_cols = [c for c in df.columns if "Report" in c and "Date" in c]
    date_col = date_cols[0]

    # Filter rows by contract pattern
    masks = []
    for pattern, sym, _ in CONTRACT_MAP:
        if sym == symbol:
            masks.append(df[name_col].astype(str).str.upper().str.contains(pattern, na=False, regex=False))
    if not masks:
        return pd.DataFrame()
    mask = masks[0]
    for m in masks[1:]:
        mask = mask | m
    sub = df[mask].copy()
    if sub.empty:
        return pd.DataFrame()

    # CFTC standard column names 2004+: Comm_Positions_Long_All, NonComm_Positions_Long_All.
    # Matcher must distinguish "Comm" (commercial) from "NonComm" (noncommercial).
    cols = list(sub.columns)

    def find_exact(name_patterns: list[str]) -> str | None:
        for c in cols:
            if c in name_patterns:
                return c
        return None

    def find_fuzzy(must_contain: list[str], must_not_contain: list[str] = ()) -> str | None:
        for c in cols:
            up = c.upper()
            if all(p.upper() in up for p in must_contain):
                if not any(bad.upper() in up for bad in must_not_contain):
                    return c
        return None

    c_long  = find_exact(["Comm_Positions_Long_All", "Comm Positions-Long (All)"]) \
              or find_fuzzy(["Comm", "Long", "All"], must_not_contain=["NonComm", "Non_Comm"])
    c_short = find_exact(["Comm_Positions_Short_All", "Comm Positions-Short (All)"]) \
              or find_fuzzy(["Comm", "Short", "All"], must_not_contain=["NonComm", "Non_Comm"])
    n_long  = find_exact(["NonComm_Positions_Long_All", "NonComm Positions-Long (All)"]) \
              or find_fuzzy(["NonComm", "Long", "All"])
    n_short = find_exact(["NonComm_Positions_Short_All", "NonComm Positions-Short (All)"]) \
              or find_fuzzy(["NonComm", "Short", "All"])
    oi      = find_exact(["Open_Interest_All", "Open Interest (All)"]) \
              or find_fuzzy(["Open", "Interest", "All"])

    if any(c is None for c in [c_long, c_short, n_long, n_short, oi]):
        raise ValueError(f"Missing columns. Have: {[c for c in sub.columns if 'long' in c.lower() or 'short' in c.lower() or 'open' in c.lower()][:15]}")

    out = pd.DataFrame({
        "report_date": pd.to_datetime(sub[date_col], errors="coerce"),
        "commercial_long": pd.to_numeric(sub[c_long], errors="coerce"),
        "commercial_short": pd.to_numeric(sub[c_short], errors="coerce"),
        "noncommercial_long": pd.to_numeric(sub[n_long], errors="coerce"),
        "noncommercial_short": pd.to_numeric(sub[n_short], errors="coerce"),
        "open_interest": pd.to_numeric(sub[oi], errors="coerce"),
    }).dropna(subset=["report_date"])

    out["commercial_net"] = sign * (out["commercial_long"] - out["commercial_short"])
    out["noncommercial_net"] = sign * (out["noncommercial_long"] - out["noncommercial_short"])
    out = out.sort_values("report_date").drop_duplicates(subset=["report_date"])
    return out


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    all_years: list[pd.DataFrame] = []
    print(f"Fetching CFTC COT {START_YEAR}-{END_YEAR}...", flush=True)
    for y in range(START_YEAR, END_YEAR + 1):
        df = fetch_year(y)
        if df is None:
            continue
        all_years.append(df)
        print(f"  {y}: {len(df)} rows", flush=True)
    if not all_years:
        print("FATAL: no COT years fetched", flush=True)
        return 1
    full = pd.concat(all_years, ignore_index=True, sort=False)
    print(f"Combined: {len(full)} rows across years", flush=True)

    # Unique tradeable symbols from map
    symbols = sorted({sym for _, sym, _ in CONTRACT_MAP})
    for sym in symbols:
        # Use first mapping to get the sign
        sign = next(s for _, y, s in CONTRACT_MAP if y == sym)
        try:
            out = extract_symbol(full, sym, sign)
        except Exception as e:
            print(f"  {sym}: extraction failed {e}", flush=True)
            continue
        if out.empty:
            print(f"  {sym}: no rows", flush=True)
            continue
        # Z-scores 52 and 156 week rolling
        out["comm_net_z52"] = (
            (out["commercial_net"] - out["commercial_net"].rolling(52, min_periods=26).mean())
            / out["commercial_net"].rolling(52, min_periods=26).std(ddof=0)
        )
        out["comm_net_z156"] = (
            (out["commercial_net"] - out["commercial_net"].rolling(156, min_periods=52).mean())
            / out["commercial_net"].rolling(156, min_periods=52).std(ddof=0)
        )
        out_path = OUT_DIR / f"{sym}_cot.parquet"
        out.to_parquet(out_path, index=False)
        print(f"  saved {sym}: {len(out)} rows -> {out_path}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
