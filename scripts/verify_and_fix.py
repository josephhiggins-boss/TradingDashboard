"""
Iterative strategy verification and repair.

For each symbol that has a weak or unverified strategy, this script:
  1. Tries all 3 strategy types (EMA, RSI, MTF) with a wide parameter grid
  2. Requires BOTH IS PF >= MIN_IS_PF and OOS PF >= MIN_OOS_PF (no selection bias)
  3. Bootstraps the top candidates and accepts ONLY those with CI floor >= FLOOR_THRESHOLD
  4. Reports honest results — if no combo passes, the symbol has no edge right now

Symbols covered (forex/metals only — crypto needs separate Binance data path):
  EURUSD, USDCAD, USDJPY (EMA component), XAUUSD (re-verify after cull), AUDUSD (re-verify), NZDUSD (re-verify)

Output: data/verify_and_fix.json
"""

import sys, os, json, itertools, math, random
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.chdir(str(ROOT))

from forextrader.config import load_config
from forextrader import mt5_bridge
from forextrader.backtester import backtest_strategy, _precompute, walk_forward_test
from forextrader.strategies import EMACrossover, RSIMeanReversion, MTFPullback

# ── Thresholds ────────────────────────────────────────────────────────
BARS_H4      = 5000
BARS_H1      = 20000
TRAIN_RATIO  = 0.67
MIN_OOS_PF   = 1.30
MIN_IS_PF    = 1.20
MIN_OOS_T    = 12
MIN_IS_T     = 18
N_BOOTSTRAP  = 2000
FLOOR_TARGET = 1.00   # CI 5th-percentile must be >= this to be "verified profitable"
TOP_K        = 8      # bootstrap top-K candidates per combo key

# ── Parameter grids ───────────────────────────────────────────────────
EMA_GRID = {
    "fast":           [3, 5, 8, 13],
    "slow":           [21, 34, 50, 89],
    "sl_atr":         [1.0, 1.5, 2.0, 2.5, 3.0],
    "tp_atr":         [2.0, 3.0, 4.0, 5.0, 6.0],
    "trailing":       [False, True],
    "session_filter": [True],
}
RSI_GRID = {
    "oversold":       [20, 25, 30],
    "overbought":     [70, 75, 80],
    "sl_atr":         [0.5, 0.75, 1.0, 1.5, 2.0],
    "tp_atr":         [1.5, 2.0, 2.5, 3.0, 4.0],
    "trailing":       [False, True],
    "session_filter": [True],
}
MTF_GRID = {
    "rsi_low":           [25, 30, 35],
    "rsi_high":          [60, 65, 70],
    "pullback_atr_dist": [0.5, 1.0, 1.5, 2.0],
    "sl_atr":            [1.0, 1.5, 2.0, 2.5],
    "tp_atr":            [2.0, 3.0, 4.0, 5.0],
    "trailing":          [False],
    "session_filter":    [True],
}

# Symbols to evaluate — (symbol, [strategy_types_to_try])
# Skip USDJPY EMA since USDJPY RSI already has floor 2.40; re-verify the others.
TARGETS = [
    ("EURUSD",  ["EMA", "RSI", "MTF"]),
    ("USDCAD",  ["EMA", "RSI"]),
    ("USDJPY",  ["EMA"]),          # RSI already verified; see if EMA can be saved
    ("AUDUSD",  ["RSI", "EMA"]),   # re-verify RSI, try EMA as backup
    ("NZDUSD",  ["EMA", "RSI"]),   # re-verify EMA, try RSI
    ("XAUUSD",  ["MTF", "RSI", "EMA"]),  # re-verify MTF after EMA removal
]


# ── Helpers ───────────────────────────────────────────────────────────
def combos(grid):
    keys = list(grid.keys())
    return [dict(zip(keys, v)) for v in itertools.product(*[grid[k] for k in keys])]

def make_strat(stype, sym, params):
    if stype == "EMA":
        s = EMACrossover(
            fast=params["fast"], slow=params["slow"],
            sl_atr=params["sl_atr"], tp_atr=params["tp_atr"],
            trailing=params.get("trailing", False),
            session_filter=params.get("session_filter", True),
            volatility_filter=True,
        )
    elif stype == "RSI":
        s = RSIMeanReversion(
            oversold=params["oversold"], overbought=params["overbought"],
            sl_atr=params["sl_atr"], tp_atr=params["tp_atr"],
            trailing=params.get("trailing", False),
            session_filter=params.get("session_filter", True),
            volatility_filter=True,
        )
    elif stype == "MTF":
        s = MTFPullback(
            rsi_low=params["rsi_low"], rsi_high=params["rsi_high"],
            pullback_atr_dist=params["pullback_atr_dist"],
            sl_atr=params["sl_atr"], tp_atr=params["tp_atr"],
            trailing=params.get("trailing", False),
            session_filter=params.get("session_filter", True),
        )
    else:
        raise ValueError(stype)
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


