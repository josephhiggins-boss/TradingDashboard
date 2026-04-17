"""Deep-n bootstrap for London session breakout (shortlist #1).

Spec (from tasks/research_new_strategies_2026-04-15.md):
  Universe : EURUSD, GBPUSD, EURGBP on H1
  Asian    : high/low of H1 bars 22:00 UTC (prior day) .. 06:00 UTC inclusive
  Entry    : first H1 close at or after 07:00 UTC where
               close > Asian_high + 0.2 * ATR(20, H1)    (LONG; SHORT symmetric)
  Coil     : only trade when Asian_range < 0.8 * ATR(20, D1)
  Stop     : min(opposite_Asian_extreme, 1.5 * ATR(20, H1))
  TP       : 2.5 * ATR(20, H1)
  Time-stop: flat at 15:00 UTC if neither SL nor TP hit
  Semantics: close[i] + edge-trigger (at most one entry per day per direction)
  Params   : shared across 3 symbols. No per-symbol iteration.

Promotion bar (kill-on-fail):
  pooled n >= 90 AND per-symbol n >= 30 AND pooled p5 >= 1.0 (R-multiple space)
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
SYMBOLS = ["EURUSD", "GBPUSD", "EURGBP"]

# Strategy params (shared across symbols)
BUFFER_ATR = 0.2
COIL_MULT = 0.8
SL_ATR_CAP = 1.5
TP_ATR = 2.5
ATR_PERIOD_H1 = 20
ATR_PERIOD_D1 = 20
ASIAN_START_HOUR = 22  # prior day
ASIAN_END_HOUR = 7     # exclusive; bars 22..06 inclusive
ENTRY_START_HOUR = 7
TIME_STOP_HOUR = 15

# Bootstrap
K_FOLDS = 5
TRAIN_FRAC = 0.67
N_BOOTSTRAP = 2000
SEED = 42


def atr(df: pd.DataFrame, period: int) -> pd.Series:
    hl = df["high"] - df["low"]
    hc = (df["high"] - df["close"].shift()).abs()
    lc = (df["low"] - df["close"].shift()).abs()
    tr = pd.concat([hl, hc, lc], axis=1).max(axis=1)
    return tr.rolling(period).mean()


def load_h1_and_d1(symbol: str) -> tuple[pd.DataFrame, pd.Series]:
    h1 = pd.read_parquet(DATA_DIR / f"{symbol}_H1.parquet").sort_index()
    if h1.index.tz is not None:
        h1.index = h1.index.tz_localize(None)
    h1["atr_h1"] = atr(h1, ATR_PERIOD_H1)
    d1 = h1.resample("1D").agg({"open": "first", "high": "max",
                                 "low": "min", "close": "last"}).dropna()
    d1["atr_d1"] = atr(d1, ATR_PERIOD_D1)
    # Map D1 ATR back onto H1 bars (prior-day's ATR, to avoid lookahead)
    h1["atr_d1"] = d1["atr_d1"].shift(1).reindex(h1.index.normalize()).values
    return h1, d1


def build_trades(h1: pd.DataFrame, symbol: str) -> list[dict]:
    """Simulate the strategy on H1 bars. One entry attempt per (day, direction).

    Returns list of trade dicts with fields: entry_time, exit_time, side,
    entry, exit, sl, tp, pnl_pips, R (risk in pips at entry).
    """
    pip = get_pip_size(symbol)
    cost_pips = get_total_cost_pips(symbol)

    trades: list[dict] = []

    # Group by trading day. A "day" here is defined by the calendar date of the
    # 07:00 entry bar. Asian range for that day = bars at prior_day 22,23 + day 00..06.
    idx = h1.index
    by_date = h1.groupby(idx.normalize())
    dates = sorted(by_date.groups.keys())

    for i, day in enumerate(dates):
        # Asian bars: prior-day 22:00, 23:00 + this-day 00:00..06:00
        asian_mask = (
            ((idx >= day - pd.Timedelta(hours=2)) & (idx < day) & (idx.hour >= ASIAN_START_HOUR))
            | ((idx >= day) & (idx < day + pd.Timedelta(days=1)) & (idx.hour < ASIAN_END_HOUR))
        )
        asian = h1.loc[asian_mask]
        if len(asian) < 6:
            continue

        asian_high = asian["high"].max()
        asian_low = asian["low"].min()
        asian_range = asian_high - asian_low
        if asian_range <= 0:
            continue

        # Session bars for this day (07:00 to 14:59 inclusive; time-stop at 15:00)
        session_mask = (idx >= day) & (idx < day + pd.Timedelta(days=1)) & \
                       (idx.hour >= ENTRY_START_HOUR) & (idx.hour < TIME_STOP_HOUR)
        session = h1.loc[session_mask]
        if len(session) == 0:
            continue

        # Use first session bar's ATR H1 (and D1 ATR from prior day) as reference
        first = session.iloc[0]
        atr_h1 = first.get("atr_h1", np.nan)
        atr_d1 = first.get("atr_d1", np.nan)
        if pd.isna(atr_h1) or pd.isna(atr_d1) or atr_h1 <= 0 or atr_d1 <= 0:
            continue

        # Coil filter
        if asian_range >= COIL_MULT * atr_d1:
            continue

        buf = BUFFER_ATR * atr_h1
        up_trigger = asian_high + buf
        dn_trigger = asian_low - buf

        # Edge-trigger: find first close[i] > up_trigger OR close[i] < dn_trigger.
        # At most one entry per day (first to fire wins). No re-entry.
        entered = False
        for j, (ts, bar) in enumerate(session.iterrows()):
            if bar["close"] > up_trigger:
                side = "BUY"
                entry = float(bar["close"])
                sl_dist = min(entry - asian_low, SL_ATR_CAP * atr_h1)
                if sl_dist <= 0:
                    break
                sl = entry - sl_dist
                tp = entry + TP_ATR * atr_h1
                entered = True
            elif bar["close"] < dn_trigger:
                side = "SELL"
                entry = float(bar["close"])
                sl_dist = min(asian_high - entry, SL_ATR_CAP * atr_h1)
                if sl_dist <= 0:
                    break
                sl = entry + sl_dist
                tp = entry - TP_ATR * atr_h1
                entered = True
            if entered:
                # Simulate exit on subsequent bars (same session only)
                future = session.iloc[j + 1:]
                exit_ts = None
                exit_px = None
                exit_reason = None
                for ts2, bar2 in future.iterrows():
                    if side == "BUY":
                        # Intrabar: if both SL and TP hit, assume SL first (conservative)
                        if bar2["low"] <= sl:
                            exit_ts = ts2; exit_px = sl; exit_reason = "SL"; break
                        if bar2["high"] >= tp:
                            exit_ts = ts2; exit_px = tp; exit_reason = "TP"; break
                    else:
                        if bar2["high"] >= sl:
                            exit_ts = ts2; exit_px = sl; exit_reason = "SL"; break
                        if bar2["low"] <= tp:
                            exit_ts = ts2; exit_px = tp; exit_reason = "TP"; break
                if exit_ts is None:
                    # Time-stop at last session bar's close
                    last_bar = session.iloc[-1]
                    exit_ts = session.index[-1]
                    exit_px = float(last_bar["close"])
                    exit_reason = "TIME"

                raw_pips = (exit_px - entry) / pip if side == "BUY" else (entry - exit_px) / pip
                net_pips = raw_pips - cost_pips
                risk_pips = sl_dist / pip
                trades.append({
                    "symbol": symbol,
                    "entry_time": str(ts),
                    "exit_time": str(exit_ts),
                    "side": side,
                    "entry": entry,
                    "exit": exit_px,
                    "sl": sl,
                    "tp": tp,
                    "pnl_pips": net_pips,
                    "R": net_pips / risk_pips if risk_pips > 0 else 0.0,
                    "reason": exit_reason,
                })
                break  # done with this day
    return trades


def pf_of(vals: list[float]) -> float:
    wins = sum(v for v in vals if v > 0)
    losses = sum(-v for v in vals if v < 0)
    return wins / losses if losses > 0 else (999.0 if wins > 0 else 0.0)


def bootstrap_pf(vals: list[float], b: int = N_BOOTSTRAP, seed: int = SEED) -> dict:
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


def k_fold_oos(trades: list[dict], k: int = K_FOLDS, train_frac: float = TRAIN_FRAC) -> tuple[list[dict], list[dict]]:
    """Split trades chronologically into K walk-forward folds, TRAIN_FRAC of each is IS, rest is OOS.

    Returns (oos_trades_pooled, per_fold_stats).
    Since this strategy has no trainable params per fold (shared params across symbols),
    the IS portion is effectively just a carve-out — we only harvest the OOS slice.
    This is the same pattern scripts/bootstrap_pf_deep.py uses for fair comparison.
    """
    if len(trades) == 0:
        return [], []
    # Sort by entry_time
    trades = sorted(trades, key=lambda t: t["entry_time"])
    n = len(trades)
    fold_size = n // k
    pooled = []
    fold_stats = []
    for i in range(k):
        start = i * fold_size
        end = n if i == k - 1 else (i + 1) * fold_size + (fold_size // 3)
        slice_ = trades[start:end]
        if len(slice_) < 10:
            continue
        split = int(len(slice_) * train_frac)
        oos = slice_[split:]
        pooled.extend(oos)
        rs = [t["R"] for t in oos]
        fold_stats.append({"fold": i, "oos_n": len(oos),
                           "oos_pf": round(pf_of(rs), 2),
                           "oos_R_sum": round(sum(rs), 2)})
    return pooled, fold_stats


def main() -> int:
    print(f"London breakout bootstrap — K={K_FOLDS} folds, {N_BOOTSTRAP} resamples, R-multiple space", flush=True)
    print(f"Params: buffer={BUFFER_ATR}*ATR_H1, coil<{COIL_MULT}*ATR_D1, "
          f"SL_cap={SL_ATR_CAP}*ATR_H1, TP={TP_ATR}*ATR_H1, entry {ENTRY_START_HOUR}:00..{TIME_STOP_HOUR}:00 UTC",
          flush=True)
    print("", flush=True)

    per_symbol: dict[str, dict] = {}
    all_oos_R: list[float] = []
    all_oos_pips: list[float] = []
    all_trades: list[dict] = []

    for sym in SYMBOLS:
        path_h1 = DATA_DIR / f"{sym}_H1.parquet"
        if not path_h1.exists():
            print(f"[SKIP] {sym}: missing {path_h1}", flush=True)
            continue
        h1, _d1 = load_h1_and_d1(sym)
        trades = build_trades(h1, sym)
        all_trades.extend(trades)
        print(f"[{sym}] total raw trades generated: {len(trades)}", flush=True)

        oos, folds = k_fold_oos(trades)
        oos_R = [t["R"] for t in oos]
        oos_pips = [t["pnl_pips"] for t in oos]
        boot = bootstrap_pf(oos_R)
        per_symbol[sym] = {
            "total_n": len(trades),
            "oos_n": len(oos),
            "fold_stats": folds,
            "bootstrap_R": boot,
            "pf_R": round(pf_of(oos_R), 3),
            "pf_pips": round(pf_of(oos_pips), 3),
            "oos_pnl_pips": round(sum(oos_pips), 1),
            "win_rate": round(sum(1 for v in oos_pips if v > 0) / max(1, len(oos_pips)), 3),
        }
        print(f"    OOS n={len(oos)}  PF(R)={per_symbol[sym]['pf_R']:.2f}  "
              f"PF(pips)={per_symbol[sym]['pf_pips']:.2f}  "
              f"p5(R)={boot['p5']:.2f}  p50(R)={boot['p50']:.2f}  "
              f"net pips={per_symbol[sym]['oos_pnl_pips']:+.0f}  WR={per_symbol[sym]['win_rate']*100:.1f}%",
              flush=True)
        for f in folds:
            print(f"      fold{f['fold']}: n={f['oos_n']:3d} PF={f['oos_pf']:.2f} R_sum={f['oos_R_sum']:+.2f}",
                  flush=True)
        all_oos_R.extend(oos_R)
        all_oos_pips.extend(oos_pips)

    # Pooled
    pooled = bootstrap_pf(all_oos_R)
    pooled_pips_pf = pf_of(all_oos_pips)

    print("", flush=True)
    print("=" * 80, flush=True)
    print("POOLED (across symbols, R-multiple space)", flush=True)
    print(f"  n={pooled['n']}  PF={pooled['pf']:.3f}  p5={pooled['p5']:.3f}  p50={pooled['p50']:.3f}  p95={pooled['p95']:.3f}",
          flush=True)
    print(f"  PF(pips)={pooled_pips_pf:.3f}  total pips={sum(all_oos_pips):+.0f}", flush=True)

    # Verdict
    per_sym_pass = all(v["oos_n"] >= 30 for v in per_symbol.values())
    pooled_pass = pooled["n"] >= 90 and pooled["p5"] >= 1.0
    verdict = "PASS" if (per_sym_pass and pooled_pass) else "FAIL"
    print("", flush=True)
    print(f"VERDICT: {verdict}", flush=True)
    print(f"  per-symbol n>=30: {per_sym_pass}  (n per sym: "
          f"{ {k: v['oos_n'] for k, v in per_symbol.items()} })", flush=True)
    print(f"  pooled n>=90 AND p5>=1.0: {pooled_pass}  (n={pooled['n']}, p5={pooled['p5']})", flush=True)

    out = {
        "run_date": "2026-04-15",
        "params": {
            "buffer_atr": BUFFER_ATR, "coil_mult": COIL_MULT,
            "sl_atr_cap": SL_ATR_CAP, "tp_atr": TP_ATR,
            "atr_h1_period": ATR_PERIOD_H1, "atr_d1_period": ATR_PERIOD_D1,
            "asian_window_utc": [ASIAN_START_HOUR, ASIAN_END_HOUR],
            "entry_window_utc": [ENTRY_START_HOUR, TIME_STOP_HOUR],
        },
        "k_folds": K_FOLDS,
        "n_bootstrap": N_BOOTSTRAP,
        "per_symbol": per_symbol,
        "pooled": {**pooled, "pf_pips": round(pooled_pips_pf, 3),
                   "total_pips": round(sum(all_oos_pips), 1)},
        "verdict": verdict,
    }
    out_path = Path("data/bootstrap_london_breakout.json")
    out_path.write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
    # Save sample trades (first 10 per symbol, for writeup)
    samples = {sym: [t for t in all_trades if t["symbol"] == sym][:10] for sym in SYMBOLS}
    Path("data/london_breakout_sample_trades.json").write_text(
        json.dumps(samples, indent=2, default=str), encoding="utf-8")
    print(f"\nSaved: {out_path}", flush=True)
    return 0 if verdict == "PASS" else 2


if __name__ == "__main__":
    sys.exit(main())
