"""
Verify and fix crypto strategies (BTCUSD, ETHUSD via MT5).
SOLUSD runs on Binance — handled separately (data path differs).

Same rules as verify_and_fix.py:
  - IS PF >= 1.2 AND OOS PF >= 1.3
  - Bootstrap CI floor >= 1.0 to be declared verified profitable

Crypto-specific adjustments:
  - session_filter=False (24/7 markets)
  - volatility_filter=True with atr_floor / atr_ceil to avoid extreme moves
  - Wider SL/TP ranges (crypto is more volatile than forex)
"""

import sys, os, json, itertools, math, random
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.chdir(str(ROOT))

from forextrader.config import load_config
from forextrader import mt5_bridge
from forextrader.backtester import backtest_strategy, walk_forward_test
from forextrader.strategies import EMACrossover, RSIMeanReversion, MTFPullback

BARS_H4      = 5000
TRAIN_RATIO  = 0.67
MIN_OOS_PF   = 1.30
MIN_IS_PF    = 1.20
MIN_OOS_T    = 12
MIN_IS_T     = 18
N_BOOTSTRAP  = 2000
FLOOR_TARGET = 1.00
TOP_K        = 8

EMA_GRID = {
    "fast":     [3, 5, 8, 13],
    "slow":     [21, 34, 50],
    "sl_atr":   [1.0, 1.5, 2.0, 2.5, 3.0],
    "tp_atr":   [2.0, 3.0, 4.0, 5.0, 6.0],
    "trailing": [False, True],
}
RSI_GRID = {
    "oversold":   [20, 25, 30],
    "overbought": [70, 75, 80],
    "sl_atr":     [0.5, 0.75, 1.0, 1.5, 2.0],
    "tp_atr":     [1.5, 2.0, 3.0, 4.0, 5.0],
    "trailing":   [False, True],
}

TARGETS = [
    ("BTCUSD", ["RSI", "EMA"]),
    ("ETHUSD", ["EMA", "RSI"]),
]

ATR_PARAMS = {
    "BTCUSD": {"atr_floor": 0.3, "atr_ceil": 3.0},
    "ETHUSD": {"atr_floor": 0.3, "atr_ceil": 3.0},
}


def combos(grid):
    keys = list(grid.keys())
    return [dict(zip(keys, v)) for v in itertools.product(*[grid[k] for k in keys])]

def make_strat(stype, sym, params):
    atr = ATR_PARAMS.get(sym, {})
    if stype == "EMA":
        s = EMACrossover(
            fast=params["fast"], slow=params["slow"],
            sl_atr=params["sl_atr"], tp_atr=params["tp_atr"],
            trailing=params.get("trailing", False),
            session_filter=False, volatility_filter=True,
            **atr,
        )
    else:
        s = RSIMeanReversion(
            oversold=params["oversold"], overbought=params["overbought"],
            sl_atr=params["sl_atr"], tp_atr=params["tp_atr"],
            trailing=params.get("trailing", False),
            session_filter=False, volatility_filter=True,
            **atr,
        )
    s.allowed_symbols = [sym]
    return s

def pf_of(pnls):
    wins   = sum(p for p in pnls if p > 0)
    losses = sum(-p for p in pnls if p < 0)
    return wins / losses if losses > 0 else (999.0 if wins > 0 else 0.0)

def bootstrap(pnls, b=N_BOOTSTRAP, seed=42):
    n = len(pnls)
    if n == 0:
        return {"n": 0, "pf": 0.0, "p5": 0.0, "p50": 0.0, "p95": 0.0, "pct_below_1": 100.0}
    rng = random.Random(seed)
    samples = sorted(min(pf_of([pnls[rng.randrange(n)] for _ in range(n)]), 999.0)
                     for _ in range(b))
    def pct(p): return samples[max(0, min(b-1, int(round(p/100*(b-1)))))]
    return {
        "n": n,
        "pf": round(pf_of(pnls), 3),
        "p5": round(pct(5), 3),
        "p50": round(pct(50), 3),
        "p95": round(pct(95), 3),
        "pct_below_1": round(sum(1 for s in samples if s < 1.0) / b * 100, 1),
    }

