"""
Compare BTCUSD and ETHUSD profitability: MT5 costs vs Binance Futures costs.

Fetches 5000 H4 bars from MT5, runs walk-forward tests with both cost structures,
and prints a side-by-side comparison table.
"""

from __future__ import annotations

import logging
import sys

logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

from forextrader.config import load_config
from forextrader import mt5_bridge
from forextrader.backtester import _precompute, walk_forward_test
from forextrader.strategies import RSIMeanReversion, EMACrossover
import forextrader.instruments as instruments


# ---------------------------------------------------------------------------
# 1. Connect to MT5 and fetch data
# ---------------------------------------------------------------------------
cfg = load_config()
print("Connecting to MT5...")
ok = mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path)
if not ok:
    sys.exit("MT5 connection failed")

print("Fetching BTCUSD H4 5000 bars...")
df_btc = mt5_bridge.get_rates("BTCUSD", "H4", 5000)
print(f"  Got {len(df_btc)} bars: {df_btc.index[0]} -> {df_btc.index[-1]}")

print("Fetching ETHUSD H4 5000 bars...")
df_eth = mt5_bridge.get_rates("ETHUSD", "H4", 5000)
print(f"  Got {len(df_eth)} bars: {df_eth.index[0]} -> {df_eth.index[-1]}")

mt5_bridge.disconnect()
print("MT5 disconnected.\n")

# ---------------------------------------------------------------------------
# 2. Build the EXACT live strategy configs from ALL_STRATEGIES
# ---------------------------------------------------------------------------
btc_strategy = RSIMeanReversion(
    oversold=30, overbought=70,
    sl_atr=1.0, tp_atr=4.0,
    session_filter=False,
    volatility_filter=True,
    atr_floor=0.5, atr_ceil=3.0,
    trailing=False,
)

eth_strategy = EMACrossover(
    fast=5, slow=21,
    sl_atr=2.5, tp_atr=6.0,
    trailing=False,
    session_filter=False,
    volatility_filter=True,
    atr_floor=0.3, atr_ceil=3.0,
)

# ---------------------------------------------------------------------------
# 3. Walk-forward tests: MT5 costs vs Binance costs
# ---------------------------------------------------------------------------

# Original MT5 costs (from instruments.py):
#   BTCUSD spread=25.0 + slip=0.5 = 25.5 pips
#   ETHUSD spread=15.0 + slip=0.5 = 15.5 pips
# Binance Futures costs:
#   BTCUSD = 0.50 pips total
#   ETHUSD = 0.30 pips total

BINANCE_COSTS = {"BTCUSD": 0.50, "ETHUSD": 0.30}

configs = [
    ("BTCUSD", df_btc, btc_strategy),
    ("ETHUSD", df_eth, eth_strategy),
]

results: dict[str, dict[str, dict]] = {}  # symbol -> { "mt5": {...}, "binance": {...} }

for symbol, df, strategy in configs:
    print(f"{'='*60}")
    print(f"  {symbol}  |  Strategy: {strategy.name}")
    print(f"{'='*60}")

    # --- Run with MT5 costs (default) ---
    print(f"\n  Running walk-forward with MT5 costs "
          f"({instruments.get_total_cost_pips(symbol):.1f} pips)...")
    wf_mt5 = walk_forward_test(df, symbol, strategy, train_ratio=0.67)

    # --- Monkey-patch for Binance costs, then run ---
    original_fn = instruments.get_total_cost_pips
    binance_cost = BINANCE_COSTS[symbol]

    def _binance_cost_fn(sym, _bc=binance_cost, _orig=original_fn):
        if sym.upper() == symbol:
            return _bc
        return _orig(sym)

    instruments.get_total_cost_pips = _binance_cost_fn

    print(f"  Running walk-forward with Binance costs "
          f"({binance_cost:.2f} pips)...")
    wf_bin = walk_forward_test(df, symbol, strategy, train_ratio=0.67)

    # Restore original
    instruments.get_total_cost_pips = original_fn

    results[symbol] = {"mt5": wf_mt5, "binance": wf_bin}

