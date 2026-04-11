"""
Re-optimize GBPUSD EMA and USDJPY EMA — bootstrap revealed their CI floors
are 0.50 and 0.47 respectively, meaning the current params are fragile even
if the point PF looks OK.

Prior optimize_all run left these on original params because the old grid
didn't find a clear winner. This time:
  - wider grid
  - IS PF >= 1.2 AND OOS PF >= 1.3 (selection-bias guard)
  - score by PF * sqrt(trades) to balance quality and frequency
  - prefer params whose IS and OOS are CLOSE (robust) over lopsided ones

Output: data/reoptimize_weak.json on E:.
"""

import sys
import os
import json
import itertools
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.chdir(str(ROOT))

from forextrader.config import load_config
from forextrader import mt5_bridge
from forextrader.backtester import backtest_strategy, _precompute, walk_forward_test
from forextrader.strategies import EMACrossover

BARS_H4 = 5000
TRAIN_RATIO = 0.67
MIN_OOS_PF = 1.3
MIN_IS_PF = 1.2
MIN_OOS_TRADES = 12
MIN_IS_TRADES = 20

TARGETS = [
    ("GBPUSD", {
        "fast": [3, 5, 8, 13],
        "slow": [21, 34, 50, 89],
        "sl_atr": [1.0, 1.5, 2.0, 2.5, 3.0],
        "tp_atr": [2.0, 3.0, 4.0, 5.0, 6.0],
        "trailing": [False, True],
        "session_filter": [True],
    }),
    ("USDJPY", {
        "fast": [3, 5, 8, 13],
        "slow": [21, 34, 50, 89],
        "sl_atr": [1.0, 1.5, 2.0, 2.5, 3.0],
        "tp_atr": [2.0, 3.0, 4.0, 5.0, 6.0],
        "trailing": [False, True],
        "session_filter": [True],
    }),
]


def make(params):
    return EMACrossover(
        fast=params["fast"], slow=params["slow"],
        sl_atr=params["sl_atr"], tp_atr=params["tp_atr"],
        trailing=params.get("trailing", False),
        session_filter=params.get("session_filter", True),
        volatility_filter=True,
    )


def grid(g):
    keys = list(g.keys())
    vals = [g[k] for k in keys]
    return [dict(zip(keys, c)) for c in itertools.product(*vals)]


def robustness_score(oos_pf, is_pf, oos_trades):
    """Reward high PF, penalize IS/OOS divergence, reward frequency."""
    divergence_penalty = abs(oos_pf - is_pf) / max(oos_pf, is_pf, 1.0)
    base = oos_pf * math.sqrt(oos_trades)
    return base * (1 - 0.3 * divergence_penalty)


def main():
    cfg = load_config()
    if not mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path):
        print("FATAL: MT5 connect failed", flush=True)
        sys.exit(1)

    all_winners = []

    for sym, g in TARGETS:
        mt5_bridge.symbol_select(sym)
        df = mt5_bridge.get_rates(sym, "H4", BARS_H4)
        if df.empty or len(df) < 400:
            print(f"SKIP {sym}: insufficient data", flush=True)
            continue

        combos = grid(g)
        print(f"\n=== {sym} EMA H4 — {len(combos)} combos ===", flush=True)

        candidates = []
        for params in combos:
            strat = make(params)
            strat.allowed_symbols = [sym]
            try:
                wf = walk_forward_test(df, sym, strat, train_ratio=TRAIN_RATIO)
            except Exception:
                continue
            oos = wf["out_of_sample"]
            is_ = wf["in_sample"]
            if oos["trades"] < MIN_OOS_TRADES or oos["profit_factor"] < MIN_OOS_PF:
                continue
            if is_["trades"] < MIN_IS_TRADES or is_["profit_factor"] < MIN_IS_PF:
                continue
            score = robustness_score(
                oos["profit_factor"], is_["profit_factor"], oos["trades"]
            )
            candidates.append({
                "symbol": sym, "params": params,
                "is_pf": is_["profit_factor"], "is_trades": is_["trades"],
                "oos_pf": oos["profit_factor"], "oos_trades": oos["trades"],
                "oos_pnl": oos["total_pnl"], "oos_dd": oos["max_dd"],
                "score": round(score, 2),
            })

        candidates.sort(key=lambda c: c["score"], reverse=True)
        print(f"  {len(candidates)} passed IS+OOS guard", flush=True)
        for c in candidates[:5]:
            print(
                f"  IS_PF={c['is_pf']:.2f}({c['is_trades']})  "
                f"OOS_PF={c['oos_pf']:.2f}({c['oos_trades']})  "
                f"PnL={c['oos_pnl']:+.1f}  score={c['score']:.2f}  {c['params']}",
                flush=True,
            )

        if candidates:
            all_winners.append({"symbol": sym, "best": candidates[0], "top5": candidates[:5]})
        else:
            all_winners.append({"symbol": sym, "best": None, "top5": []})
            print(f"  NO COMBO PASSED — {sym} may genuinely have no robust EMA edge", flush=True)

    mt5_bridge.disconnect()

    out = Path("data/reoptimize_weak.json")
    out.write_text(json.dumps(all_winners, indent=2, default=str))
    print(f"\nSaved to {out}", flush=True)

    print("\n" + "=" * 70)
    print("SUMMARY")
    print("=" * 70)
    for w in all_winners:
        sym = w["symbol"]
        if w["best"]:
            b = w["best"]
            print(f"  {sym}: PF {b['oos_pf']:.2f} (IS {b['is_pf']:.2f})  "
                  f"trades={b['oos_trades']}  params={b['params']}")
        else:
            print(f"  {sym}: no robust combo found")


if __name__ == "__main__":
    main()
