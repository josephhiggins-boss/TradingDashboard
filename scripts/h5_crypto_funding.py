"""H5: Crypto funding rate / OI contrarian signals.

Plan:
  V1 Funding contrarian: extreme positive funding (perpetual longs crowded) → SHORT
                        extreme negative funding → LONG
  V2 OI divergence: OI rising while price flat → build-up breakout
  V3 BTC dominance: BTC.D momentum rotation signal (skipped if CoinGecko fails)

Data: Binance Futures public REST (no auth). ccxt.binanceusdm() or direct fapi.binance.com.

Lag convention: funding settles at 00:00/08:00/16:00 UTC; use "previous settlement"
  (at least 1 settlement ago) as signal input to avoid fill-time leakage.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from research_harness import (  # type: ignore
    bootstrap_pf, k_fold_signal_backtest, spearman_rho, forward_returns,
)

CRYPTO_DIR = Path("data/crypto_cache")
FUND_DIR = Path("data/binance_funding")
FUND_DIR.mkdir(parents=True, exist_ok=True)
OUT_JSON = Path("data/h5_crypto_results.json")

SYMBOLS = [("BTCUSD", "BTCUSDT"), ("ETHUSD", "ETHUSDT"), ("SOLUSD", "SOLUSDT")]

SL_ATR, TP_ATR = 1.5, 3.0
HOLD_H4 = 30
FUNDING_THRESH_HIGH = 0.0003   # 3 bps/8h = extreme long crowd
FUNDING_THRESH_LOW = -0.0001


def fetch_funding(symbol: str) -> pd.DataFrame:
    """Binance Futures funding rate history. Paginated forward via startTime.
    Binance returns ascending by fundingTime; paginate by advancing startTime
    past the last record each page."""
    cache = FUND_DIR / f"{symbol}_funding.parquet"
    if cache.exists():
        df = pd.read_parquet(cache)
        # If cache spans less than 80% of the expected range (2019-09 to today),
        # assume it's a stale partial and re-fetch.
        if not df.empty:
            span_days = (df["time"].max() - df["time"].min()).days
            if span_days > 1000:  # ~3yr+ of data = trust it
                return df
            print(f"    cache span {span_days}d — re-fetching", flush=True)
    url = "https://fapi.binance.com/fapi/v1/fundingRate"
    rows = []
    start_time = 0  # from the beginning
    now_ms = int(time.time() * 1000)
    for _ in range(300):
        try:
            r = requests.get(
                url,
                params={"symbol": symbol, "limit": 1000, "startTime": start_time, "endTime": now_ms},
                timeout=30,
            )
            if r.status_code != 200:
                print(f"    HTTP {r.status_code}: {r.text[:100]}", flush=True)
                break
            data = r.json()
        except Exception as e:
            print(f"    error: {e}", flush=True)
            break
        if not data:
            break
        rows.extend(data)
        latest = data[-1]["fundingTime"]
        if latest <= start_time:
            break
        start_time = latest + 1
        if len(data) < 1000:
            break
        time.sleep(0.2)
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    df["time"] = pd.to_datetime(df["fundingTime"], unit="ms")
    df["funding_rate"] = pd.to_numeric(df["fundingRate"], errors="coerce")
    df = df[["time", "funding_rate"]].drop_duplicates("time").sort_values("time").reset_index(drop=True)
    df.to_parquet(cache, index=False)
    return df


def fetch_oi(symbol: str) -> pd.DataFrame:
    """Binance OI history at 1h resolution. Limited to last 30 days per endpoint;
    skip for this test and synthesize from futures hist if needed. Return empty
    for now — H5 V2 is optional."""
    return pd.DataFrame()


def load_bars_h4(symbol: str) -> pd.DataFrame | None:
    path = CRYPTO_DIR / f"{symbol}_H4.parquet"
    if not path.exists():
        return None
    df = pd.read_parquet(path).sort_index()
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    return df


def build_funding_signal(bars: pd.DataFrame, funding: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """Map funding (8h freq) to H4 bars. Lag 1 settlement (8h)."""
    if funding.empty:
        return pd.Series(0, index=bars.index, dtype=int), pd.Series(dtype=float)
    f = pd.Series(funding["funding_rate"].values, index=pd.to_datetime(funding["time"]))
    # Lag 1 settlement
    f_lag = f.shift(1)
    # Reindex to bars via ffill
    f_bars = f_lag.reindex(bars.index.union(f_lag.index)).sort_index().ffill().reindex(bars.index)
    sig = pd.Series(0, index=bars.index, dtype=int)
    sig[f_bars >= FUNDING_THRESH_HIGH] = -1   # crowded long → SHORT
    sig[f_bars <= FUNDING_THRESH_LOW] = +1    # crowded short → LONG
    return sig, f_bars


def main() -> int:
    print("=" * 80, flush=True)
    print("H5 Crypto funding contrarian", flush=True)
    print("=" * 80, flush=True)
    prechecks, variants = [], []
    for spot_sym, perp_sym in SYMBOLS:
        print(f"\n  {spot_sym} (perp={perp_sym})", flush=True)
        funding = fetch_funding(perp_sym)
        if funding.empty:
            print(f"    no funding data", flush=True)
            continue
        print(f"    funding: {len(funding)} rows, {funding['time'].min()}..{funding['time'].max()}", flush=True)
        bars = load_bars_h4(spot_sym)
        if bars is None:
            print(f"    no H4 bars", flush=True)
            continue
        sig, f_bars = build_funding_signal(bars, funding)
        nonzero = int((sig != 0).sum())
        print(f"    signal days nonzero={nonzero}", flush=True)

        # Pre-check
        fwd = forward_returns(bars["close"], 30)  # 5d ~ 30 H4 bars
        rho, n = spearman_rho(f_bars, fwd)
        prechecks.append({"symbol": spot_sym, "rho_funding_5dfwd": round(rho, 4), "n": n})
        print(f"    rho(funding_lag1, fwd5d_ret) = {rho:+.4f} (n={n})", flush=True)

        if nonzero < 30:
            continue

        pooled, entries, folds = k_fold_signal_backtest(
            bars, sig, spot_sym, sl_atr=SL_ATR, tp_atr=TP_ATR, hold_max_bars=HOLD_H4,
        )
        boot = bootstrap_pf(pooled)
        Path(f"data/h5_crypto_{spot_sym}_funding.json").write_text(json.dumps({
            "pnls": pooled, "entries": [str(t) for t in entries], "folds": folds, **boot,
        }, default=str, indent=1), encoding="utf-8")
        passes = boot["n"] >= 30 and boot["p5"] >= 1.0
        variants.append({"symbol": spot_sym, "variant": "funding_contrarian", "folds": folds,
                         **boot, "pass": passes})
        flag = "PASS" if passes else "FAIL"
        print(f"    [{flag}] exec n={boot['n']} PF={boot['pf']} floor={boot['p5']}", flush=True)

    passes = [v for v in variants if v["pass"]]
    OUT_JSON.write_text(json.dumps({
        "prechecks": prechecks, "variants": variants, "passes": passes,
        "verdict": "SURVIVORS" if passes else "KILL",
    }, indent=2, default=str), encoding="utf-8")
    print(f"\nSurvivors: {len(passes)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
