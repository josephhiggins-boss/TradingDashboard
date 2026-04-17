"""Deep-n bootstrap for Post-FOMC Volatility MR pooled (shortlist #4).

Spec (research doc Family 5a):
  Universe : USDJPY, EURUSD, XAUUSD on H1
  Trigger  : 4h post-release window (19:00-23:00 UTC target; we widen to 18-23 UTC
             because pre-DST announcement is 18:00 UTC).
  Gate     : realized range over FOMC day > 2.5 * 20d avg H1 range.
  Entry    : counter-trend at +1 ATR extension from release-hour close.
             LONG if price extended DOWN by >= 1 ATR from release close.
             SHORT if price extended UP by >= 1 ATR from release close.
  Stop     : 1.5 ATR. TP: 2.0 ATR. Time-stop: 24 bars (24h).
  Cost     : event-widened — use 2x normal `get_total_cost_pips`.

FOMC dates: hardcoded announcement-day list 2003-2026 (public Fed schedule).
Dates are "day on which the decision is released" — single-day meetings use
that day; two-day meetings use day 2. Announcement time 14:00 ET
(= 18:00 UTC in DST-off, 19:00 UTC in DST-on). We scan the 18-23 UTC window.

Promotion bar: pooled p5 >= 1.0, cost-inclusive. Pool across 3 symbols.
"""
from __future__ import annotations

import json
import os
import random
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.chdir(str(ROOT))

from forextrader.instruments import get_pip_size, get_total_cost_pips

DATA_DIR = Path("data/dukascopy")
SYMBOLS = ["USDJPY", "EURUSD", "XAUUSD"]

ATR_PERIOD = 20
RANGE_MULT = 2.5
EXTENSION_ATR = 1.0
SL_ATR = 1.5
TP_ATR = 2.0
TIME_STOP_BARS = 24
COST_EVENT_MULT = 2.0
UTC_WINDOW = (18, 23)  # inclusive of 18, inclusive of 22 (release hour bar opens at 18 or 19 UTC)

K_FOLDS = 5
TRAIN_FRAC = 0.67
N_BOOTSTRAP = 2000
SEED = 42

