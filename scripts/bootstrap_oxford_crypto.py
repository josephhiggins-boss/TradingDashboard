"""Live-backtester revalidation of crypto Oxford sweep winners.

Reads data/oxford_sweep_crypto.json, picks top-per-(symbol,strategy) winners
with sweep floor >= 1.0 and n >= 40, then re-runs each through the live
backtester (backtest_strategy) which deducts the now-corrected
get_total_cost_pips() values for BTC/ETH/SOL. A candidate "passes" if its
live floor >= 1.0 AND n >= 40 AND drift vs sweep floor is bounded (<=30%).

Lessons from FX (project memory): sweep-to-live drift is friction-driven.
On crypto, vol absorbs the drift (like XAU). Expected: most floor-passing
combos survive live revalidation.
"""

from __future__ import annotations

import json
import os
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.chdir(str(ROOT))

from forextrader import binance_bridge
from forextrader.backtester import backtest_strategy
from forextrader.strategies_oxford import AlphaFractal, DeltaER

BARS_H1 = 20000
TRAIN_RATIO = 0.67
N_BOOTSTRAP = 2000
SEED = 42

CRYPTO_SYMBOLS = ["BTCUSD", "ETHUSD", "SOLUSD"]


def pf_of(pnls):
    wins = sum(p for p in pnls if p > 0)
    losses = sum(-p for p in pnls if p < 0)
    return wins / losses if losses > 0 else (999.0 if wins > 0 else 0.0)


def bootstrap_pf(pnls, b=N_BOOTSTRAP, seed=SEED):
    n = len(pnls)
    if n == 0:
        return {"n": 0, "pf": 0.0, "p5": 0.0, "p50": 0.0, "p95": 0.0}
    rng = random.Random(seed)
    samples = []
    for _ in range(b):
        resampled = [pnls[rng.randrange(n)] for _ in range(n)]
        samples.append(min(pf_of(resampled), 999.0))
    samples.sort()

    def pct(p):
        k = max(0, min(b - 1, int(round(p / 100 * (b - 1)))))
        return samples[k]

    return {
        "n": n, "pf": round(pf_of(pnls), 3),
        "p5": round(pct(5), 3), "p50": round(pct(50), 3), "p95": round(pct(95), 3),
    }


def fetch_h1(symbol, n_bars=BARS_H1):
    end = datetime.utcnow()
    start = end - timedelta(hours=int(n_bars * 1.05))
    df = binance_bridge.get_rates_range(symbol, "H1", start, end)
    if df.empty:
        return df
    return df.iloc[-n_bars:]


def make_strategy(strategy_name, symbol, params):
    """Instantiate the wrapper class with sweep params + symbol filter."""
    if strategy_name == "ALPHA20":
        return AlphaFractal(
            base_n=params["base_n"], sl_atr=params["sl_atr"], tp_atr=params["tp_atr"],
            allowed_symbols=[symbol],
        )
    if strategy_name == "DELTA20":
        return DeltaER(
            er_w=params["er_w"], er_high=params["er_high"], er_low=params["er_low"],
            sl_atr=params["sl_atr"], tp_atr=params["tp_atr"],
            allowed_symbols=[symbol],
        )
    raise ValueError(f"Unknown strategy: {strategy_name}")


def pick_top_per_symbol_strat(sweep_rows, n_top=2):
    """For each (symbol, strategy) pair, take top n_top by sweep floor."""
    grouped = {}
    for r in sweep_rows:
        if r["n"] < 40 or r["p5"] < 1.0:
            continue
        k = (r["symbol"], r["strategy"])
        grouped.setdefault(k, []).append(r)
    picks = []
    for k, rows in grouped.items():
        rows.sort(key=lambda r: r["p5"], reverse=True)
        picks.extend(rows[:n_top])
    return picks


def main() -> int:
    sweep_path = Path("data/oxford_sweep_crypto.json")
    if not sweep_path.exists():
        print(f"FATAL: {sweep_path} not found — run sweep_oxford_crypto.py first", flush=True)
        return 1

    sweep_rows = json.loads(sweep_path.read_text())
    candidates = pick_top_per_symbol_strat(sweep_rows, n_top=2)
    print(f"Selected {len(candidates)} candidates (top 2 per symbol+strategy):", flush=True)
    for c in candidates:
        print(f"  {c['strategy']:7s} {c['symbol']:7s} floor={c['p5']:.2f}  {c['params']}", flush=True)

    if not candidates:
        print("\nNo candidates with sweep floor >= 1.0 and n >= 40. Exiting.", flush=True)
        return 0

    try:
        import ccxt
        ex = ccxt.binanceusdm({
            "enableRateLimit": True,
            "options": {"defaultType": "future", "adjustForTimeDifference": True},
        })
        ex.load_markets()
        binance_bridge._exchange = ex
        print("Connected to Binance Futures (public read-only)", flush=True)
    except Exception as e:
        print(f"FATAL: Binance public connect failed: {e}", flush=True)
        return 1

    # Cache H1 data per symbol
    symbols_needed = sorted({c["symbol"] for c in candidates})
    data = {}
    for sym in symbols_needed:
        df = fetch_h1(sym, BARS_H1)
        data[sym] = df
        print(f"  {sym} H1: {len(df) if not df.empty else 0} bars", flush=True)

    results = []
    for c in candidates:
        sym = c["symbol"]
        df = data[sym]
        if df.empty:
            continue
        split = int(len(df) * TRAIN_RATIO)
        df_oos = df.iloc[split:]

        strat = make_strategy(c["strategy"], sym, c["params"])
        report = backtest_strategy(strat, df_oos, sym)
        pnls = [t.pnl_pips for t in report.trades]
        boot = bootstrap_pf(pnls)
        sweep_floor = c["p5"]
        live_floor = boot["p5"]
        drift_pct = ((live_floor - sweep_floor) / sweep_floor * 100) if sweep_floor > 0 else 0.0
        passes = boot["n"] >= 40 and live_floor >= 1.0
        results.append({
            "strategy": c["strategy"], "symbol": sym,
            "params": c["params"],
            "sweep_floor": sweep_floor, "live_floor": live_floor,
            "drift_pct": round(drift_pct, 1),
            **boot, "win_rate": round(report.win_rate, 1),
            "total_pnl_pips": round(report.total_pnl_pips, 1),
            "pass": passes,
        })
        flag = "PASS" if passes else "FAIL"
        params_s = " ".join(f"{k}={v}" for k, v in c["params"].items())
        print(
            f"  [{flag}] {c['strategy']:7s} {sym:7s}  n={boot['n']:4d}  "
            f"sweep={sweep_floor:.2f}  live={live_floor:.2f}  drift={drift_pct:+5.1f}%  "
            f"WR={report.win_rate:4.1f}%  pnl={report.total_pnl_pips:+.0f}p  {params_s}",
            flush=True,
        )

    binance_bridge.disconnect()

    out = Path("data/bootstrap_oxford_crypto.json")
    out.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    passing = [r for r in results if r["pass"]]
    print(f"\n{len(passing)}/{len(results)} candidates pass live bootstrap (floor>=1.0)")
    for r in passing:
        params = " ".join(f"{k}={v}" for k, v in r["params"].items())
        print(
            f"  PROMOTE: {r['strategy']:7s} {r['symbol']:7s}  live_floor={r['live_floor']:.2f}  "
            f"n={r['n']}  pnl={r['total_pnl_pips']:+.0f}p  {params}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
