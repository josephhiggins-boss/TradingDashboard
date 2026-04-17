"""Sweep ALPHA20 + DELTA20 params on all FX / XAUUSD symbols.

Writes data/oxford_sweep.json with all combos, and prints ranked top-10
(by p5 floor, filtered to n>=40) per symbol+strategy.
"""

from __future__ import annotations

import json
import os
import random
import sys
from itertools import product
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.chdir(str(ROOT))

from forextrader.config import load_config
from forextrader import mt5_bridge
from forextrader.instruments import get_pip_size, get_total_cost_pips
from forextrader.oxford_signals import (
    add_base_indicators,
    compute_alpha20_signals,
    compute_delta20_signals,
    run_oxford_backtest,
)

BARS_H1 = 20000
TRAIN_RATIO = 0.67
N_BOOTSTRAP = 2000
SEED = 42

# Symbols to sweep. Crypto is routed through Binance in live trading, but we
# can still fetch Binance bars here. For this first pass: FX + XAUUSD only.
FX_SYMBOLS = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "NZDUSD", "USDCAD", "XAUUSD"]

# Param grids (kept compact to respect compute budget: ~27 combos per strategy)
ALPHA_GRID = {
    "base_n":  [2, 3, 4],
    "sl_atr":  [1.0, 1.5, 2.0],
    "tp_atr":  [2.0, 3.0, 4.0],
}

DELTA_GRID = {
    "er_w":    [10, 14, 20],
    "er_high": [0.30, 0.40],
    "er_low":  [0.10, 0.20],
    "sl_atr":  [1.0, 1.5],
    "tp_atr":  [2.0, 3.0],
}


def pf_of(pnls: list[float]) -> float:
    wins = sum(p for p in pnls if p > 0)
    losses = sum(-p for p in pnls if p < 0)
    return wins / losses if losses > 0 else (999.0 if wins > 0 else 0.0)


def bootstrap_pf(pnls: list[float], b: int = N_BOOTSTRAP, seed: int = SEED) -> dict:
    n = len(pnls)
    if n == 0:
        return {"n": 0, "pf": 0.0, "p5": 0.0, "p50": 0.0, "p95": 0.0, "pct_below_1": 100.0}
    rng = random.Random(seed)
    samples = []
    for _ in range(b):
        resampled = [pnls[rng.randrange(n)] for _ in range(n)]
        pf = pf_of(resampled)
        samples.append(min(pf, 999.0))
    samples.sort()

    def pct(p: float) -> float:
        k = max(0, min(b - 1, int(round(p / 100 * (b - 1)))))
        return samples[k]

    below_1 = sum(1 for s in samples if s < 1.0) / b * 100
    return {
        "n": n,
        "pf": round(pf_of(pnls), 3),
        "p5": round(pct(5), 3),
        "p50": round(pct(50), 3),
        "p95": round(pct(95), 3),
        "pct_below_1": round(below_1, 1),
    }


def sweep_alpha(df, symbol, pip):
    rows = []
    cost = get_total_cost_pips(symbol)
    combos = list(product(ALPHA_GRID["base_n"], ALPHA_GRID["sl_atr"], ALPHA_GRID["tp_atr"]))
    for base_n, sl, tp in combos:
        sig_df = compute_alpha20_signals(df, base_n=base_n)
        trades = run_oxford_backtest(sig_df, "alpha_signal", sl, tp, train_ratio=TRAIN_RATIO)
        pnls_price = [t["pnl"] for t in trades]
        pnls_pips = [(p / pip) - cost for p in pnls_price]
        boot = bootstrap_pf(pnls_pips)
        wins = sum(1 for p in pnls_pips if p > 0)
        wr = (wins / len(pnls_pips) * 100) if pnls_pips else 0.0
        rows.append({
            "strategy": "ALPHA20",
            "symbol": symbol,
            "params": {"base_n": base_n, "sl_atr": sl, "tp_atr": tp},
            "total_pips": round(sum(pnls_pips), 1),
            "win_rate": round(wr, 1),
            **boot,
        })
    return rows