# FOMC announcement days (day of rate decision release). Best-effort hardcoded
# from public Fed schedule. If the date is off by +/-1 day the range-expansion
# gate self-filters since non-event days rarely see 2.5x range.
FOMC_DATES = [
    # 2003
    "2003-01-29", "2003-03-18", "2003-05-06", "2003-06-25", "2003-08-12", "2003-09-16", "2003-10-28", "2003-12-09",
    # 2004
    "2004-01-28", "2004-03-16", "2004-05-04", "2004-06-30", "2004-08-10", "2004-09-21", "2004-11-10", "2004-12-14",
    # 2005
    "2005-02-02", "2005-03-22", "2005-05-03", "2005-06-30", "2005-08-09", "2005-09-20", "2005-11-01", "2005-12-13",
    # 2006
    "2006-01-31", "2006-03-28", "2006-05-10", "2006-06-29", "2006-08-08", "2006-09-20", "2006-10-25", "2006-12-12",
    # 2007
    "2007-01-31", "2007-03-21", "2007-05-09", "2007-06-28", "2007-08-07", "2007-09-18", "2007-10-31", "2007-12-11",
    "2007-08-17",  # emergency discount rate cut
    # 2008
    "2008-01-22",  # emergency
    "2008-01-30", "2008-03-18", "2008-04-30", "2008-06-25", "2008-08-05", "2008-09-16", "2008-10-08",  # emergency coord
    "2008-10-29", "2008-12-16",
    # 2009
    "2009-01-28", "2009-03-18", "2009-04-29", "2009-06-24", "2009-08-12", "2009-09-23", "2009-11-04", "2009-12-16",
    # 2010
    "2010-01-27", "2010-03-16", "2010-04-28", "2010-06-23", "2010-08-10", "2010-09-21", "2010-11-03", "2010-12-14",
    # 2011
    "2011-01-26", "2011-03-15", "2011-04-27", "2011-06-22", "2011-08-09", "2011-09-21", "2011-11-02", "2011-12-13",
    # 2012
    "2012-01-25", "2012-03-13", "2012-04-25", "2012-06-20", "2012-08-01", "2012-09-13", "2012-10-24", "2012-12-12",
    # 2013
    "2013-01-30", "2013-03-20", "2013-05-01", "2013-06-19", "2013-07-31", "2013-09-18", "2013-10-30", "2013-12-18",
    # 2014
    "2014-01-29", "2014-03-19", "2014-04-30", "2014-06-18", "2014-07-30", "2014-09-17", "2014-10-29", "2014-12-17",
    # 2015
    "2015-01-28", "2015-03-18", "2015-04-29", "2015-06-17", "2015-07-29", "2015-09-17", "2015-10-28", "2015-12-16",
    # 2016
    "2016-01-27", "2016-03-16", "2016-04-27", "2016-06-15", "2016-07-27", "2016-09-21", "2016-11-02", "2016-12-14",
    # 2017
    "2017-02-01", "2017-03-15", "2017-05-03", "2017-06-14", "2017-07-26", "2017-09-20", "2017-11-01", "2017-12-13",
    # 2018
    "2018-01-31", "2018-03-21", "2018-05-02", "2018-06-13", "2018-08-01", "2018-09-26", "2018-11-08", "2018-12-19",
    # 2019
    "2019-01-30", "2019-03-20", "2019-05-01", "2019-06-19", "2019-07-31", "2019-09-18", "2019-10-30", "2019-12-11",
    # 2020
    "2020-01-29", "2020-03-03",  # emergency
    "2020-03-15",  # emergency
    "2020-04-29", "2020-06-10", "2020-07-29", "2020-09-16", "2020-11-05", "2020-12-16",
    # 2021
    "2021-01-27", "2021-03-17", "2021-04-28", "2021-06-16", "2021-07-28", "2021-09-22", "2021-11-03", "2021-12-15",
    # 2022
    "2022-01-26", "2022-03-16", "2022-05-04", "2022-06-15", "2022-07-27", "2022-09-21", "2022-11-02", "2022-12-14",
    # 2023
    "2023-02-01", "2023-03-22", "2023-05-03", "2023-06-14", "2023-07-26", "2023-09-20", "2023-11-01", "2023-12-13",
    # 2024
    "2024-01-31", "2024-03-20", "2024-05-01", "2024-06-12", "2024-07-31", "2024-09-18", "2024-11-07", "2024-12-18",
    # 2025
    "2025-01-29", "2025-03-19", "2025-05-07", "2025-06-18", "2025-07-30", "2025-09-17", "2025-10-29", "2025-12-10",
    # 2026
    "2026-01-28", "2026-03-18",
]


def atr_h1(df: pd.DataFrame, period: int = ATR_PERIOD) -> pd.Series:
    hl = df["high"] - df["low"]
    hc = (df["high"] - df["close"].shift()).abs()
    lc = (df["low"] - df["close"].shift()).abs()
    return pd.concat([hl, hc, lc], axis=1).max(axis=1).rolling(period).mean()


def load_h1(symbol: str) -> pd.DataFrame:
    df = pd.read_parquet(DATA_DIR / f"{symbol}_H1.parquet").sort_index()
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    df["atr"] = atr_h1(df)
    df["hour_range"] = df["high"] - df["low"]
    df["avg_h1_range_20d"] = df["hour_range"].shift(1).rolling(20 * 24).mean()
    return df