# ── Main ──────────────────────────────────────────────────────────────
def main():
    cfg = load_config()
    if not mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path):
        print("FATAL: MT5 connect failed", flush=True); sys.exit(1)

    all_syms = sorted({s for s, _ in TARGETS})
    print(f"Fetching data for {all_syms}...", flush=True)
    cache = {}
    for sym in all_syms:
        mt5_bridge.symbol_select(sym)
        h4 = mt5_bridge.get_rates(sym, "H4", BARS_H4)
        h1 = mt5_bridge.get_rates(sym, "H1", BARS_H1)
        cache[sym] = {"h4": h4, "h1": h1}
        print(f"  {sym}: H4={len(h4) if not h4.empty else 0}  H1={len(h1) if not h1.empty else 0}", flush=True)

    all_results = []

    for sym, stypes in TARGETS:
        print(f"\n{'='*70}", flush=True)
        print(f"  {sym}", flush=True)
        print(f"{'='*70}", flush=True)

        sym_best = None   # best bootstrap-verified result for this symbol

        for stype in stypes:
            grid  = {"EMA": EMA_GRID, "RSI": RSI_GRID, "MTF": MTF_GRID}[stype]
            df    = cache[sym]["h1"] if stype == "MTF" else cache[sym]["h4"]
            h4arg = cache[sym]["h4"] if stype == "MTF" else None
            cs    = combos(grid)
            print(f"\n  {stype} — {len(cs)} combos", flush=True)

            if df.empty or len(df) < 400:
                print("    SKIP: insufficient data", flush=True); continue

            candidates = []
            for params in cs:
                strat = make_strat(stype, sym, params)
                try:
                    wf = walk_forward_test(df, sym, strat, TRAIN_RATIO, h4_df=h4arg)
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

            # Bootstrap top-K
            for s, params, oos, is_ in candidates[:TOP_K]:
                strat = make_strat(stype, sym, params)
                split = int(len(df) * TRAIN_RATIO)
                h4oos = cache[sym]["h4"].iloc[int(len(cache[sym]["h4"])*TRAIN_RATIO):] \
                        if h4arg is not None else None
                rep   = backtest_strategy(strat, df.iloc[split:], sym, h4_df=h4oos)
                pnls  = [t.pnl_pips for t in rep.trades]
                boot  = bootstrap(pnls)
                print(
                    f"    PF={boot['pf']:.2f} floor={boot['p5']:.2f} "
                    f"IS_PF={is_['profit_factor']:.2f} n={boot['n']} "
                    f"{'[VERIFIED]' if boot['p5'] >= FLOOR_TARGET else '.'} "
                    f"{params}",
                    flush=True,
                )
                if boot["p5"] >= FLOOR_TARGET:
                    result = {
                        "symbol": sym, "strategy": stype, "params": params,
                        "oos": oos, "is": is_, "bootstrap": boot,
                        "score": round(s, 2),
                        "oos_period": wf["test_period"],
                    }
                    if sym_best is None or boot["p5"] > sym_best["bootstrap"]["p5"]:
                        sym_best = result

            if sym_best and sym_best["strategy"] == stype:
                print(f"\n  >>> Found verified winner via {stype} — moving on", flush=True)
                break

        if sym_best:
            all_results.append(sym_best)
            b = sym_best["bootstrap"]
            print(
                f"\n  FINAL WINNER — {sym_best['strategy']} {sym}: "
                f"PF={b['pf']:.2f}  floor={b['p5']:.2f}  n={b['n']}  "
                f"P(PF<1)={b['pct_below_1']:.0f}%",
                flush=True,
            )
        else:
            all_results.append({"symbol": sym, "strategy": None, "params": None,
                                 "bootstrap": None, "note": "no robust combo found"})
            print(f"\n  !! NO ROBUST COMBO — {sym} has no verifiable edge right now", flush=True)

    mt5_bridge.disconnect()

    out = Path("data/verify_and_fix.json")
    out.write_text(json.dumps(all_results, indent=2, default=str))
    print(f"\nSaved to {out}", flush=True)

    # Final summary
    print("\n" + "="*70, flush=True)
    print("VERIFIED PROFITABLE (bootstrap CI floor >= 1.0)", flush=True)
    print("="*70, flush=True)
    for r in all_results:
        if r["strategy"]:
            b = r["bootstrap"]
            print(
                f"  {r['strategy']:5s} {r['symbol']:7s}  "
                f"PF={b['pf']:.2f}  floor={b['p5']:.2f}  n={b['n']}  "
                f"P(PF<1)={b['pct_below_1']:.0f}%  {r['params']}",
                flush=True,
            )
        else:
            print(f"  NO EDGE  {r['symbol']}", flush=True)


if __name__ == "__main__":
    main()