def sweep_delta(df, symbol, pip):
    rows = []
    cost = get_total_cost_pips(symbol)
    combos = list(product(
        DELTA_GRID["er_w"], DELTA_GRID["er_high"], DELTA_GRID["er_low"],
        DELTA_GRID["sl_atr"], DELTA_GRID["tp_atr"],
    ))
    for er_w, er_hi, er_lo, sl, tp in combos:
        if er_lo >= er_hi:
            continue
        sig_df = compute_delta20_signals(df, er_w=er_w, er_high=er_hi, er_low=er_lo)
        trades = run_oxford_backtest(sig_df, "delta_signal", sl, tp, train_ratio=TRAIN_RATIO)
        pnls_price = [t["pnl"] for t in trades]
        pnls_pips = [(p / pip) - cost for p in pnls_price]
        boot = bootstrap_pf(pnls_pips)
        wins = sum(1 for p in pnls_pips if p > 0)
        wr = (wins / len(pnls_pips) * 100) if pnls_pips else 0.0
        rows.append({
            "strategy": "DELTA20",
            "symbol": symbol,
            "params": {"er_w": er_w, "er_high": er_hi, "er_low": er_lo, "sl_atr": sl, "tp_atr": tp},
            "total_pips": round(sum(pnls_pips), 1),
            "win_rate": round(wr, 1),
            **boot,
        })
    return rows


def main() -> int:
    cfg = load_config()
    if not mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path):
        print("FATAL: MT5 connect failed", flush=True)
        return 1

    all_rows = []
    for symbol in FX_SYMBOLS:
        mt5_bridge.symbol_select(symbol)
        df = mt5_bridge.get_rates(symbol, "H1", BARS_H1)
        if df.empty or len(df) < 600:
            print(f"SKIP {symbol}: insufficient H1 data ({len(df)} bars)", flush=True)
            continue
        pip = get_pip_size(symbol)
        base = add_base_indicators(df)
        print(f"\n=== {symbol} ({len(base)} bars after indicators, pip={pip}) ===", flush=True)

        alpha_rows = sweep_alpha(base, symbol, pip)
        delta_rows = sweep_delta(base, symbol, pip)
        all_rows.extend(alpha_rows)
        all_rows.extend(delta_rows)

        combined = alpha_rows + delta_rows
        top = sorted(combined, key=lambda r: (r["p5"], r["n"]), reverse=True)[:5]
        print(f"  Top 5 {symbol} by floor:")
        for r in top:
            params = " ".join(f"{k}={v}" for k, v in r["params"].items())
            print(
                f"    {r['strategy']:7s} n={r['n']:4d} PF={r['pf']:5.2f} floor={r['p5']:5.2f} "
                f"WR={r['win_rate']:4.1f}% P(<1)={r['pct_below_1']:4.1f}%  {params}",
                flush=True,
            )

    mt5_bridge.disconnect()

    out = Path("data/oxford_sweep.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(all_rows, indent=2, default=str), encoding="utf-8")
    print(f"\nSaved {len(all_rows)} rows to {out}", flush=True)

    print("\n" + "=" * 100)
    print("PASSING COMBOS (n >= 40 AND p5 >= 1.0), ranked by floor")
    print("=" * 100)
    passing = [r for r in all_rows if r["n"] >= 40 and r["p5"] >= 1.0]
    passing.sort(key=lambda r: r["p5"], reverse=True)
    if not passing:
        print("  (none)")
    for r in passing:
        params = " ".join(f"{k}={v}" for k, v in r["params"].items())
        print(
            f"  {r['strategy']:7s} {r['symbol']:7s} n={r['n']:4d} PF={r['pf']:5.2f} "
            f"floor={r['p5']:5.2f} WR={r['win_rate']:4.1f}%  {params}"
        )
    print(f"\n{len(passing)}/{len(all_rows)} combos pass (n>=40, floor>=1.0)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