# ---------------------------------------------------------------------------
# 4. Print comparison table
# ---------------------------------------------------------------------------

def fmt(v, width=10):
    if isinstance(v, float):
        return f"{v:>{width}.1f}"
    return f"{str(v):>{width}}"

print("\n")
print("=" * 100)
print("   BTCUSD & ETHUSD  —  MT5 Costs vs Binance Futures Costs  —  Walk-Forward Comparison")
print("=" * 100)

for symbol in ["BTCUSD", "ETHUSD"]:
    r = results[symbol]
    mt5_c = instruments.get_total_cost_pips(symbol)
    bin_c = BINANCE_COSTS[symbol]

    print(f"\n{'-'*100}")
    print(f"  {symbol}   |   Strategy: {r['mt5']['strategy']}")
    print(f"  Train: {r['mt5']['train_period']}  ({r['mt5']['train_bars']} bars)")
    print(f"  Test:  {r['mt5']['test_period']}  ({r['mt5']['test_bars']} bars)")
    print(f"  MT5 cost: {mt5_c:.1f} pips   |   Binance cost: {bin_c:.2f} pips")
    print(f"{'-'*100}")

    header = (
        f"  {'':16s}"
        f"{'--- IN-SAMPLE ---':^40s}"
        f"  "
        f"{'--- OUT-OF-SAMPLE ---':^40s}"
    )
    print(header)
    sub = (
        f"  {'Metric':16s}"
        f"{'MT5':>10s}{'Binance':>10s}{'Delta':>10s}{'':10s}"
        f"  "
        f"{'MT5':>10s}{'Binance':>10s}{'Delta':>10s}{'':10s}"
    )
    print(sub)
    print(f"  {'─'*16}{'─'*40}  {'─'*40}")

    metrics = [
        ("Trades",       "trades",        False),
        ("Win Rate %",   "win_rate",      True),
        ("Total PnL",    "total_pnl",     True),
        ("Avg PnL",      "avg_pnl",       True),
        ("Profit Factor", "profit_factor", True),
        ("Max DD",       "max_dd",        True),
    ]

    for label, key, is_float in metrics:
        mt5_is = r["mt5"]["in_sample"][key]
        bin_is = r["binance"]["in_sample"][key]
        mt5_oos = r["mt5"]["out_of_sample"][key]
        bin_oos = r["binance"]["out_of_sample"][key]

        if is_float:
            delta_is = bin_is - mt5_is
            delta_oos = bin_oos - mt5_oos
            row = (
                f"  {label:16s}"
                f"{mt5_is:>10.1f}{bin_is:>10.1f}{delta_is:>+10.1f}{'':10s}"
                f"  "
                f"{mt5_oos:>10.1f}{bin_oos:>10.1f}{delta_oos:>+10.1f}{'':10s}"
            )
        else:
            row = (
                f"  {label:16s}"
                f"{mt5_is:>10d}{bin_is:>10d}{'—':>10s}{'':10s}"
                f"  "
                f"{mt5_oos:>10d}{bin_oos:>10d}{'—':>10s}{'':10s}"
            )
        print(row)

    mt5_robust = r["mt5"].get("robust", False)
    bin_robust = r["binance"].get("robust", False)
    print(f"\n  OOS Robust?   MT5: {'YES' if mt5_robust else 'NO'}   |   Binance: {'YES' if bin_robust else 'NO'}")

print(f"\n{'='*100}")
print("  Summary: Binance Futures costs are ~98% lower than MT5 crypto CFD spreads.")
print("  BTCUSD: MT5 = 25.5 pips cost/trade  vs  Binance = 0.50 pips")
print("  ETHUSD: MT5 = 15.5 pips cost/trade  vs  Binance = 0.30 pips")
print("=" * 100)
