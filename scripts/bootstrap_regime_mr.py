"""Deep-n bootstrap for Regime-Conditional Mean Reversion (shortlist #3).

Spec (from tasks/research_new_strategies_2026-04-15.md Family 4):
  Universe  : EURGBP, AUDNZD, USDCHF on H1
  Filter    : ADX(14,H1) < 20 AND BB(20,2.0) width < P30 of trailing 500 bars
  Entry LONG : close < lower_BB AND RSI(7) < 20  (edge trigger, close[i] entry)
  Entry SHORT: close > upper_BB AND RSI(7) > 80
  Stop  LONG : entry_bar_low  - 1.0 * ATR(20,H1)
  Stop  SHORT: entry_bar_high + 1.0 * ATR(20,H1)
  TP         : max(1.8 * ATR, 15 pips) from entry
  Regime-exit: ADX > 25 -> flat immediately (on bar close)

Promotion bar: pooled n >= 30/fold (K=5), pooled p5 >= 1.0 cost-inclusive.
Kill on fail. No parameter iteration.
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
SYMBOLS = ["EURGBP", "AUDNZD", "USDCHF"]

ADX_PERIOD = 14
BB_PERIOD = 20
BB_STD = 2.0
BB_WIDTH_WINDOW = 500
BB_WIDTH_PCTL = 0.30
RSI_PERIOD = 7
RSI_LONG = 20
RSI_SHORT = 80
ATR_PERIOD = 20
SL_ATR = 1.0
TP_ATR = 1.8
TP_MIN_PIPS = 15.0
ADX_ENTRY_MAX = 20.0
ADX_EXIT = 25.0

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


def rsi(close: pd.Series, period: int) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def adx(df: pd.DataFrame, period: int) -> pd.Series:
    high, low, close = df["high"], df["low"], df["close"]
    up = high.diff()
    dn = -low.diff()
    plus_dm = np.where((up > dn) & (up > 0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = pd.concat([(high - low),
                    (high - close.shift()).abs(),
                    (low - close.shift()).abs()], axis=1).max(axis=1)
    atr_ = tr.ewm(alpha=1 / period, adjust=False).mean()
    plus_di = 100 * pd.Series(plus_dm, index=df.index).ewm(alpha=1 / period, adjust=False).mean() / atr_
    minus_di = 100 * pd.Series(minus_dm, index=df.index).ewm(alpha=1 / period, adjust=False).mean() / atr_
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    return dx.ewm(alpha=1 / period, adjust=False).mean()


def load_h1(symbol: str) -> pd.DataFrame:
    path = DATA_DIR / f"{symbol}_H1.parquet"
    df = pd.read_parquet(path).sort_index()
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    df["atr"] = atr(df, ATR_PERIOD)
    df["rsi"] = rsi(df["close"], RSI_PERIOD)
    df["adx"] = adx(df, ADX_PERIOD)
    mid = df["close"].rolling(BB_PERIOD).mean()
    sd = df["close"].rolling(BB_PERIOD).std(ddof=0)
    df["bb_upper"] = mid + BB_STD * sd
    df["bb_lower"] = mid - BB_STD * sd
    df["bb_width"] = df["bb_upper"] - df["bb_lower"]
    # Use shifted rolling quantile to avoid lookahead.
    df["bb_width_p30"] = df["bb_width"].shift(1).rolling(BB_WIDTH_WINDOW).quantile(BB_WIDTH_PCTL)
    # Regime filter (at bar-close decision time — use value AT bar i, not shifted,
    # since we enter on close[i] after the bar finishes forming).
    df["narrow_bb"] = df["bb_width"] < df["bb_width_p30"]
    df["low_adx"] = df["adx"] < ADX_ENTRY_MAX
    df["regime_ok"] = df["narrow_bb"] & df["low_adx"]
    # Entry triggers (edge: flips False->True)
    long_cond = df["regime_ok"] & (df["close"] < df["bb_lower"]) & (df["rsi"] < RSI_LONG)
    short_cond = df["regime_ok"] & (df["close"] > df["bb_upper"]) & (df["rsi"] > RSI_SHORT)
    df["long_signal"] = long_cond & ~long_cond.shift(1).fillna(False)
    df["short_signal"] = short_cond & ~short_cond.shift(1).fillna(False)
    return df


def simulate(df: pd.DataFrame, symbol: str) -> list[dict]:
    pip = get_pip_size(symbol)
    cost_pips = get_total_cost_pips(symbol)
    trades: list[dict] = []
    rows = df.reset_index().to_dict("records")
    ts_col = df.index.name or "index"
    n = len(rows)
    i = 0
    while i < n:
        r = rows[i]
        atr_i = r.get("atr", np.nan)
        if not (pd.notna(atr_i) and atr_i > 0):
            i += 1; continue
        long_sig = bool(r.get("long_signal", False))
        short_sig = bool(r.get("short_signal", False))
        if not (long_sig or short_sig):
            i += 1; continue

        side = 1 if long_sig else -1
        entry = float(r["close"])
        entry_ts = r[ts_col]
        bar_low = float(r["low"]); bar_high = float(r["high"])
        atr_pips = atr_i / pip
        tp_distance = max(TP_ATR * atr_i, TP_MIN_PIPS * pip)
        if side == 1:
            sl = bar_low - SL_ATR * atr_i
            tp = entry + tp_distance
        else:
            sl = bar_high + SL_ATR * atr_i
            tp = entry - tp_distance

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
            # Regime exit (on close)
            if pd.notna(b.get("adx", np.nan)) and b["adx"] > ADX_EXIT:
                exit_px = float(b["close"]); exit_ts = b[ts_col]; exit_reason = "ADX"; break
            j += 1
        if exit_px is None:
            last = rows[-1]
            exit_px = float(last["close"]); exit_ts = last[ts_col]; exit_reason = "END"
            bars_held = len(rows) - 1 - i

        raw_pips = side * (exit_px - entry) / pip
        net_pips = raw_pips - cost_pips
        risk_pips = SL_ATR * atr_pips
        trades.append({
            "symbol": symbol,
            "side": "L" if side == 1 else "S",
            "entry_time": str(entry_ts),
            "exit_time": str(exit_ts),
            "bars_held": bars_held,
            "entry": entry, "exit": exit_px,
            "raw_pips": round(raw_pips, 1),
            "net_pips": round(net_pips, 1),
            "R": net_pips / risk_pips if risk_pips > 0 else 0.0,
            "reason": exit_reason,
        })
        i = j + 1 if j < n else n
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


def k_fold_oos(trades: list[dict], k: int = K_FOLDS, train_frac: float = TRAIN_FRAC):
    if not trades:
        return [], []
    trades = sorted(trades, key=lambda t: t["entry_time"])
    n = len(trades)
    fold_size = n // k
    pooled = []; fold_stats = []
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


def main() -> int:
    print(f"Regime-MR bootstrap — K={K_FOLDS} folds, {N_BOOTSTRAP} resamples, R-multiple", flush=True)
    print(f"Params: ADX{ADX_PERIOD}<{ADX_ENTRY_MAX} AND BBwidth<P{int(BB_WIDTH_PCTL*100)}({BB_WIDTH_WINDOW}), "
          f"RSI{RSI_PERIOD}<{RSI_LONG}/>{RSI_SHORT}, SL={SL_ATR}ATR, TP=max({TP_ATR}ATR,{TP_MIN_PIPS}p), "
          f"ADX>{ADX_EXIT}=flat", flush=True)
    print("", flush=True)

    all_trades: dict[str, list[dict]] = {}
    per_sym: dict[str, dict] = {}
    pooled_R: list[float] = []
    pooled_pips: list[float] = []

    for sym in SYMBOLS:
        df = load_h1(sym)
        trades = simulate(df, sym)
        all_trades[sym] = trades
        long_n = sum(1 for t in trades if t["side"] == "L")
        short_n = sum(1 for t in trades if t["side"] == "S")
        avg_hold = np.mean([t["bars_held"] for t in trades]) if trades else 0
        print(f"[{sym}] total trades={len(trades)} (L={long_n}/S={short_n}) "
              f"avg hold={avg_hold:.1f}h  net pips={sum(t['net_pips'] for t in trades):+.0f}",
              flush=True)

        oos, folds = k_fold_oos(trades)
        oos_R = [t["R"] for t in oos]
        oos_pips = [t["net_pips"] for t in oos]
        boot = bootstrap_pf(oos_R)
        wr = sum(1 for v in oos_pips if v > 0) / max(1, len(oos_pips))
        per_sym[sym] = {
            "total_n": len(trades), "oos_n": len(oos),
            "bootstrap_R": boot,
            "pf_R": round(pf_of(oos_R), 3), "pf_pips": round(pf_of(oos_pips), 3),
            "oos_pnl_pips": round(sum(oos_pips), 1),
            "win_rate": round(wr, 3),
            "fold_stats": folds,
        }
        print(f"  OOS n={len(oos)} PF(R)={per_sym[sym]['pf_R']:.2f} "
              f"p5={boot['p5']:.2f} net_pips={per_sym[sym]['oos_pnl_pips']:+.0f} WR={wr*100:.1f}%", flush=True)
        for f in folds:
            print(f"    fold{f['fold']}: n={f['oos_n']:3d} PF={f['oos_pf']:.2f} R={f['oos_R_sum']:+.2f}", flush=True)
        pooled_R.extend(oos_R)
        pooled_pips.extend(oos_pips)

    pooled = bootstrap_pf(pooled_R)
    pooled_pf_pips = pf_of(pooled_pips)
    pooled_total_pips = sum(pooled_pips)

    print("", flush=True)
    print("=" * 80, flush=True)
    print(f"POOLED (across symbols, R-multiple space)", flush=True)
    print(f"  n={pooled['n']} PF={pooled['pf']:.3f} p5={pooled['p5']:.3f} "
          f"p50={pooled['p50']:.3f} p95={pooled['p95']:.3f}", flush=True)
    print(f"  PF(pips)={pooled_pf_pips:.3f} total pips={pooled_total_pips:+.0f}", flush=True)

    min_fold_n = min((f["oos_n"] for sym in per_sym.values() for f in sym["fold_stats"]), default=0)
    per_sym_ok = all(v["oos_n"] >= 30 for v in per_sym.values())
    verdict_pass = pooled["p5"] >= 1.0 and per_sym_ok and min_fold_n >= 20
    print("", flush=True)
    print(f"VERDICT: {'PASS' if verdict_pass else 'FAIL'}", flush=True)
    print(f"  per-symbol n>=30: {per_sym_ok}  (n per sym: "
          f"{ {k: v['oos_n'] for k, v in per_sym.items()} })", flush=True)
    print(f"  pooled p5>=1.0: {pooled['p5'] >= 1.0}  (p5={pooled['p5']})", flush=True)

    out = {
        "run_date": "2026-04-15",
        "params": {
            "adx_period": ADX_PERIOD, "adx_entry_max": ADX_ENTRY_MAX, "adx_exit": ADX_EXIT,
            "bb_period": BB_PERIOD, "bb_std": BB_STD,
            "bb_width_window": BB_WIDTH_WINDOW, "bb_width_pctl": BB_WIDTH_PCTL,
            "rsi_period": RSI_PERIOD, "rsi_long": RSI_LONG, "rsi_short": RSI_SHORT,
            "atr_period": ATR_PERIOD, "sl_atr": SL_ATR, "tp_atr": TP_ATR, "tp_min_pips": TP_MIN_PIPS,
        },
        "per_symbol": per_sym,
        "pooled": {**pooled, "pf_pips": round(pooled_pf_pips, 3),
                   "total_pips": round(pooled_total_pips, 1)},
        "verdict": "PASS" if verdict_pass else "FAIL",
    }
    Path("data").mkdir(exist_ok=True)
    out_path = Path("data/bootstrap_regime_mr.json")
    out_path.write_text(json.dumps(out, indent=2, default=str))
    print(f"\nSaved: {out_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
