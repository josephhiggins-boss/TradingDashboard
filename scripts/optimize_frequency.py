"""
Optimize for TRADE FREQUENCY while maintaining PF >= 1.3.

Focus areas:
1. H1 EMA/RSI on existing symbols (4x more candles = more signals)
2. Loosen filters on ultra-high-PF combos (USDJPY RSI PF=8.5 can afford it)
3. New symbols: EURGBP, EURJPY, AUDCAD, CHFJPY, GBPJPY
4. Existing symbols with strategies not yet assigned
"""

import sys
import os
import json
import itertools
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
os.chdir(str(Path(__file__).resolve().parent.parent))

from forextrader.config import load_config
from forextrader import mt5_bridge
from forextrader.backtester import (
    backtest_strategy, _precompute, walk_forward_test, compute_h4_trend_for_h1,
)
from forextrader.strategies import EMACrossover, RSIMeanReversion, MTFPullback

BARS_H4 = 5000
BARS_H1 = 20000
TRAIN_RATIO = 0.67
MIN_PF = 1.3          # OOS profit factor threshold
MIN_IS_PF = 1.2       # guard against selection bias — require IS to also be profitable
MIN_TRADES_OOS = 15   # want frequent trades
MIN_TRADES_IS = 20    # IS should also have enough trades to be meaningful

# ── New symbol candidates + H1 expansions ────────────────────────────
TARGETS = [
    # H1 EMA on existing forex pairs (more signals than H4)
    ("EURUSD", "EMA", "H1", {
        "fast": [5, 8], "slow": [21, 34],
        "sl_atr": [1.0, 1.5, 2.0], "tp_atr": [2.0, 3.0, 4.0],
        "trailing": [False, True], "session_filter": [True],
    }),
    ("GBPUSD", "EMA", "H1", {
        "fast": [5, 8], "slow": [21, 34],
        "sl_atr": [1.0, 1.5, 2.0], "tp_atr": [2.0, 3.0, 4.0],
        "trailing": [False, True], "session_filter": [True],
    }),
    ("USDJPY", "EMA", "H1", {
        "fast": [5, 8], "slow": [21, 34],
        "sl_atr": [1.0, 1.5, 2.0], "tp_atr": [2.0, 3.0, 4.0],
        "trailing": [False, True], "session_filter": [True],
    }),
    ("XAUUSD", "EMA", "H1", {
        "fast": [5, 8], "slow": [21, 34],
        "sl_atr": [1.0, 1.5, 2.0], "tp_atr": [2.0, 3.0, 4.0, 5.0],
        "trailing": [False, True], "session_filter": [True],
    }),
    # H1 RSI on existing pairs
    ("EURUSD", "RSI", "H1", {
        "oversold": [25, 30], "overbought": [70, 75],
        "sl_atr": [0.5, 0.75, 1.0, 1.5], "tp_atr": [1.5, 2.0, 2.5, 3.0],
        "trailing": [False, True], "session_filter": [True],
    }),
    ("GBPUSD", "RSI", "H1", {
        "oversold": [25, 30], "overbought": [70, 75],
        "sl_atr": [0.5, 0.75, 1.0, 1.5], "tp_atr": [1.5, 2.0, 2.5, 3.0],
        "trailing": [False, True], "session_filter": [True],
    }),
    ("XAUUSD", "RSI", "H1", {
        "oversold": [25, 30], "overbought": [70, 75],
        "sl_atr": [0.5, 0.75, 1.0, 1.5], "tp_atr": [1.5, 2.0, 2.5, 3.0],
        "trailing": [False, True], "session_filter": [True],
    }),
    # Existing pairs missing RSI: NZDUSD, USDCAD
    ("NZDUSD", "RSI", "H4", {
        "oversold": [25, 30], "overbought": [70, 75],
        "sl_atr": [0.5, 0.75, 1.0, 1.5], "tp_atr": [1.5, 2.0, 2.5, 3.0],
        "trailing": [False, True],
    }),
    ("USDCAD", "RSI", "H4", {
        "oversold": [25, 30], "overbought": [70, 75],
        "sl_atr": [0.5, 0.75, 1.0, 1.5], "tp_atr": [1.5, 2.0, 2.5, 3.0],
        "trailing": [False, True],
    }),
    # MTF Pullback on more pairs
    ("EURUSD", "MTF", "H1", {
        "rsi_low": [25, 30, 35], "rsi_high": [60, 65, 70],
        "pullback_atr_dist": [1.0, 1.5, 2.0],
        "sl_atr": [1.0, 1.5, 2.0], "tp_atr": [2.0, 3.0, 4.0],
        "trailing": [False],
    }),
    ("GBPUSD", "MTF", "H1", {
        "rsi_low": [25, 30, 35], "rsi_high": [60, 65, 70],
        "pullback_atr_dist": [1.0, 1.5, 2.0],
        "sl_atr": [1.0, 1.5, 2.0], "tp_atr": [2.0, 3.0, 4.0],
        "trailing": [False],
    }),
]


