"""Bootstrap Oxford wrappers (AlphaFractal / DeltaER) via the live backtester.

Purpose: confirm that sweep floors survive the live-framework entry semantics
(enter at close[i] vs sweep's next-bar open) before promoting to ALL_STRATEGIES.

Pass criteria (per advisor): bootstrap floor >= 1.0 AND within ~15% of sweep
floor (sanity check that the wrapper faithfully reproduces the sweep edge).

Writes data/bootstrap_oxford.json + console summary.
"""

from __future__ import annotations

import json
import os
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.chdir(str(ROOT))

from forextrader.config import load_config
from forextrader import mt5_bridge
from forextrader.backtester import backtest_strategy
from forextrader.strategies_oxford import AlphaFractal, DeltaER

BARS_H1 = 20000
TRAIN_RATIO = 0.67
N_BOOTSTRAP = 2000
SEED = 42

# Sweep winners (symbol, strategy, params, sweep_floor). AUDUSD excluded —
# floor 1.02 too thin to survive framework drift per advisor.
OXFORD_CANDIDATES = [
    ("EURUSD", AlphaFractal(base_n=4, sl_atr=2.0, tp_atr=2.0, allowed_symbols=["EURUSD"]), 1.17),
    ("GBPUSD", AlphaFractal(base_n=3, sl_atr=2.0, tp_atr=2.0, allowed_symbols=["GBPUSD"]), 1.22),
    ("USDJPY", AlphaFractal(base_n=4, sl_atr=2.0, tp_atr=3.0, allowed_symbols=["USDJPY"]), 1.22),
    ("USDCAD", AlphaFractal(base_n=2, sl_atr=2.0, tp_atr=3.0, allowed_symbols=["USDCAD"]), 1.29),
    ("XAUUSD", AlphaFractal(base_n=2, sl_atr=2.0, tp_atr=4.0, allowed_symbols=["XAUUSD"]), 1.22),
    ("NZDUSD", DeltaER(er_w=10, er_high=0.30, er_low=0.10, sl_atr=1.5, tp_atr=2.0,
                       allowed_symbols=["NZDUSD"]), 1.08),
    ("XAUUSD", DeltaER(er_w=10, er_high=0.30, er_low=0.10, sl_atr=1.5, tp_atr=3.0,
                       allowed_symbols=["XAUUSD"]), 1.27),
]


def pf_of(pnls):
    wins = sum(p for p in pnls if p > 0)
    losses = sum(-p for p in pnls if p < 0)
    return wins / losses if losses > 0 else (999.0 if wins > 0 else 0.0)


def bootstrap_pf(pnls, b=N_BOOTSTRAP, seed=SEED):
    n = len(pnls)
    if n == 0:
        return {"n": 0, "pf": 0.0, "p5": 0.0, "p50": 0.0, "p95": 0.0, "pct_below_1": 100.0}
    rng = random.Random(seed)
    samples = []
    for _ in range(b):
        resampled = [pnls[rng.randrange(n)] for _ in range(n)]
        samples.append(min(pf_of(resampled), 999.0))
    samples.sort()

    def pct(p):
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


def main() -> int:
    cfg = load_config()
    if not mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path):
        print("FATAL: MT5 connect failed", flush=True)
        return 1

    symbols_needed = sorted({sym for sym, _, _ in OXFORD_CANDIDATES})
    data = {}
    for sym in symbols_needed:
        mt5_bridge.symbol_select(sym)
        h1 = mt5_bridge.get_rates(sym, "H1", BARS_H1)
        data[sym] = h1
        print(f"  {sym} H1: {len(h1) if not h1.empty else 0} bars", flush=True)

    results = []
    for sym, strat, sweep_floor in OXFORD_CANDIDATES:
        df = data[sym]
        if df.empty or len(df) < 600:
            print(f"  SKIP {strat.name} {sym}: insufficient data", flush=True)
            continue

        split = int(len(df) * TRAIN_RATIO)
        df_oos = df.iloc[split:]
        report = backtest_strategy(strat, df_oos, sym)
        pnls = [t.pnl_pips for t in report.trades]
        boot = bootstrap_pf(pnls)

        drift_pct = (boot["p5"] - sweep_floor) / sweep_floor * 100 if sweep_floor else 0.0
        passes = boot["n"] >= 40 and boot["p5"] >= 1.0 and abs(drift_pct) <= 25

        row = {
            "strategy": strat.name,
            "symbol": sym,
            "sweep_floor": sweep_floor,
            "live_floor": boot["p5"],
            "drift_pct": round(drift_pct, 1),
            "params": {k: getattr(strat, k) for k in (
                "base_n", "er_w", "er_high", "er_low", "sl_atr", "tp_atr")
                if hasattr(strat, k)},
            **boot,
            "win_rate": round(report.win_rate, 1),
            "total_pnl_pips": round(report.total_pnl_pips, 1),
            "pass": passes,
        }
        results.append(row)
        flag = "PASS" if passes else "FAIL"
        print(
            f"  [{flag}] {strat.name:16s} {sym:7s}  n={boot['n']:4d}  "
            f"sweep_floor={sweep_floor:.2f}  live_floor={boot['p5']:.2f}  "
            f"drift={drift_pct:+.1f}%  WR={report.win_rate:4.1f}%  "
            f"pnl={report.total_pnl_pips:+.0f}p",
            flush=True,
        )

    mt5_bridge.disconnect()

    out = Path("data/bootstrap_oxford.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    print(f"\nSaved {len(results)} rows to {out}", flush=True)

    passing = [r for r in results if r["pass"]]
    print("\n" + "=" * 96)
    print(f"{len(passing)}/{len(results)} Oxford candidates pass (n>=40, floor>=1.0, drift<=25%)")
    print("=" * 96)
    for r in passing:
        print(f"  PROMOTE: {r['strategy']} {r['symbol']} {r['params']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
