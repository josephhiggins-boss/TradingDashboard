"""H1: COT positioning contrarian.

Plan (tasks/autonomous_research_plan_2026-04-17.md §H1):
  Signal: commercial_net z-score across 52w and 156w rolling windows.
  Hypothesis: extreme z-scores flag turning points where commercials bet against
  speculators. Contrarian = take opposite side of speculator crowd.

Pre-check (cheap): Spearman rho between commercial_net_z and forward 5-day returns
across all applicable symbols. Kill if |rho| < 0.02 universally (no directional signal).

Only if pre-check passes, run 3 execution variants:
  V1 weekly: enter long if z <= -1.5 (lagged 3d), short if z >= +1.5; hold 5d.
  V2 H1 pullback: z-filter + RSI<30/>70 pullback on H1 bars.
  V3 H4 trend: z-filter + H4 close > EMA20 (long) / < EMA20 (short).

All variants deduct get_total_cost_pips(symbol), use ATR SL/TP, walk-forward K=5.
Gate: n>=30 AND 90% CI floor >= 1.0.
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

COT_DIR = Path("data/cot_cache")
BAR_DIR = Path("data/dukascopy")
CRYPTO_DIR = Path("data/crypto_cache")
OUT_JSON = Path("data/h1_cot_results.json")
REPORT = Path("tasks/h1_cot_validation_2026-04-17.md")

# Symbols to test (from plan). Crypto BTC only since COT bitcoin began 2017.
SYMBOLS = [
    "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "NZDUSD", "USDCAD", "USDCHF",
    "XAUUSD", "XAGUSD", "CUUSD", "XPTUSD",
    # WTIUSD optional (commodity transfer already killed, skip),
    "BTCUSD",
]

# Signal lag in days (COT release is Friday for Tuesday snapshot; 3d safe buffer).
COT_LAG_DAYS = 3
Z_LONG_THRESHOLD = -1.5   # commercials heavily long → contrarian short speculators?
Z_SHORT_THRESHOLD = 1.5

# Forward-returns horizon for pre-check
FWD_HORIZON_BARS_H1 = 120   # 5 days * 24 bars
FWD_HORIZON_BARS_H4 = 30    # 5 days * 6 bars
FWD_HORIZON_BARS_D1 = 5

# ATR SL/TP fixed per plan (one set for all symbols — no per-symbol tuning)
SL_ATR = 1.5
TP_ATR = 3.0
HOLD_MAX_H1 = 5 * 24       # 5 trading days
HOLD_MAX_H4 = 5 * 6
HOLD_MAX_D1 = 5


def load_bars(symbol: str, tf: str) -> pd.DataFrame | None:
    """Load parquet. Returns tz-naive sorted DataFrame or None."""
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


def load_cot(symbol: str) -> pd.DataFrame | None:
    path = COT_DIR / f"{symbol}_cot.parquet"
    if not path.exists():
        return None
    cot = pd.read_parquet(path)
    cot = cot.sort_values("report_date").reset_index(drop=True)
    return cot


def cot_signal_daily(cot: pd.DataFrame, z_col: str = "comm_net_z52",
                     long_thresh: float = Z_LONG_THRESHOLD,
                     short_thresh: float = Z_SHORT_THRESHOLD,
                     lag_days: int = COT_LAG_DAYS) -> pd.Series:
    """Map COT weekly reports to a daily signal series.

    Contrarian interpretation:
      commercials heavily LONG (z >= +1.5) = smart money positioned long,
      speculators positioned short → take LONG (agree with commercials).
      z <= -1.5 → take SHORT.

    Apply lag_days to respect release delay (Tuesday snapshot released Friday).
    """
    if cot.empty or z_col not in cot.columns:
        return pd.Series(dtype=int)
    z = pd.Series(cot[z_col].values, index=pd.to_datetime(cot["report_date"]))
    # Map to daily index, forward-fill within the lag window
    daily_idx = pd.date_range(z.index.min(), z.index.max() + pd.Timedelta(days=14), freq="D")
    z_daily = z.reindex(daily_idx).ffill(limit=14)  # forward-fill max 2 weeks
    # Lag: shift index forward so the signal at date T reflects COT from T-lag
    z_lagged = z_daily.shift(lag_days)
    signal = pd.Series(0, index=z_lagged.index, dtype=int)
    signal[z_lagged >= short_thresh] = 1   # commercial long extreme → go LONG with them
    signal[z_lagged <= long_thresh] = -1   # commercial short extreme → go SHORT
    return signal


def align_signal_to_bars(signal_daily: pd.Series, bars: pd.DataFrame) -> pd.Series:
    """Map daily signal to bar-level series. Fills forward within the day."""
    if signal_daily.empty:
        return pd.Series(0, index=bars.index, dtype=int)
    bar_dates = pd.DatetimeIndex(bars.index.date)
    sig_by_date = pd.Series(signal_daily.values, index=pd.DatetimeIndex(signal_daily.index.date))
    sig_by_date = sig_by_date[~sig_by_date.index.duplicated(keep="last")]
    aligned = sig_by_date.reindex(bar_dates).fillna(0).astype(int).values
    return pd.Series(aligned, index=bars.index, dtype=int)


def precheck_spearman(symbol: str) -> dict:
    """Cheap pre-check: is there ANY rank-correlation between commercial_net_z
    (lagged) and forward 5d returns? Use daily bars to simplify alignment."""
    # Try D1 first, fall back to H4 resample
    bars = load_bars(symbol, "D1")
    horizon = FWD_HORIZON_BARS_D1
    tf = "D1"
    if bars is None:
        bars = load_bars(symbol, "H4")
        if bars is None:
            bars = load_bars(symbol, "H1")
            horizon = FWD_HORIZON_BARS_H1
            tf = "H1"
        else:
            horizon = FWD_HORIZON_BARS_H4
            tf = "H4"
    if bars is None:
        return {"symbol": symbol, "error": "no bars"}
    cot = load_cot(symbol)
    if cot is None:
        return {"symbol": symbol, "error": "no COT data"}

    # Z-series lagged 3 days, reindex to bar times
    z = pd.Series(cot["comm_net_z52"].values, index=pd.to_datetime(cot["report_date"])).sort_index()
    z = z.shift(COT_LAG_DAYS, freq="D")
    # Reindex to bar timestamps by forward-fill
    z_bars = z.reindex(bars.index.union(z.index)).sort_index().ffill(limit=14*24).reindex(bars.index)

    fwd = forward_returns(bars["close"], horizon)
    rho, n = spearman_rho(z_bars, fwd)

    # Also z156 variant
    z156 = pd.Series(cot["comm_net_z156"].values, index=pd.to_datetime(cot["report_date"])).sort_index()
    z156 = z156.shift(COT_LAG_DAYS, freq="D")
    z156_bars = z156.reindex(bars.index.union(z156.index)).sort_index().ffill(limit=14*24).reindex(bars.index)
    rho156, n156 = spearman_rho(z156_bars, fwd)

    return {
        "symbol": symbol,
        "tf": tf,
        "horizon_bars": horizon,
        "rho_z52": round(rho, 4),
        "n_z52": n,
        "rho_z156": round(rho156, 4),
        "n_z156": n156,
    }


def run_variant_weekly(symbol: str, bars: pd.DataFrame, signal: pd.Series,
                        tf: str, hold: int) -> dict:
    pooled, entries, folds = k_fold_signal_backtest(
        bars, signal, symbol, sl_atr=SL_ATR, tp_atr=TP_ATR,
        hold_max_bars=hold,
    )
    boot = bootstrap_pf(pooled)
    # Save intermediate pnls
    out = Path(f"data/h1_cot_{symbol}_weekly_{tf}.json")
    out.write_text(json.dumps({
        "pnls": pooled,
        "entries": [str(t) for t in entries],
        "folds": folds,
        **boot,
    }, default=str, indent=1), encoding="utf-8")
    return {"symbol": symbol, "variant": "weekly", "tf": tf, "folds": folds, **boot,
            "pass": boot["n"] >= 30 and boot["p5"] >= 1.0}


def run_variant_h1_pullback(symbol: str, bars_h1: pd.DataFrame, signal_h1: pd.Series) -> dict:
    """H1 pullback: use COT z-filter as direction gate, fire only on RSI<30 (long) or >70 (short)."""
    closes = bars_h1["close"]
    # Wilder RSI 14
    delta = closes.diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi = 100 - 100/(1 + rs)
    mod = pd.Series(0, index=bars_h1.index, dtype=int)
    mod[(signal_h1 > 0) & (rsi < 30)] = 1
    mod[(signal_h1 < 0) & (rsi > 70)] = -1
    pooled, entries, folds = k_fold_signal_backtest(
        bars_h1, mod, symbol, sl_atr=SL_ATR, tp_atr=TP_ATR, hold_max_bars=HOLD_MAX_H1,
    )
    boot = bootstrap_pf(pooled)
    out = Path(f"data/h1_cot_{symbol}_h1pull.json")
    out.write_text(json.dumps({
        "pnls": pooled, "entries": [str(t) for t in entries], "folds": folds, **boot,
    }, default=str, indent=1), encoding="utf-8")
    return {"symbol": symbol, "variant": "h1_pullback", "tf": "H1", "folds": folds, **boot,
            "pass": boot["n"] >= 30 and boot["p5"] >= 1.0}


def run_variant_h4_trend(symbol: str, bars_h4: pd.DataFrame, signal_h4: pd.Series) -> dict:
    """H4 trend: COT z-filter + H4 close > EMA20 for long (with the trend)."""
    ema = bars_h4["close"].ewm(span=20, adjust=False).mean()
    mod = pd.Series(0, index=bars_h4.index, dtype=int)
    mod[(signal_h4 > 0) & (bars_h4["close"] > ema)] = 1
    mod[(signal_h4 < 0) & (bars_h4["close"] < ema)] = -1
    pooled, entries, folds = k_fold_signal_backtest(
        bars_h4, mod, symbol, sl_atr=SL_ATR, tp_atr=TP_ATR, hold_max_bars=HOLD_MAX_H4,
    )
    boot = bootstrap_pf(pooled)
    out = Path(f"data/h1_cot_{symbol}_h4trend.json")
    out.write_text(json.dumps({
        "pnls": pooled, "entries": [str(t) for t in entries], "folds": folds, **boot,
    }, default=str, indent=1), encoding="utf-8")
    return {"symbol": symbol, "variant": "h4_trend", "tf": "H4", "folds": folds, **boot,
            "pass": boot["n"] >= 30 and boot["p5"] >= 1.0}


def main() -> int:
    # Step 1: pre-check
    print("=" * 80, flush=True)
    print("H1 COT pre-check: Spearman rho(commercial_net_z[lag=3d], forward 5d return)", flush=True)
    print("=" * 80, flush=True)
    prechecks = []
    for sym in SYMBOLS:
        p = precheck_spearman(sym)
        prechecks.append(p)
        if "error" in p:
            print(f"  {sym}: SKIP ({p['error']})", flush=True)
        else:
            print(f"  {sym:7s} [{p['tf']}]  rho_z52={p['rho_z52']:+.4f} (n={p['n_z52']})   "
                  f"rho_z156={p['rho_z156']:+.4f} (n={p['n_z156']})", flush=True)

    max_abs_rho = max(
        (abs(p.get("rho_z52", 0)) for p in prechecks if "rho_z52" in p), default=0
    )
    max_abs_rho156 = max(
        (abs(p.get("rho_z156", 0)) for p in prechecks if "rho_z156" in p), default=0
    )
    print(f"\nMax |rho_z52|  = {max_abs_rho:.4f}", flush=True)
    print(f"Max |rho_z156| = {max_abs_rho156:.4f}", flush=True)

    # Pre-check kill: if ALL symbols have |rho| < 0.02, skip execution entirely
    if max_abs_rho < 0.02 and max_abs_rho156 < 0.02:
        print("\nKILL: no symbol shows rank-correlation above 0.02. Skipping execution.", flush=True)
        # still save prechecks and write kill report
        payload = {"prechecks": prechecks, "variants": [], "verdict": "KILL_precheck"}
        OUT_JSON.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
        return 0

    # Step 2: execution — run variants for symbols with non-trivial rho
    # Process all symbols where pre-check didn't error, since weak rho at daily
    # horizon might still produce execution edge with filters.
    print("\n" + "=" * 80, flush=True)
    print("H1 COT execution: 3 variants per symbol", flush=True)
    print("=" * 80, flush=True)
    results = []
    for sym in SYMBOLS:
        cot = load_cot(sym)
        if cot is None:
            continue
        sig_daily = cot_signal_daily(cot, "comm_net_z52")
        if sig_daily.empty:
            print(f"  {sym}: no signal", flush=True)
            continue
        nonzero = int((sig_daily != 0).sum())
        print(f"\n  {sym}: daily z52-signal days nonzero={nonzero}", flush=True)

        # Variant weekly on D1 (if D1 exists)
        d1 = load_bars(sym, "D1")
        if d1 is not None:
            sig_d1 = align_signal_to_bars(sig_daily, d1)
            if (sig_d1 != 0).sum() >= 10:
                r = run_variant_weekly(sym, d1, sig_d1, "D1", HOLD_MAX_D1)
                results.append(r)
                flag = "PASS" if r["pass"] else "FAIL"
                print(f"    [{flag}] weekly D1: n={r['n']} PF={r['pf']} floor={r['p5']}", flush=True)

        # Variant H1 pullback
        h1 = load_bars(sym, "H1")
        if h1 is not None:
            sig_h1 = align_signal_to_bars(sig_daily, h1)
            if (sig_h1 != 0).sum() >= 100:
                r = run_variant_h1_pullback(sym, h1, sig_h1)
                results.append(r)
                flag = "PASS" if r["pass"] else "FAIL"
                print(f"    [{flag}] h1pull:    n={r['n']} PF={r['pf']} floor={r['p5']}", flush=True)

        # Variant H4 trend
        h4 = load_bars(sym, "H4")
        if h4 is not None:
            sig_h4 = align_signal_to_bars(sig_daily, h4)
            if (sig_h4 != 0).sum() >= 50:
                r = run_variant_h4_trend(sym, h4, sig_h4)
                results.append(r)
                flag = "PASS" if r["pass"] else "FAIL"
                print(f"    [{flag}] h4trend:   n={r['n']} PF={r['pf']} floor={r['p5']}", flush=True)

    passes = [r for r in results if r["pass"]]
    payload = {
        "prechecks": prechecks,
        "variants": results,
        "passes": passes,
        "verdict": "SURVIVORS" if passes else "KILL_execution",
    }
    OUT_JSON.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    print(f"\nSaved {len(results)} variant results to {OUT_JSON}", flush=True)
    print(f"Survivors: {len(passes)}", flush=True)
    for p in passes:
        print(f"  - {p['symbol']} {p['variant']}: n={p['n']} floor={p['p5']}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
