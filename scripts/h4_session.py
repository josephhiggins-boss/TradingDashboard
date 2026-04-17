"""H4: Session momentum / time-of-day.

Plan: FX bars tagged by session (Asian 00-08 UTC, London 08-16, NY 13-21).
Hypothesis: session open breakouts or mean reversions.

Variants:
  V1 London breakout: range of Asian session → long/short break, target 1R, SL 0.5R.
  V2 NY momentum: first 2h of NY vs prior 6h direction, follow momentum.
  V3 Overnight fade: Asian direction, fade at London open.

Applicable: all FX majors/crosses, metals. H1 bars.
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
    bootstrap_pf, k_fold_signal_backtest,
)

BAR_DIR = Path("data/dukascopy")
OUT_JSON = Path("data/h4_session_results.json")

SYMBOLS = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "NZDUSD", "USDCHF",
           "EURGBP", "AUDNZD", "XAUUSD", "XAGUSD"]

SL_ATR, TP_ATR = 1.0, 2.0
HOLD_H1 = 24  # single trading day max


def load_h1(sym: str) -> pd.DataFrame | None:
    path = BAR_DIR / f"{sym}_H1.parquet"
    if not path.exists():
        return None
    df = pd.read_parquet(path).sort_index()
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    return df


def session_of(hour: int) -> str:
    if 0 <= hour < 8:
        return "asia"
    if 8 <= hour < 13:
        return "london"
    if 13 <= hour < 16:
        return "overlap"
    if 16 <= hour < 21:
        return "ny"
    return "late"


def build_london_breakout(h1: pd.DataFrame) -> pd.Series:
    """Long if London open bar closes above Asian high; short if below Asian low.
    Edge-triggered at the London open bar (hour=8)."""
    sig = pd.Series(0, index=h1.index, dtype=int)
    df = h1.copy()
    df["hour"] = df.index.hour
    df["date"] = df.index.date
    # Daily Asian range
    asia = df[(df["hour"] >= 0) & (df["hour"] < 8)].groupby("date").agg(
        asia_high=("high", "max"), asia_low=("low", "min")
    )
    df = df.join(asia, on="date")
    # Signal fires on hour=8 bar
    london_open = df[df["hour"] == 8]
    long_mask = london_open["close"] > london_open["asia_high"]
    short_mask = london_open["close"] < london_open["asia_low"]
    sig.loc[london_open.index[long_mask]] = 1
    sig.loc[london_open.index[short_mask]] = -1
    return sig


def build_ny_momentum(h1: pd.DataFrame) -> pd.Series:
    """At NY open (hour=16), look at prior 6h drift. If up, go long; if down, short.
    Edge-triggered at hour=16."""
    sig = pd.Series(0, index=h1.index, dtype=int)
    df = h1.copy()
    df["hour"] = df.index.hour
    close_prev6 = df["close"].shift(6)
    ret6 = (df["close"] / close_prev6) - 1
    ny_mask = df["hour"] == 16
    sig[ny_mask & (ret6 > 0.001)] = 1
    sig[ny_mask & (ret6 < -0.001)] = -1
    return sig


def build_overnight_fade(h1: pd.DataFrame) -> pd.Series:
    """At London open (hour=8), fade the Asian session drift."""
    sig = pd.Series(0, index=h1.index, dtype=int)
    df = h1.copy()
    df["hour"] = df.index.hour
    df["date"] = df.index.date
    asia_agg = df[(df["hour"] >= 0) & (df["hour"] < 8)].groupby("date").agg(
        asia_open=("open", "first"), asia_close=("close", "last")
    )
    df = df.join(asia_agg, on="date")
    asia_ret = (df["asia_close"] / df["asia_open"]) - 1
    london_open = df[df["hour"] == 8]
    long_mask = london_open.index[(asia_ret.loc[london_open.index] < -0.003)]
    short_mask = london_open.index[(asia_ret.loc[london_open.index] > 0.003)]
    sig.loc[long_mask] = 1
    sig.loc[short_mask] = -1
    return sig


VARIANTS = [
    ("london_breakout", build_london_breakout),
    ("ny_momentum", build_ny_momentum),
    ("overnight_fade", build_overnight_fade),
]


def main() -> int:
    print("=" * 80, flush=True)
    print("H4 Session momentum: 3 variants × FX/metals", flush=True)
    print("=" * 80, flush=True)
    results = []
    for sym in SYMBOLS:
        h1 = load_h1(sym)
        if h1 is None:
            print(f"  {sym}: missing H1", flush=True)
            continue
        for name, builder in VARIANTS:
            sig = builder(h1)
            n_sig = int((sig != 0).sum())
            if n_sig < 30:
                continue
            pooled, entries, folds = k_fold_signal_backtest(
                h1, sig, sym, sl_atr=SL_ATR, tp_atr=TP_ATR, hold_max_bars=HOLD_H1,
            )
            boot = bootstrap_pf(pooled)
            # Win rate
            wins = sum(1 for p in pooled if p > 0)
            wr = wins / max(1, len(pooled))
            avg_w = np.mean([p for p in pooled if p > 0]) if wins > 0 else 0
            losses = [p for p in pooled if p < 0]
            avg_l = -np.mean(losses) if losses else 0
            ratio = avg_w / avg_l if avg_l > 0 else 0
            Path(f"data/h4_session_{sym}_{name}.json").write_text(json.dumps({
                "pnls": pooled, "entries": [str(t) for t in entries], "folds": folds,
                "wr": wr, "avg_win": avg_w, "avg_loss": avg_l, "ratio": ratio, **boot,
            }, default=str, indent=1), encoding="utf-8")
            # Gate from plan: WR>48% AND avg_win/avg_loss>1.1
            passes = boot["n"] >= 30 and boot["p5"] >= 1.0
            strong = wr > 0.48 and ratio > 1.1
            results.append({"symbol": sym, "variant": name, "folds": folds,
                            "wr": round(wr, 3), "ratio": round(ratio, 2),
                            **boot, "pass": passes, "meets_wr_gate": strong})
            flag = "PASS" if passes else "FAIL"
            print(f"  [{flag}] {sym:7s} {name:16s} n={boot['n']:4d} PF={boot['pf']:4.2f} "
                  f"floor={boot['p5']:4.2f} wr={wr:.2%} ratio={ratio:.2f}", flush=True)
    passes = [r for r in results if r["pass"]]
    OUT_JSON.write_text(json.dumps({
        "variants": results, "passes": passes,
        "verdict": "SURVIVORS" if passes else "KILL",
    }, indent=2, default=str), encoding="utf-8")
    print(f"\nSurvivors: {len(passes)}", flush=True)
    for p in passes:
        print(f"  - {p['symbol']} {p['variant']}: n={p['n']} floor={p['p5']}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