def simulate_fomc(df: pd.DataFrame, symbol: str, fomc_dates: list[pd.Timestamp]) -> list[dict]:
    pip = get_pip_size(symbol)
    cost = get_total_cost_pips(symbol) * COST_EVENT_MULT
    trades = []
    for fomc in fomc_dates:
        day = pd.Timestamp(fomc)
        # Find release-hour bar: earliest bar with hour in [18, 19] UTC on that date
        mask = (df.index.date == day.date()) & (df.index.hour >= UTC_WINDOW[0]) & (df.index.hour <= UTC_WINDOW[1])
        window = df.loc[mask]
        if window.empty or len(window) < 2:
            continue
        # "Release-hour close" = close of first bar in window (18:00 or 19:00)
        release_bar = window.iloc[0]
        atr_i = release_bar.get("atr", np.nan)
        avg_range = release_bar.get("avg_h1_range_20d", np.nan)
        if not (pd.notna(atr_i) and atr_i > 0 and pd.notna(avg_range) and avg_range > 0):
            continue
        # Range-expansion gate: cumulative range over the 4h window
        window_high = window["high"].max()
        window_low = window["low"].min()
        realized_range = window_high - window_low
        if realized_range < RANGE_MULT * avg_range:
            continue
        release_close = float(release_bar["close"])
        # Look for +1 ATR extension in either direction during the window
        extension_up = release_close + EXTENSION_ATR * atr_i
        extension_dn = release_close - EXTENSION_ATR * atr_i
        # Iterate bars in window, find first extension touch
        side = 0; entry_price = None; entry_idx = None
        window_rows = list(window.iterrows())
        for idx, (ts, bar) in enumerate(window_rows[1:], start=1):
            if bar["high"] >= extension_up:
                # upward extension - counter-trend SHORT at extension_up
                side = -1; entry_price = extension_up; entry_idx = (ts, idx)
                break
            if bar["low"] <= extension_dn:
                side = 1; entry_price = extension_dn; entry_idx = (ts, idx)
                break
        if side == 0:
            continue
        entry_ts = entry_idx[0]
        # Stop/TP
        if side == 1:
            sl = entry_price - SL_ATR * atr_i; tp = entry_price + TP_ATR * atr_i
        else:
            sl = entry_price + SL_ATR * atr_i; tp = entry_price - TP_ATR * atr_i
        # Walk forward up to 24 bars
        after = df.loc[df.index > entry_ts].head(TIME_STOP_BARS)
        exit_px = None; exit_ts = None; reason = None; bars_held = 0
        for ts2, b in after.iterrows():
            bars_held += 1
            hi = float(b["high"]); lo = float(b["low"])
            if side == 1:
                if lo <= sl:
                    exit_px = sl; exit_ts = ts2; reason = "SL"; break
                if hi >= tp:
                    exit_px = tp; exit_ts = ts2; reason = "TP"; break
            else:
                if hi >= sl:
                    exit_px = sl; exit_ts = ts2; reason = "SL"; break
                if lo <= tp:
                    exit_px = tp; exit_ts = ts2; reason = "TP"; break
        if exit_px is None:
            if after.empty:
                continue
            last = after.iloc[-1]
            exit_px = float(last["close"]); exit_ts = after.index[-1]; reason = "TIME"
        raw_pips = side * (exit_px - entry_price) / pip
        net_pips = raw_pips - cost
        risk_pips = SL_ATR * atr_i / pip
        trades.append({
            "symbol": symbol, "side": "L" if side == 1 else "S",
            "fomc_date": str(day.date()),
            "entry_time": str(entry_ts), "exit_time": str(exit_ts),
            "bars_held": bars_held,
            "net_pips": round(net_pips, 1),
            "R": net_pips / risk_pips if risk_pips > 0 else 0.0,
            "reason": reason,
        })
    return trades


def pf_of(vals):
    w = sum(v for v in vals if v > 0); l = sum(-v for v in vals if v < 0)
    return w / l if l > 0 else (999.0 if w > 0 else 0.0)


def bootstrap_pf(vals, b=N_BOOTSTRAP, seed=SEED):
    n = len(vals)
    if n == 0:
        return {"n": 0, "pf": 0.0, "p5": 0.0, "p50": 0.0, "p95": 0.0}
    rng = random.Random(seed)
    samples = []
    for _ in range(b):
        resampled = [vals[rng.randrange(n)] for _ in range(n)]
        samples.append(min(pf_of(resampled), 999.0))
    samples.sort()
    def pct(p):
        k = max(0, min(b - 1, int(round(p / 100 * (b - 1)))))
        return samples[k]
    return {"n": n, "pf": round(pf_of(vals), 3),
            "p5": round(pct(5), 3), "p50": round(pct(50), 3), "p95": round(pct(95), 3)}


