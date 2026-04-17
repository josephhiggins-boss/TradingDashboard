"""Deep-n bootstrap for Carry + Trend filter (shortlist #2).

Spec (from tasks/research_new_strategies_2026-04-15.md):
  Universe  : AUDJPY, NZDJPY on D1
  Entry long: close[i] > EMA(50,D1) AND EMA50[i] > EMA50[i-1]  (trend rising)
              transition: trend flag flipped False->True at bar i  (edge trigger)
              swap-credit gate: hard-coded True (empirically always positive for
              AUDJPY/NZDJPY across 2003-2026 — see advisor note).
  Stop      : entry - 3.0 * ATR(20,D1)
  Exit      : trailing: each bar, SL := max(SL, close - 2.5 * ATR(20,D1))
              OR close < lowest 20d low (Donchian channel exit)
              whichever triggers first.
  Vol kill  : AUDJPY 20d realized vol (stdev of log returns, annualized)
              > rolling 252d P95 of that same series -> flat, do not enter.
              NO LOOKAHEAD — uses rolling 252d window, not full-sample P95.
  Params    : shared across 2 symbols.
  Side      : LONG only (carry direction). No shorts.

Swap scenarios (load-bearing per advisor):
  s0 : 0.0 pip/day  — floor scenario, pure trend-following edge
  s1 : 0.5 pip/day  — pessimistic broker haircut
  s2 : 1.0 pip/day  — realistic haircut (~65% of theoretical)

Promotion bar: pooled n >= 30/fold (K=5), pooled p5 >= 1.0 in at least s1 scenario.
If passes only in s2: flag as broker-dependent. If fails s2: kill.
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
SYMBOLS = ["AUDJPY", "NZDJPY"]

EMA_PERIOD = 50
ATR_PERIOD = 20
SL_ATR = 3.0
TRAIL_ATR = 2.5
DONCHIAN_N = 20
VOL_WINDOW = 20
VOL_PCTL_WINDOW = 252
VOL_PCTL = 0.95

SWAP_SCENARIOS = {"s0_zero": 0.0, "s1_pessimistic": 0.5, "s2_realistic": 1.0}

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


def load_d1(symbol: str) -> pd.DataFrame:
    path = DATA_DIR / f"{symbol}_D1.parquet"
    if not path.exists():
        # Fall back to H4 resampled to D1
        path_h4 = DATA_DIR / f"{symbol}_H4.parquet"
        h4 = pd.read_parquet(path_h4).sort_index()
        if h4.index.tz is not None:
            h4.index = h4.index.tz_localize(None)
        df = h4.resample("1D").agg({"open": "first", "high": "max",
                                    "low": "min", "close": "last"}).dropna()
    else:
        df = pd.read_parquet(path).sort_index()
        if df.index.tz is not None:
            df.index = df.index.tz_localize(None)
    df["atr"] = atr(df, ATR_PERIOD)
    df["ema50"] = df["close"].ewm(span=EMA_PERIOD, adjust=False).mean()
    df["ema50_rising"] = df["ema50"].diff() > 0
    df["trend_long"] = (df["close"] > df["ema50"]) & df["ema50_rising"]
    df["trend_long_prev"] = df["trend_long"].shift(1).fillna(False)
    # Edge trigger: transition False -> True
    df["long_signal"] = df["trend_long"] & ~df["trend_long_prev"]
    # Donchian low (trailing 20d, excluding current bar)
    df["donch_low_20"] = df["low"].shift(1).rolling(DONCHIAN_N).min()
    # Vol kill-switch (rolling 252d P95, no lookahead)
    log_ret = np.log(df["close"] / df["close"].shift(1))
    df["rv20"] = log_ret.rolling(VOL_WINDOW).std() * np.sqrt(252)
    df["rv20_p95"] = df["rv20"].shift(1).rolling(VOL_PCTL_WINDOW).quantile(VOL_PCTL)
    df["vol_ok"] = df["rv20"] <= df["rv20_p95"]
    return df


def simulate(df: pd.DataFrame, symbol: str, swap_pip_per_day: float) -> list[dict]:
    pip = get_pip_size(symbol)
    cost_pips = get_total_cost_pips(symbol)
    trades: list[dict] = []
    i = 0
    rows = df.reset_index().to_dict("records")
    ts_col = df.index.name or "index"
    n = len(rows)
    while i < n:
        r = rows[i]
        sig = r.get("long_signal", False)
        vol_ok = r.get("vol_ok", False)
        atr_i = r.get("atr", np.nan)
        ema = r.get("ema50", np.nan)
        if sig and vol_ok and pd.notna(atr_i) and atr_i > 0 and pd.notna(ema):
            entry = float(r["close"])
            entry_ts = r[ts_col]
            sl = entry - SL_ATR * atr_i
            # Walk forward
            j = i + 1
            exit_px = None
            exit_ts = None
            exit_reason = None
            bars_held = 0
            while j < n:
                b = rows[j]
                bars_held += 1
                atr_j = b.get("atr", atr_i)
                # Trailing stop: raise only
                new_trail = float(b["close"]) - TRAIL_ATR * atr_j if pd.notna(atr_j) else sl
                sl = max(sl, new_trail)
                # Intrabar SL check (conservative: if low <= sl, assume SL)
                if b["low"] <= sl:
                    exit_px = sl; exit_ts = b[ts_col]; exit_reason = "TRAIL"; break
                # Donchian exit: close < 20d-low
                dn = b.get("donch_low_20", np.nan)
                if pd.notna(dn) and b["close"] < dn:
                    exit_px = float(b["close"]); exit_ts = b[ts_col]; exit_reason = "DONCH"; break
                j += 1
            if exit_px is None:
                # End of data: exit at last close
                last = rows[-1]
                exit_px = float(last["close"]); exit_ts = last[ts_col]; exit_reason = "END"
                bars_held = len(rows) - 1 - i
            raw_pips = (exit_px - entry) / pip
            swap_pips = swap_pip_per_day * bars_held
            net_pips = raw_pips - cost_pips + swap_pips
            risk_pips = (SL_ATR * atr_i) / pip
            trades.append({
                "symbol": symbol,
                "entry_time": str(entry_ts),
                "exit_time": str(exit_ts),
                "bars_held": bars_held,
                "entry": entry, "exit": exit_px,
                "raw_pips": round(raw_pips, 1),
                "swap_pips": round(swap_pips, 1),
                "net_pips": round(net_pips, 1),
                "R": net_pips / risk_pips if risk_pips > 0 else 0.0,
                "reason": exit_reason,
            })
            # Skip to bar after exit
            # Find index of exit_ts
            i = j + 1 if j < n else n
        else:
            i += 1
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
    if len(trades) == 0:
        return [], []
    trades = sorted(trades, key=lambda t: t["entry_time"])
    n = len(trades)
    fold_size = n // k
    pooled = []
    fold_stats = []
    for i in range(k):
        start = i * fold_size
        end = n if i == k - 1 else (i + 1) * fold_size + (fold_size // 3)
        slice_ = trades[start:end]
        if len(slice_) < 5:
            continue
        split = int(len(slice_) * train_frac)
        oos = slice_[split:]
        pooled.extend(oos)
        rs = [t["R"] for t in oos]
        fold_stats.append({"fold": i, "oos_n": len(oos),
                           "oos_pf": round(pf_of(rs), 2),
                           "oos_R_sum": round(sum(rs), 2)})
    return pooled, fold_stats


def run_scenario(all_trades_by_sym: dict[str, list[dict]], swap_pd: float) -> dict:
    per_sym = {}
    pooled_R = []
    pooled_pips = []
    for sym, trades in all_trades_by_sym.items():
        oos, folds = k_fold_oos(trades)
        oos_R = [t["R"] for t in oos]
        oos_pips = [t["net_pips"] for t in oos]
        boot = bootstrap_pf(oos_R)
        per_sym[sym] = {
            "total_n": len(trades),
            "oos_n": len(oos),
            "fold_stats": folds,
            "bootstrap_R": boot,
            "pf_R": round(pf_of(oos_R), 3),
            "pf_pips": round(pf_of(oos_pips), 3),
            "oos_pnl_pips": round(sum(oos_pips), 1),
            "win_rate": round(sum(1 for v in oos_pips if v > 0) / max(1, len(oos_pips)), 3),
            "avg_hold_bars": round(np.mean([t["bars_held"] for t in oos]), 1) if oos else 0,
        }
        pooled_R.extend(oos_R)
        pooled_pips.extend(oos_pips)
    pooled = bootstrap_pf(pooled_R)
    return {
        "swap_pip_per_day": swap_pd,
        "per_symbol": per_sym,
        "pooled": {**pooled, "pf_pips": round(pf_of(pooled_pips), 3),
                   "total_pips": round(sum(pooled_pips), 1)},
    }


def main() -> int:
    print(f"Carry+Trend bootstrap — K={K_FOLDS} folds, {N_BOOTSTRAP} resamples, R-multiple space", flush=True)
    print(f"Params: EMA{EMA_PERIOD} rising, SL={SL_ATR}*ATR, trail={TRAIL_ATR}*ATR, Donch{DONCHIAN_N}, "
          f"vol-kill rv20>rolling{VOL_PCTL_WINDOW}dP95", flush=True)
    print(f"Swap scenarios: {SWAP_SCENARIOS}", flush=True)
    print("", flush=True)

    # Simulate each symbol once per scenario (swap is additive, so we could do it
    # once and add swap — but bars_held varies by symbol, so we just loop).
    results = {}
    for label, swap_pd in SWAP_SCENARIOS.items():
        print(f"\n=== Scenario {label} (swap={swap_pd} pip/day) ===", flush=True)
        by_sym = {}
        for sym in SYMBOLS:
            df = load_d1(sym)
            trades = simulate(df, sym, swap_pd)
            by_sym[sym] = trades
            print(f"  [{sym}] total trades={len(trades)}  "
                  f"avg hold={np.mean([t['bars_held'] for t in trades]):.1f}d  "
                  f"net pips={sum(t['net_pips'] for t in trades):+.0f}", flush=True)
        r = run_scenario(by_sym, swap_pd)
        for sym, st in r["per_symbol"].items():
            print(f"  {sym}: OOS n={st['oos_n']} PF(R)={st['pf_R']:.2f} "
                  f"p5={st['bootstrap_R']['p5']:.2f} net_pips={st['oos_pnl_pips']:+.0f} WR={st['win_rate']*100:.1f}%",
                  flush=True)
            for f in st["fold_stats"]:
                print(f"    fold{f['fold']}: n={f['oos_n']:3d} PF={f['oos_pf']:.2f} R={f['oos_R_sum']:+.2f}", flush=True)
        p = r["pooled"]
        print(f"  POOLED: n={p['n']} PF={p['pf']:.3f} p5={p['p5']:.3f} p50={p['p50']:.3f} p95={p['p95']:.3f} pips={p['total_pips']:+.0f}",
              flush=True)
        results[label] = r

    # Verdict: pass if scenario s1_pessimistic crosses p5>=1.0
    s1 = results["s1_pessimistic"]["pooled"]
    s2 = results["s2_realistic"]["pooled"]
    s0 = results["s0_zero"]["pooled"]
    verdict = "FAIL"
    note = ""
    if s1["p5"] >= 1.0:
        verdict = "PASS"
        note = f"Clears at pessimistic swap (s1 p5={s1['p5']})."
    elif s2["p5"] >= 1.0:
        verdict = "PASS-broker-dependent"
        note = f"Only clears at realistic swap (s2 p5={s2['p5']}); fragile to broker haircut."
    else:
        verdict = "FAIL"
        note = f"Fails even with realistic swap (s2 p5={s2['p5']}). Kill per promotion rule."

    print("", flush=True)
    print("=" * 80, flush=True)
    print(f"VERDICT: {verdict}", flush=True)
    print(f"  s0_zero         p5={s0['p5']:.3f} pf={s0['pf']:.3f} pips={s0['total_pips']:+.0f}", flush=True)
    print(f"  s1_pessimistic  p5={s1['p5']:.3f} pf={s1['pf']:.3f} pips={s1['total_pips']:+.0f}", flush=True)
    print(f"  s2_realistic    p5={s2['p5']:.3f} pf={s2['pf']:.3f} pips={s2['total_pips']:+.0f}", flush=True)
    print(f"  {note}", flush=True)

    out = {
        "run_date": "2026-04-15",
        "params": {
            "ema_period": EMA_PERIOD, "atr_period": ATR_PERIOD,
            "sl_atr": SL_ATR, "trail_atr": TRAIL_ATR,
            "donchian_n": DONCHIAN_N, "vol_window": VOL_WINDOW,
            "vol_pctl_window": VOL_PCTL_WINDOW, "vol_pctl": VOL_PCTL,
        },
        "swap_scenarios": SWAP_SCENARIOS,
        "k_folds": K_FOLDS, "n_bootstrap": N_BOOTSTRAP,
        "results": results,
        "verdict": verdict,
        "note": note,
    }
    Path("data/bootstrap_carry_trend.json").write_text(
        json.dumps(out, indent=2, default=str), encoding="utf-8")
    print(f"\nSaved: data/bootstrap_carry_trend.json", flush=True)
    return 0 if verdict.startswith("PASS") else 2


if __name__ == "__main__":
    sys.exit(main())
