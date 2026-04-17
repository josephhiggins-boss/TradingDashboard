"""Deep-n bootstrap for DXY-filtered EURUSD momentum H4 (shortlist #5) + ablation.

Spec (from tasks/research_new_strategies_2026-04-15.md Family 3b):
  Universe : EURUSD on H4
  Trigger  : Donchian(20) breakout — close[i] > max(high[i-20..i-1])  LONG
             close[i] < min(low[i-20..i-1])  SHORT
             (edge-triggered: flip from inside->outside)
  DXY filter (primary): long only when DXY < DXY 50-EMA on H4;
                        short only when DXY > DXY 50-EMA on H4.
  Stop   : 1.5 * ATR(20,H4)
  TP     : 2.5 * ATR(20,H4)

Ablation (per research doc — DXY is 58% EUR, partially tautological):
  Run 3 variants side by side:
    V1 DXY-filter       : as spec
    V2 EUR 50-EMA filter: long only when close > EMA50(EURUSD); short symmetric
    V3 No filter        : raw Donchian breakout
  If V1 barely beats V2, the DXY "edge" is tautological.

Promotion bar: pooled p5 >= 1.0 cost-inclusive in V1. Ablation-must-beat V2 by >= 0.05 p5
to justify the DXY data dependency. Fail either → kill.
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
SYMBOL = "EURUSD"
DXY_SYMBOL = "DXY"

DONCHIAN_N = 20
EMA_PERIOD = 50
ATR_PERIOD = 20
SL_ATR = 1.5
TP_ATR = 2.5

K_FOLDS = 5
TRAIN_FRAC = 0.67
N_BOOTSTRAP = 2000
SEED = 42


def atr(df, period):
    hl = df["high"] - df["low"]
    hc = (df["high"] - df["close"].shift()).abs()
    lc = (df["low"] - df["close"].shift()).abs()
    return pd.concat([hl, hc, lc], axis=1).max(axis=1).rolling(period).mean()


def load_h4(symbol):
    df = pd.read_parquet(DATA_DIR / f"{symbol}_H4.parquet").sort_index()
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    return df


def prep(eu, dxy):
    eu["atr"] = atr(eu, ATR_PERIOD)
    eu["ema50"] = eu["close"].ewm(span=EMA_PERIOD, adjust=False).mean()
    eu["donch_high"] = eu["high"].shift(1).rolling(DONCHIAN_N).max()
    eu["donch_low"] = eu["low"].shift(1).rolling(DONCHIAN_N).min()
    eu["long_break"] = eu["close"] > eu["donch_high"]
    eu["short_break"] = eu["close"] < eu["donch_low"]
    eu["long_edge"] = eu["long_break"] & ~eu["long_break"].shift(1).fillna(False)
    eu["short_edge"] = eu["short_break"] & ~eu["short_break"].shift(1).fillna(False)
    eu["ema_long_ok"] = eu["close"] > eu["ema50"]
    eu["ema_short_ok"] = eu["close"] < eu["ema50"]
    # DXY filter
    dxy = dxy.copy()
    dxy["ema50"] = dxy["close"].ewm(span=EMA_PERIOD, adjust=False).mean()
    dxy["dxy_below"] = dxy["close"] < dxy["ema50"]  # USD weak -> favour long EURUSD
    # Align by timestamp — reindex DXY to EU index (forward-fill last known)
    dxy_aligned = dxy[["dxy_below"]].reindex(eu.index, method="ffill")
    eu["dxy_long_ok"] = dxy_aligned["dxy_below"]
    eu["dxy_short_ok"] = ~dxy_aligned["dxy_below"].fillna(False)
    return eu


def simulate(eu, variant):
    """variant in {'V1_DXY', 'V2_EMA', 'V3_NONE'}"""
    pip = get_pip_size(SYMBOL)
    cost_pips = get_total_cost_pips(SYMBOL)
    rows = eu.reset_index().to_dict("records")
    ts_col = eu.index.name or "index"
    n = len(rows)
    trades = []
    i = 0
    while i < n:
        r = rows[i]
        atr_i = r.get("atr", np.nan)
        if not (pd.notna(atr_i) and atr_i > 0):
            i += 1; continue
        long_edge = bool(r.get("long_edge", False))
        short_edge = bool(r.get("short_edge", False))
        if not (long_edge or short_edge):
            i += 1; continue

        if variant == "V1_DXY":
            long_ok = bool(r.get("dxy_long_ok", False))
            short_ok = bool(r.get("dxy_short_ok", False))
        elif variant == "V2_EMA":
            long_ok = bool(r.get("ema_long_ok", False))
            short_ok = bool(r.get("ema_short_ok", False))
        else:  # V3_NONE
            long_ok = True; short_ok = True

        side = 0
        if long_edge and long_ok:
            side = 1
        elif short_edge and short_ok:
            side = -1
        if side == 0:
            i += 1; continue

        entry = float(r["close"])
        entry_ts = r[ts_col]
        if side == 1:
            sl = entry - SL_ATR * atr_i; tp = entry + TP_ATR * atr_i
        else:
            sl = entry + SL_ATR * atr_i; tp = entry - TP_ATR * atr_i

        j = i + 1
        exit_px = None; exit_ts = None; exit_reason = None; bars_held = 0
        while j < n:
            b = rows[j]
            bars_held += 1
            hi = float(b["high"]); lo = float(b["low"])
            if side == 1:
                if lo <= sl:
                    exit_px = sl; exit_ts = b[ts_col]; exit_reason = "SL"; break
                if hi >= tp:
                    exit_px = tp; exit_ts = b[ts_col]; exit_reason = "TP"; break
            else:
                if hi >= sl:
                    exit_px = sl; exit_ts = b[ts_col]; exit_reason = "SL"; break
                if lo <= tp:
                    exit_px = tp; exit_ts = b[ts_col]; exit_reason = "TP"; break
            j += 1
        if exit_px is None:
            last = rows[-1]
            exit_px = float(last["close"]); exit_ts = last[ts_col]; exit_reason = "END"
            bars_held = len(rows) - 1 - i
        raw_pips = side * (exit_px - entry) / pip
        net_pips = raw_pips - cost_pips
        risk_pips = SL_ATR * atr_i / pip
        trades.append({
            "symbol": SYMBOL, "side": "L" if side == 1 else "S",
            "entry_time": str(entry_ts), "exit_time": str(exit_ts),
            "bars_held": bars_held, "net_pips": round(net_pips, 1),
            "R": net_pips / risk_pips if risk_pips > 0 else 0.0,
            "reason": exit_reason,
        })
        i = j + 1 if j < n else n
    return trades


def pf_of(vals):
    wins = sum(v for v in vals if v > 0)
    losses = sum(-v for v in vals if v < 0)
    return wins / losses if losses > 0 else (999.0 if wins > 0 else 0.0)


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
    print(f"DXY-filtered EURUSD H4 bootstrap — K={K_FOLDS} folds, {N_BOOTSTRAP} resamples", flush=True)
    print(f"Params: Donch{DONCHIAN_N} breakout, EMA{EMA_PERIOD} / DXY filter, "
          f"SL={SL_ATR}ATR TP={TP_ATR}ATR", flush=True)
    print("", flush=True)

    eu = load_h4(SYMBOL)
    dxy = load_h4(DXY_SYMBOL)
    eu = prep(eu, dxy)

    results = {}
    for v in ("V1_DXY", "V2_EMA", "V3_NONE"):
        trades = simulate(eu, v)
        oos, folds = k_fold_oos(trades)
        oos_R = [t["R"] for t in oos]
        oos_pips = [t["net_pips"] for t in oos]
        boot = bootstrap_pf(oos_R)
        wr = sum(1 for v2 in oos_pips if v2 > 0) / max(1, len(oos_pips))
        print(f"[{v}] total={len(trades)}  OOS n={len(oos)} "
              f"PF(R)={pf_of(oos_R):.2f} p5={boot['p5']:.2f} "
              f"net_pips={sum(oos_pips):+.0f} WR={wr*100:.1f}%", flush=True)
        for f in folds:
            print(f"    fold{f['fold']}: n={f['oos_n']:3d} PF={f['oos_pf']:.2f} R={f['oos_R_sum']:+.2f}", flush=True)
        results[v] = {"total_n": len(trades), "oos_n": len(oos),
                      "pf_R": round(pf_of(oos_R), 3), "bootstrap_R": boot,
                      "total_pips": round(sum(oos_pips), 1),
                      "win_rate": round(wr, 3),
                      "fold_stats": folds}

    v1 = results["V1_DXY"]["bootstrap_R"]["p5"]
    v2 = results["V2_EMA"]["bootstrap_R"]["p5"]
    v3 = results["V3_NONE"]["bootstrap_R"]["p5"]
    print("", flush=True); print("=" * 80, flush=True)
    passes = v1 >= 1.0
    beats_ablation = (v1 - v2) >= 0.05
    verdict = "PASS" if (passes and beats_ablation) else "FAIL"
    print(f"VERDICT: {verdict}", flush=True)
    print(f"  V1 DXY p5={v1}  V2 EMA p5={v2}  V3 none p5={v3}", flush=True)
    print(f"  V1 clears 1.0: {passes}  V1 beats V2 by >=0.05: {beats_ablation}", flush=True)

    Path("data").mkdir(exist_ok=True)
    out = {"run_date": "2026-04-15", "variants": results, "verdict": verdict}
    Path("data/bootstrap_dxy_eurusd.json").write_text(json.dumps(out, indent=2, default=str))
    print(f"\nSaved: data/bootstrap_dxy_eurusd.json", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