def k_fold_oos(trades, k=K_FOLDS, train_frac=TRAIN_FRAC):
    if not trades: return [], []
    trades = sorted(trades, key=lambda t: t["entry_time"])
    n = len(trades); fold_size = n // k
    pooled = []; fold_stats = []
    for i in range(k):
        start = i * fold_size
        end = n if i == k - 1 else (i + 1) * fold_size + (fold_size // 3)
        slice_ = trades[start:end]
        if len(slice_) < 5: continue
        split = int(len(slice_) * train_frac)
        oos = slice_[split:]
        pooled.extend(oos)
        rs = [t["R"] for t in oos]
        fold_stats.append({"fold": i, "oos_n": len(oos),
                           "oos_pf": round(pf_of(rs), 2),
                           "oos_R_sum": round(sum(rs), 2)})
    return pooled, fold_stats


def main():
    print(f"Post-FOMC vol MR bootstrap — K={K_FOLDS}, B={N_BOOTSTRAP}", flush=True)
    print(f"Gate: realized range > {RANGE_MULT}x 20d avg H1 range. Entry: +{EXTENSION_ATR}ATR counter-trend.", flush=True)
    print(f"SL={SL_ATR}ATR TP={TP_ATR}ATR time-stop={TIME_STOP_BARS}bars. Cost mult={COST_EVENT_MULT}x.", flush=True)
    print(f"FOMC events hardcoded: {len(FOMC_DATES)} dates 2003-2026", flush=True)
    print("", flush=True)

    per_sym = {}; pooled_R = []; pooled_pips = []; all_trades = {}
    for sym in SYMBOLS:
        df = load_h1(sym)
        trades = simulate_fomc(df, sym, FOMC_DATES)
        all_trades[sym] = trades
        print(f"[{sym}] total trades={len(trades)}  "
              f"L={sum(1 for t in trades if t['side']=='L')} "
              f"S={sum(1 for t in trades if t['side']=='S')}  "
              f"net pips={sum(t['net_pips'] for t in trades):+.0f}", flush=True)
        pooled_R.extend(t["R"] for t in trades)
        pooled_pips.extend(t["net_pips"] for t in trades)

    # Pool for K-fold
    pooled_trades = []
    for sym, ts in all_trades.items():
        pooled_trades.extend(ts)
    oos, folds = k_fold_oos(pooled_trades)
    oos_R = [t["R"] for t in oos]
    oos_pips = [t["net_pips"] for t in oos]
    boot = bootstrap_pf(oos_R)
    wr = sum(1 for v in oos_pips if v > 0) / max(1, len(oos_pips))

    print("", flush=True); print("=" * 80, flush=True)
    print(f"POOLED (3 symbols)", flush=True)
    print(f"  total n={len(pooled_trades)}  OOS n={len(oos)}", flush=True)
    print(f"  PF(R)={pf_of(oos_R):.3f}  p5={boot['p5']:.3f}  p50={boot['p50']:.3f}  p95={boot['p95']:.3f}", flush=True)
    print(f"  PF(pips)={pf_of(oos_pips):.3f}  total_pips={sum(oos_pips):+.0f}  WR={wr*100:.1f}%", flush=True)
    for f in folds:
        print(f"    fold{f['fold']}: n={f['oos_n']:3d} PF={f['oos_pf']:.2f} R={f['oos_R_sum']:+.2f}", flush=True)

    min_fold_n = min((f["oos_n"] for f in folds), default=0)
    verdict = "PASS" if (boot["p5"] >= 1.0 and min_fold_n >= 20) else "FAIL"
    print("", flush=True)
    print(f"VERDICT: {verdict}", flush=True)
    print(f"  pooled p5>=1.0: {boot['p5'] >= 1.0}  (p5={boot['p5']})", flush=True)
    print(f"  min fold n>=20: {min_fold_n >= 20}  (min={min_fold_n})", flush=True)

    out = {
        "run_date": "2026-04-15",
        "params": {
            "range_mult": RANGE_MULT, "extension_atr": EXTENSION_ATR,
            "sl_atr": SL_ATR, "tp_atr": TP_ATR, "time_stop": TIME_STOP_BARS,
            "cost_event_mult": COST_EVENT_MULT, "n_fomc": len(FOMC_DATES),
        },
        "per_symbol_counts": {s: len(t) for s, t in all_trades.items()},
        "pooled": {**boot, "pf_pips": round(pf_of(oos_pips), 3),
                   "total_pips": round(sum(oos_pips), 1), "win_rate": round(wr, 3)},
        "fold_stats": folds, "verdict": verdict,
    }
    Path("data").mkdir(exist_ok=True)
    Path("data/bootstrap_post_fomc.json").write_text(json.dumps(out, indent=2, default=str))
    print(f"\nSaved: data/bootstrap_post_fomc.json", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
