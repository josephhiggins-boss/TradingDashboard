"""Bootstrap candidate strategies (src/forextrader/candidates.py).

Mirrors scripts/bootstrap_pf.py but points at CANDIDATE_STRATEGIES instead
of ALL_STRATEGIES. Writes data/bootstrap_candidates.json + console summary.

Pass criteria (recommended for promotion):
    n >= 40        -- enough OOS trades for the PF floor to mean anything
    p5  >= 1.00    -- the 5th percentile bootstrap PF clears 1.0
    pct_below_1 <= 15%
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
from forextrader.candidates import CANDIDATE_STRATEGIES
from forextrader.strategies import MTFPullback

BARS_H4 = 5000
BARS_H1 = 20000
TRAIN_RATIO = 0.67
N_BOOTSTRAP = 2000
SEED = 42

SKIP_SYMBOLS = {"BTCUSD", "ETHUSD", "SOLUSD"}


def pf_of(pnls: list[float]) -> float:
    wins = sum(p for p in pnls if p > 0)
    losses = sum(-p for p in pnls if p < 0)
    if losses <= 0:
        return float("inf") if wins > 0 else 0.0
    return wins / losses


def bootstrap_pf(pnls: list[float], b: int = N_BOOTSTRAP, seed: int = SEED) -> dict:
    n = len(pnls)
    if n == 0:
        return {"n": 0, "pf_point": 0.0, "p5": 0.0, "p50": 0.0, "p95": 0.0, "pct_below_1": 100.0}
    rng = random.Random(seed)
    samples = []
    for _ in range(b):
        resampled = [pnls[rng.randrange(n)] for _ in range(n)]
        pf = pf_of(resampled)
        if pf == float("inf"):
            pf = 999.0
        samples.append(pf)
    samples.sort()

    def pct(p: float) -> float:
        k = max(0, min(b - 1, int(round(p / 100 * (b - 1)))))
        return samples[k]

    below_1 = sum(1 for s in samples if s < 1.0) / b * 100
    return {
        "n": n,
        "pf_point": round(pf_of(pnls), 2),
        "p5": round(pct(5), 2),
        "p50": round(pct(50), 2),
        "p95": round(pct(95), 2),
        "pct_below_1": round(below_1, 1),
    }


def get_tf(strat) -> str:
    return getattr(strat, "timeframe", "H4")


def main() -> int:
    cfg = load_config()
    if not mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path):
        print("FATAL: MT5 connect failed", flush=True)
        return 1

    targets = []
    for strat in CANDIDATE_STRATEGIES:
        syms = [s for s in (strat.allowed_symbols or []) if s not in SKIP_SYMBOLS]
        for sym in syms:
            targets.append((strat, sym))

    print(f"Bootstrapping {len(targets)} candidate strategy/symbol pairs...", flush=True)

    all_syms = sorted({s for _, s in targets})
    data_cache: dict[str, dict[str, object]] = {}
    for sym in all_syms:
        mt5_bridge.symbol_select(sym)
        h4 = mt5_bridge.get_rates(sym, "H4", BARS_H4)
        h1 = mt5_bridge.get_rates(sym, "H1", BARS_H1)
        data_cache[sym] = {"h4": h4, "h1": h1}
        print(
            f"  {sym}: H4={len(h4) if not h4.empty else 0}, H1={len(h1) if not h1.empty else 0}",
            flush=True,
        )

    results = []
    for strat, sym in targets:
        tf = get_tf(strat)
        cache = data_cache[sym]
        df = cache["h4"] if tf == "H4" else cache["h1"]
        h4_arg = cache["h4"] if isinstance(strat, MTFPullback) else None

        if df.empty or len(df) < 400:
            print(f"  SKIP {strat.name} {sym} {tf}: insufficient data", flush=True)
            continue

        split = int(len(df) * TRAIN_RATIO)
        df_oos = df.iloc[split:]
        h4_oos = None
        if h4_arg is not None:
            h4_split = int(len(h4_arg) * TRAIN_RATIO)
            h4_oos = h4_arg.iloc[h4_split:]

        try:
            report = backtest_strategy(strat, df_oos, sym, h4_df=h4_oos)
        except Exception as e:
            print(f"  ERROR {strat.name} {sym} {tf}: {e}", flush=True)
            continue

        pnls = [t.pnl_pips for t in report.trades]
        boot = bootstrap_pf(pnls)

        row = {
            "strategy": strat.name,
            "symbol": sym,
            "timeframe": tf,
            "oos_period": f"{df_oos.index[0].date()} -> {df_oos.index[-1].date()}",
            "sl_atr": getattr(strat, "sl_atr", None),
            "tp_atr": getattr(strat, "tp_atr", None),
            "oversold": getattr(strat, "oversold", None),
            "overbought": getattr(strat, "overbought", None),
            "fast": getattr(strat, "fast", None),
            "slow": getattr(strat, "slow", None),
            "rsi_low": getattr(strat, "rsi_low", None),
            "rsi_high": getattr(strat, "rsi_high", None),
            "pullback_atr_dist": getattr(strat, "pullback_atr_dist", None),
            **boot,
            "win_rate": round(report.win_rate, 1),
            "total_pnl_pips": round(report.total_pnl_pips, 1),
        }
        results.append(row)
        print(
            f"  {strat.name:22s} {sym:7s} {tf:3s} n={boot['n']:3d} "
            f"PF={boot['pf_point']:5.2f}  90%CI[{boot['p5']:.2f},{boot['p95']:.2f}]  "
            f"P(<1)={boot['pct_below_1']:.0f}%  WR={report.win_rate:.0f}%",
            flush=True,
        )

    mt5_bridge.disconnect()

    out = Path("data/bootstrap_candidates.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    print(f"\nSaved {len(results)} rows to {out}", flush=True)

    print("\n" + "=" * 96)
    print("RANKED BY 5% LOWER BOUND (n >= 40 in bold)")
    print("=" * 96)
    ranked = sorted(results, key=lambda r: (r["p5"], r["n"]), reverse=True)
    for r in ranked:
        passes_n = r["n"] >= 40
        passes_floor = r["p5"] >= 1.0
        flag = "  [PASS]" if (passes_n and passes_floor) else ""
        if not passes_n:
            flag += "  (n<40)"
        if not passes_floor:
            flag += "  (floor<1.0)"
        desc = (
            f"{r['strategy']:22s} {r['symbol']:7s} {r['timeframe']:3s}  "
            f"point={r['pf_point']:5.2f}  floor={r['p5']:5.2f}  n={r['n']:3d}  "
            f"WR={r['win_rate']:4.1f}%  P(<1)={r['pct_below_1']:5.1f}%"
        )
        print(f"  {desc}{flag}")

    passing = [r for r in results if r["n"] >= 40 and r["p5"] >= 1.0]
    print(f"\n{len(passing)}/{len(results)} candidates pass (n>=40, floor>=1.0)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
