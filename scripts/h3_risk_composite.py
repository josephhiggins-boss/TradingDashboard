"""H3: Risk-on / risk-off composite signal.

Plan: Composite z-score of VIX + HY spread + DXY momentum - yield curve slope.
High composite = stress → buy safe havens (XAU, USDJPY short, USDCHF short).
Low composite = risk-on → buy carry / growth (AUD, BTC, equities proxy).

Data:
  VIXCLS, BAMLH0A0HYM2, DGS10, DGS2, T10Y2Y (FRED)
  DXY (Dukascopy)  for momentum component

Signal at T: composite_z = z(VIX) + z(HY) - z(10Y-2Y) + z(DXY mom 20d) - z(SPX mom 60d).
  We lack SPX; substitute -z(XAU mom 60d) (risk-off proxy inverted).

Pre-check (cheap): Spearman rho on applicable symbols.
  Risk-on: AUDUSD, NZDUSD, XAUUSD, BTCUSD, ETHUSD (expect rho<0)
  Risk-off: USDJPY, USDCHF, DXY (expect rho>0)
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
OUT_JSON = Path("data/h3_risk_results.json")

RISK_ON_SYMBOLS = ["AUDUSD", "NZDUSD", "XAUUSD", "BTCUSD", "ETHUSD"]
RISK_OFF_SYMBOLS = ["USDJPY", "USDCHF"]

SL_ATR, TP_ATR = 1.5, 3.0
Z_LOW, Z_HIGH = -1.0, 1.0
FWD_DAYS = 5
HOLD_D1 = 5
HOLD_H4 = 30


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


def load_fred(series_id: str) -> pd.Series | None:
    path = FRED_DIR / f"{series_id}.parquet"
    if not path.exists():
        return None
    df = pd.read_parquet(path)
    return pd.Series(df["value"].values, index=pd.to_datetime(df["date"]))


def zscore(s: pd.Series, window: int = 252) -> pd.Series:
    mu = s.rolling(window, min_periods=60).mean()
    sd = s.rolling(window, min_periods=60).std(ddof=0)
    return (s - mu) / sd


def build_composite() -> pd.Series:
    vix = load_fred("VIXCLS")
    hy = load_fred("BAMLH0A0HYM2")
    slope = load_fred("T10Y2Y")
    dxy_h4 = load_bars("DXY", "H4")
    xau_d1 = load_bars("XAUUSD", "D1") or load_bars("XAUUSD", "H4")

    daily_idx = pd.date_range("2004-01-01", "2026-04-17", freq="D")

    def to_daily(s):
        return s.reindex(daily_idx).ffill(limit=7)

    dxy_close = dxy_h4["close"].resample("D").last() if dxy_h4 is not None else pd.Series(dtype=float)
    xau_close = xau_d1["close"].resample("D").last() if xau_d1 is not None else pd.Series(dtype=float)

    dxy_mom = dxy_close.pct_change(20)
    xau_mom = xau_close.pct_change(60)

    comp = (
        zscore(to_daily(vix)).fillna(0)
        + zscore(to_daily(hy)).fillna(0)
        - zscore(to_daily(slope)).fillna(0)
        + zscore(to_daily(dxy_mom)).fillna(0)
        - zscore(to_daily(xau_mom)).fillna(0)
    )
    return comp


def main() -> int:
    comp = build_composite()
    print(f"Composite built: {len(comp)} days, range {comp.min():.2f}..{comp.max():.2f}", flush=True)

    prechecks, variants = [], []

    for sym in RISK_ON_SYMBOLS + RISK_OFF_SYMBOLS:
        for tf in ("D1", "H4"):
            bars = load_bars(sym, tf)
            if bars is None:
                continue
            horizon = FWD_DAYS if tf == "D1" else FWD_DAYS * 6
            fwd = forward_returns(bars["close"], horizon)

            # Reindex composite to bar times (daily → bar via ffill by date)
            comp_bars = pd.Series(comp.values, index=comp.index).reindex(
                bars.index.union(comp.index)
            ).sort_index().ffill().reindex(bars.index)

            rho, n = spearman_rho(comp_bars.shift(1), fwd)
            bucket = "risk_on" if sym in RISK_ON_SYMBOLS else "risk_off"
            expected_sign = -1 if bucket == "risk_on" else +1
            prechecks.append({
                "symbol": sym, "tf": tf, "bucket": bucket,
                "rho": round(rho, 4), "n": n,
                "expected_sign": expected_sign,
                "correct_sign": (rho * expected_sign) > 0,
            })
            print(f"  {sym:7s}[{tf}] {bucket:8s} rho={rho:+.4f} (expected sign: {expected_sign:+d})", flush=True)

            # Execution: high composite → short risk-on, long risk-off; low → opposite.
            sig = pd.Series(0, index=bars.index, dtype=int)
            cb = comp_bars.shift(1)
            if bucket == "risk_on":
                sig[cb >= Z_HIGH] = -1
                sig[cb <= Z_LOW] = +1
            else:
                sig[cb >= Z_HIGH] = +1
                sig[cb <= Z_LOW] = -1
            nonzero = int((sig != 0).sum())
            if nonzero < 30:
                continue
            hold = HOLD_D1 if tf == "D1" else HOLD_H4
            pooled, entries, folds = k_fold_signal_backtest(
                bars, sig, sym, sl_atr=SL_ATR, tp_atr=TP_ATR, hold_max_bars=hold,
            )
            boot = bootstrap_pf(pooled)
            Path(f"data/h3_risk_{sym}_{tf}.json").write_text(json.dumps({
                "pnls": pooled, "entries": [str(t) for t in entries], "folds": folds, **boot,
            }, default=str, indent=1), encoding="utf-8")
            passes = boot["n"] >= 30 and boot["p5"] >= 1.0
            variants.append({"symbol": sym, "tf": tf, "bucket": bucket, "folds": folds, **boot, "pass": passes})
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
