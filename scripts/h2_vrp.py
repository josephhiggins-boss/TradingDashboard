"""H2: Variance Risk Premium (IV/RV) contrarian.

Plan: When implied vol (GVZ/VIX) is much higher than realized vol over the same
forward horizon, options are expensive → contrarian LONG the underlying (vol
mean-reverts). When IV << RV, options cheap → SHORT (volatility rising).

Applicability:
  XAUUSD  ← GVZCLS (gold IV)
  EURUSD  ← VIXCLS (S&P IV as risk-on proxy; weak mapping but test)
  WTIUSD  ← OVXCLS (crude oil IV)
  BTCUSD  ← no FRED IV, use realized-only as fallback

Pre-check (cheap): Spearman rho(IV/RV, forward N-day return).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from research_harness import (  # type: ignore
    bootstrap_pf,
    k_fold_signal_backtest,
    spearman_rho,
    forward_returns,
)

FRED_DIR = Path("data/fred")
BAR_DIR = Path("data/dukascopy")
CRYPTO_DIR = Path("data/crypto_cache")
OUT_JSON = Path("data/h2_vrp_results.json")

# (symbol, IV series, bar timeframe). D1 bars unavailable — using H4 throughout.
PAIRS = [
    ("XAUUSD", "GVZCLS", "H4"),
    ("EURUSD", "VIXCLS", "H4"),
    ("WTIUSD", "OVXCLS", "H4"),
    ("BTCUSD", "VIXCLS", "H4"),  # VIX as risk proxy
]

SL_ATR = 1.5
TP_ATR = 3.0
HOLD_MAX_D1 = 5
HOLD_MAX_H4 = 30
RV_WINDOW = 20      # days for realized vol
FWD_DAYS = 5

THRESH_HIGH = 1.3   # IV/RV > 1.3 → LONG (contrarian vol-mean-reversion)
THRESH_LOW = 0.8    # IV/RV < 0.8 → SHORT


def load_bars(symbol: str, tf: str) -> pd.DataFrame | None:
    if symbol in ("BTCUSD", "ETHUSD", "SOLUSD"):
        path = CRYPTO_DIR / f"{symbol}_{tf}.parquet"
    else:
        path = BAR_DIR / f"{symbol}_{tf}.parquet"
    if not path.exists():
        return None
    df = pd.read_parquet(path).sort_index()
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    return df


def compute_rv(close: pd.Series, window: int = RV_WINDOW, annualize_days: int = 252) -> pd.Series:
    """Realized vol (annualized %) from log returns. Matches FRED IV scale."""
    logret = np.log(close / close.shift(1))
    rv = logret.rolling(window).std() * np.sqrt(annualize_days) * 100
    return rv


def build_signal(bars: pd.DataFrame, iv_series: pd.Series) -> tuple[pd.Series, pd.Series]:
    """Return (signal [-1/0/+1], iv_over_rv ratio) on bars index."""
    close = bars["close"] if hasattr(bars, "close") else bars["close"]
    # RV on daily close (for D1) or approximated at bar freq
    rv = compute_rv(close)
    iv = iv_series.reindex(bars.index.union(iv_series.index)).sort_index().ffill().reindex(bars.index)
    iv_over_rv = iv / rv
    # Lag 1 bar (next-bar decision)
    iv_over_rv_lag = iv_over_rv.shift(1)
    sig = pd.Series(0, index=bars.index, dtype=int)
    sig[iv_over_rv_lag >= THRESH_HIGH] = 1   # vol rich → LONG (contrarian)
    sig[iv_over_rv_lag <= THRESH_LOW] = -1
    return sig, iv_over_rv


def main() -> int:
    print("=" * 80, flush=True)
    print("H2 VRP pre-check: Spearman rho(IV/RV, forward 5d return)", flush=True)
    print("=" * 80, flush=True)

    prechecks, variants = [], []

    for symbol, iv_id, tf in PAIRS:
        iv_path = FRED_DIR / f"{iv_id}.parquet"
        if not iv_path.exists():
            print(f"  {symbol} / {iv_id}: missing FRED", flush=True)
            continue
        iv_df = pd.read_parquet(iv_path)
        iv = pd.Series(iv_df["value"].values, index=pd.to_datetime(iv_df["date"]))

        bars = load_bars(symbol, tf)
        if bars is None:
            print(f"  {symbol}: missing {tf} bars", flush=True)
            continue

        sig, iv_rv = build_signal(bars, iv)
        # Pre-check
        horizon = FWD_DAYS if tf == "D1" else FWD_DAYS * 6  # H4=6 bars/day
        fwd = forward_returns(bars["close"], horizon)
        rho, n = spearman_rho(iv_rv, fwd)
        pc = {"symbol": symbol, "iv_source": iv_id, "tf": tf, "rho": round(rho, 4), "n": n}
        prechecks.append(pc)
        print(f"  {symbol:7s} [{tf}] iv={iv_id}  rho={rho:+.4f} (n={n})  signal_nonzero={int((sig!=0).sum())}", flush=True)

        # Execution
        if (sig != 0).sum() < 30:
            print(f"    skip execution: signal too sparse", flush=True)
            continue
        hold = HOLD_MAX_D1 if tf == "D1" else HOLD_MAX_H4
        pooled, entries, folds = k_fold_signal_backtest(
            bars, sig, symbol, sl_atr=SL_ATR, tp_atr=TP_ATR, hold_max_bars=hold,
        )
        boot = bootstrap_pf(pooled)
        # save intermediate
        Path(f"data/h2_vrp_{symbol}_{iv_id}.json").write_text(json.dumps({
            "pnls": pooled, "entries": [str(t) for t in entries], "folds": folds, **boot,
        }, default=str, indent=1), encoding="utf-8")
        passes = boot["n"] >= 30 and boot["p5"] >= 1.0
        variants.append({"symbol": symbol, "iv_source": iv_id, "tf": tf, "folds": folds, **boot, "pass": passes})
        flag = "PASS" if passes else "FAIL"
        print(f"    [{flag}] exec n={boot['n']} PF={boot['pf']} floor={boot['p5']}", flush=True)

    passes = [v for v in variants if v["pass"]]
    payload = {"prechecks": prechecks, "variants": variants, "passes": passes,
               "verdict": "SURVIVORS" if passes else "KILL"}
    OUT_JSON.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    print(f"\nSaved to {OUT_JSON}. Survivors: {len(passes)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
