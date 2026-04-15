
"""Compare sweep PF/total_pips to live backtester PF/total_pips on the same
data slice and params. Measures drift after the run_oxford_backtest fix.
"""
from __future__ import annotations
import os, sys, json, argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT/"src"))
os.chdir(str(ROOT))

from forextrader.config import load_config
from forextrader import mt5_bridge
from forextrader.instruments import get_pip_size, get_total_cost_pips
from forextrader.oxford_signals import (
    add_base_indicators, compute_alpha20_signals, compute_delta20_signals,
    run_oxford_backtest,
)
from forextrader.backtester import backtest_strategy
from forextrader.strategies_oxford import AlphaFractal, DeltaER

BARS_H1 = 20000
TRAIN_RATIO = 0.67

def fetch_mt5(symbol):
    cfg = load_config()
    assert mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path)
    mt5_bridge.symbol_select(symbol)
    df = mt5_bridge.get_rates(symbol, "H1", BARS_H1)
    mt5_bridge.disconnect()
    return df

def fetch_binance(symbol):
    from datetime import datetime, timedelta
    import ccxt
    from forextrader import binance_bridge
    ex = ccxt.binanceusdm({"enableRateLimit": True,
                           "options": {"defaultType": "future", "adjustForTimeDifference": True}})
    ex.load_markets()
    binance_bridge._exchange = ex
    end = datetime.utcnow(); start = end - timedelta(hours=int(BARS_H1*1.05))
    df = binance_bridge.get_rates_range(symbol, "H1", start, end).iloc[-BARS_H1:]
    binance_bridge.disconnect()
    return df

def pf_of(pnls):
    w=sum(p for p in pnls if p>0); l=sum(-p for p in pnls if p<0)
    return w/l if l>0 else (999.0 if w>0 else 0.0)

def sweep_pips(df, symbol, strategy_name, params, cost_override=None):
    pip = get_pip_size(symbol)
    cost = cost_override if cost_override is not None else get_total_cost_pips(symbol)
    base = add_base_indicators(df)
    if strategy_name == "ALPHA20":
        sig = compute_alpha20_signals(base, base_n=params["base_n"])
        col = "alpha_signal"
    else:
        sig = compute_delta20_signals(base, er_w=params["er_w"], er_high=params["er_high"], er_low=params["er_low"])
        col = "delta_signal"
    trades = run_oxford_backtest(sig, col, params["sl_atr"], params["tp_atr"], train_ratio=TRAIN_RATIO)
    pnls = [(t["pnl"]/pip) - cost for t in trades]
    return pnls, cost

def live_pips(df, symbol, strategy_name, params):
    split = int(len(df) * TRAIN_RATIO)
    df_oos = df.iloc[split:].copy()
    if strategy_name == "ALPHA20":
        strat = AlphaFractal(base_n=params["base_n"], sl_atr=params["sl_atr"], tp_atr=params["tp_atr"])
    else:
        strat = DeltaER(er_w=params["er_w"], er_high=params["er_high"], er_low=params["er_low"],
                        sl_atr=params["sl_atr"], tp_atr=params["tp_atr"])
    strat.allowed_symbols = [symbol]
    rep = backtest_strategy(strat, df_oos, symbol)
    return [t.pnl_pips for t in rep.trades]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", required=True)
    ap.add_argument("--source", choices=["mt5","binance"], required=True)
    ap.add_argument("--strategy", choices=["ALPHA20","DELTA20"], required=True)
    ap.add_argument("--params", required=True, help="JSON dict")
    ap.add_argument("--cost", type=float, default=None)
    args = ap.parse_args()

    params = json.loads(args.params)
    df = fetch_mt5(args.symbol) if args.source == "mt5" else fetch_binance(args.symbol)
    print(f"{args.symbol} bars={len(df)}")

    sw, cost = sweep_pips(df, args.symbol, args.strategy, params, cost_override=args.cost)
    liv = live_pips(df, args.symbol, args.strategy, params)
    sw_total = sum(sw); liv_total = sum(liv)
    print(f"sweep : n={len(sw):4d} PF={pf_of(sw):5.2f} total={sw_total:8.1f} pips  (cost={cost:.3f})")
    print(f"live  : n={len(liv):4d} PF={pf_of(liv):5.2f} total={liv_total:8.1f} pips")
    if sw and liv and sw_total != 0:
        drift = (liv_total - sw_total) / abs(sw_total) * 100
        print(f"drift : {drift:+.1f}%  (live - sweep) / |sweep|")

if __name__ == "__main__":
    main()