def score(oos_pf, is_pf, oos_t):
    div = abs(oos_pf - is_pf) / max(oos_pf, is_pf, 1.0)
    return oos_pf * math.sqrt(oos_t) * (1 - 0.3 * div)


def main():
    cfg = load_config()
    if not mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path):
        print("FATAL: MT5 connect failed", flush=True); sys.exit(1)

    all_syms = [s for s, _ in TARGETS]
    cache = {}
    for sym in all_syms:
        mt5_bridge.symbol_select(sym)
        h4 = mt5_bridge.get_rates(sym, "H4", BARS_H4)
        cache[sym] = h4
        print(f"  {sym}: H4={len(h4) if not h4.empty else 0}", flush=True)

    all_results = []

    for sym, stypes in TARGETS:
        df = cache[sym]
        print(f"\n{'='*60}", flush=True)
        print(f"  {sym}", flush=True)
        print(f"{'='*60}", flush=True)
        sym_best = None

        for stype in stypes:
            grid = {"EMA": EMA_GRID, "RSI": RSI_GRID}[stype]
            cs = combos(grid)
            print(f"\n  {stype} — {len(cs)} combos", flush=True)

            if df.empty or len(df) < 400:
                print("    SKIP: insufficient data", flush=True); continue

            candidates = []
            for params in cs:
                strat = make_strat(stype, sym, params)
                try:
                    wf = walk_forward_test(df, sym, strat, TRAIN_RATIO)
                except Exception:
                    continue
                oos, is_ = wf["out_of_sample"], wf["in_sample"]
                if (oos["trades"] < MIN_OOS_T or oos["profit_factor"] < MIN_OOS_PF or
                        is_["trades"] < MIN_IS_T or is_["profit_factor"] < MIN_IS_PF):
                    continue
                s = score(oos["profit_factor"], is_["profit_factor"], oos["trades"])
                candidates.append((s, params, oos, is_))

            candidates.sort(reverse=True, key=lambda x: x[0])
            print(f"    {len(candidates)} passed IS+OOS guard", flush=True)

            split = int(len(df) * TRAIN_RATIO)
            for s, params, oos, is_ in candidates[:TOP_K]:
                strat = make_strat(stype, sym, params)
                rep   = backtest_strategy(strat, df.iloc[split:], sym)
                pnls  = [t.pnl_pips for t in rep.trades]
                boot  = bootstrap(pnls)
                verified = boot["p5"] >= FLOOR_TARGET
                print(
                    f"    PF={boot['pf']:.2f} floor={boot['p5']:.2f} "
                    f"IS={is_['profit_factor']:.2f} n={boot['n']} "
                    f"{'VERIFIED' if verified else '.'} {params}",
                    flush=True,
                )
                if verified:
                    result = {"symbol": sym, "strategy": stype, "params": params,
                              "oos": oos, "is": is_, "bootstrap": boot,
                              "score": round(s, 2), "oos_period": wf["test_period"]}
                    if sym_best is None or boot["p5"] > sym_best["bootstrap"]["p5"]:
                        sym_best = result

            if sym_best and sym_best["strategy"] == stype:
                print(f"\n  >>> Winner via {stype}", flush=True)
                break

        if sym_best:
            all_results.append(sym_best)
            b = sym_best["bootstrap"]
            print(f"\n  WINNER {sym}: PF={b['pf']:.2f} floor={b['p5']:.2f} n={b['n']}", flush=True)
        else:
            all_results.append({"symbol": sym, "strategy": None, "params": None,
                                 "bootstrap": None, "note": "no robust combo found"})
            print(f"\n  NO ROBUST COMBO for {sym}", flush=True)

    mt5_bridge.disconnect()

    out = Path("data/verify_crypto.json")
    out.write_text(json.dumps(all_results, indent=2, default=str))
    print(f"\nSaved to {out}", flush=True)

    print("\n" + "="*60, flush=True)
    for r in all_results:
        if r["strategy"]:
            b = r["bootstrap"]
            print(f"  {r['strategy']:5s} {r['symbol']:7s} PF={b['pf']:.2f} floor={b['p5']:.2f} n={b['n']}  {r['params']}", flush=True)
        else:
            print(f"  NO EDGE  {r['symbol']}", flush=True)


if __name__ == "__main__":
    main()