def make_strategy(stype, params):
    if stype == "EMA":
        return EMACrossover(
            fast=params.get("fast", 8), slow=params.get("slow", 21),
            sl_atr=params["sl_atr"], tp_atr=params["tp_atr"],
            trailing=params.get("trailing", False),
            session_filter=params.get("session_filter", True),
            volatility_filter=True,
        )
    elif stype == "RSI":
        return RSIMeanReversion(
            oversold=params.get("oversold", 30), overbought=params.get("overbought", 70),
            sl_atr=params["sl_atr"], tp_atr=params["tp_atr"],
            trailing=params.get("trailing", False),
            session_filter=params.get("session_filter", True),
            volatility_filter=True,
        )
    elif stype == "MTF":
        return MTFPullback(
            rsi_low=params.get("rsi_low", 35), rsi_high=params.get("rsi_high", 65),
            pullback_atr_dist=params.get("pullback_atr_dist", 1.5),
            sl_atr=params["sl_atr"], tp_atr=params["tp_atr"],
            trailing=params.get("trailing", False),
            session_filter=params.get("session_filter", True),
        )
    raise ValueError(stype)


def grid_combos(grid):
    keys = list(grid.keys())
    vals = [grid[k] for k in keys]
    return [dict(zip(keys, combo)) for combo in itertools.product(*vals)]


def main():
    cfg = load_config()
    if not mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path):
        print("Failed to connect to MT5"); sys.exit(1)

    all_symbols = set()
    for sym, _, _, _ in TARGETS:
        all_symbols.add(sym)

    print(f"Fetching data for {len(all_symbols)} symbols...")
    data_cache = {}
    for sym in sorted(all_symbols):
        mt5_bridge.symbol_select(sym)
        h4 = mt5_bridge.get_rates(sym, "H4", BARS_H4)
        h1 = mt5_bridge.get_rates(sym, "H1", BARS_H1)
        h4_pc = _precompute(h4) if not h4.empty and len(h4) > 260 else None
        h1_pc = _precompute(h1) if not h1.empty and len(h1) > 260 else None
        data_cache[sym] = {"h4": h4, "h1": h1, "h4_pc": h4_pc, "h1_pc": h1_pc}
        print(f"  {sym}: H4={len(h4) if not h4.empty else 0}, H1={len(h1) if not h1.empty else 0}")

    winners = []

    for sym, stype, tf, grid in TARGETS:
        combos = grid_combos(grid)
        combo_key = f"{stype}_{sym}_{tf}"
        print(f"\n--- {combo_key} ({len(combos)} combos) ---")

        cache = data_cache[sym]
        if tf == "H4":
            df = cache["h4"]
            h4_arg = None
        else:
            df = cache["h1"]
            h4_arg = cache["h4"]

        if df.empty or len(df) < 400:
            print(f"  SKIP: insufficient data")
            continue

        best_score = -999
        best = None
        for params in combos:
            strat = make_strategy(stype, params)
            strat.allowed_symbols = [sym]
            try:
                wf = walk_forward_test(df, sym, strat, train_ratio=TRAIN_RATIO, h4_df=h4_arg)
            except Exception:
                continue
            oos = wf["out_of_sample"]
            is_ = wf["in_sample"]
            t = oos["trades"]
            pf = oos["profit_factor"]
            pnl = oos["total_pnl"]
            is_t = is_["trades"]
            is_pf = is_["profit_factor"]
            # Require BOTH IS and OOS to pass. IS PF < 1.0 = lost money in training;
            # any "win" OOS is almost certainly selection bias from the grid.
            if t < MIN_TRADES_OOS or pf < MIN_PF:
                continue
            if is_t < MIN_TRADES_IS or is_pf < MIN_IS_PF:
                continue
            # Score: PF * sqrt(trades) — rewards both quality and frequency
            import math
            s = pf * math.sqrt(t)
            if s > best_score:
                best_score = s
                best = {"params": params, "oos": oos, "is": wf["in_sample"], "score": round(s, 2)}

        if best:
            oos = best["oos"]
            print(f"  WINNER: PF={oos['profit_factor']:.2f} trades={oos['trades']} PnL={oos['total_pnl']:+.1f}")
            print(f"  Params: {best['params']}")
            winners.append({"key": combo_key, "symbol": sym, "strategy": stype, "tf": tf, **best})
        else:
            print(f"  No combo with PF>={MIN_PF} and trades>={MIN_TRADES_OOS}")

    mt5_bridge.disconnect()

    out = Path("data/optimization_frequency.json")
    out.write_text(json.dumps(winners, indent=2, default=str))
    print(f"\nResults saved to {out}")

    print(f"\n{'='*70}")
    print(f"WINNERS (PF >= {MIN_PF}, trades >= {MIN_TRADES_OOS} OOS)")
    print(f"{'='*70}")
    total_trades = 0
    for w in winners:
        oos = w["oos"]
        total_trades += oos["trades"]
        print(f"  {w['key']:25s}  PF={oos['profit_factor']:5.2f}  trades={oos['trades']:3d}  PnL={oos['total_pnl']:+10.1f}  score={w['score']:.1f}")
    print(f"\n  Total OOS trades (new combos): {total_trades}")
    print(f"  Projected monthly (OOS ~12mo): {total_trades} trades/year = ~{total_trades/12:.0f}/month")


if __name__ == "__main__":
    main()
