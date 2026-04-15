
"""Sanity-check sweep for a single FX/XAU symbol using patched run_oxford_backtest."""
from __future__ import annotations
import json, os, random, sys
from itertools import product
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.chdir(str(ROOT))

from forextrader.config import load_config
from forextrader import mt5_bridge
from forextrader.instruments import get_pip_size, get_total_cost_pips
from forextrader.oxford_signals import (
    add_base_indicators, compute_alpha20_signals, compute_delta20_signals,
    run_oxford_backtest,
)

BARS_H1 = 20000
TRAIN_RATIO = 0.67
N_BOOT = 2000
SEED = 42

ALPHA_GRID = {"base_n":[2,3,4], "sl_atr":[1.0,1.5,2.0], "tp_atr":[2.0,3.0,4.0]}
DELTA_GRID = {"er_w":[10,14,20], "er_high":[0.3,0.4], "er_low":[0.1,0.2],
              "sl_atr":[1.0,1.5], "tp_atr":[2.0,3.0]}

def pf_of(pnls):
    w=sum(p for p in pnls if p>0); l=sum(-p for p in pnls if p<0)
    return w/l if l>0 else (999.0 if w>0 else 0.0)

def boot(pnls,b=N_BOOT,seed=SEED):
    n=len(pnls)
    if n==0: return dict(n=0,pf=0.0,p5=0.0,p50=0.0,p95=0.0,pct_below_1=100.0)
    rng=random.Random(seed)
    s=sorted(min(pf_of([pnls[rng.randrange(n)] for _ in range(n)]),999.0) for _ in range(b))
    pct=lambda p: s[max(0,min(b-1,int(round(p/100*(b-1)))))]
    return dict(n=n,pf=round(pf_of(pnls),3),p5=round(pct(5),3),p50=round(pct(50),3),
                p95=round(pct(95),3),pct_below_1=round(sum(1 for x in s if x<1.0)/b*100,1))

def sweep_one(symbol: str):
    cfg=load_config()
    assert mt5_bridge.connect(cfg.mt5_login,cfg.mt5_password,cfg.mt5_server,cfg.mt5_path)
    mt5_bridge.symbol_select(symbol)
    df=mt5_bridge.get_rates(symbol,"H1",BARS_H1)
    mt5_bridge.disconnect()
    pip=get_pip_size(symbol); cost=get_total_cost_pips(symbol)
    base=add_base_indicators(df)
    print(f"=== {symbol} bars={len(base)} pip={pip} cost={cost} ===", flush=True)
    rows=[]
    for base_n, sl, tp in product(ALPHA_GRID["base_n"],ALPHA_GRID["sl_atr"],ALPHA_GRID["tp_atr"]):
        sig=compute_alpha20_signals(base, base_n=base_n)
        trades=run_oxford_backtest(sig,"alpha_signal",sl,tp,train_ratio=TRAIN_RATIO)
        pnls=[(t["pnl"]/pip)-cost for t in trades]
        b=boot(pnls); wr=sum(1 for p in pnls if p>0)/len(pnls)*100 if pnls else 0.0
        rows.append({"strategy":"ALPHA20","symbol":symbol,
            "params":{"base_n":base_n,"sl_atr":sl,"tp_atr":tp},
            "total_pips":round(sum(pnls),1),"win_rate":round(wr,1),**b})
    for er_w,er_hi,er_lo,sl,tp in product(DELTA_GRID["er_w"],DELTA_GRID["er_high"],
                                          DELTA_GRID["er_low"],DELTA_GRID["sl_atr"],DELTA_GRID["tp_atr"]):
        if er_lo>=er_hi: continue
        sig=compute_delta20_signals(base, er_w=er_w, er_high=er_hi, er_low=er_lo)
        trades=run_oxford_backtest(sig,"delta_signal",sl,tp,train_ratio=TRAIN_RATIO)
        pnls=[(t["pnl"]/pip)-cost for t in trades]
        b=boot(pnls); wr=sum(1 for p in pnls if p>0)/len(pnls)*100 if pnls else 0.0
        rows.append({"strategy":"DELTA20","symbol":symbol,
            "params":{"er_w":er_w,"er_high":er_hi,"er_low":er_lo,"sl_atr":sl,"tp_atr":tp},
            "total_pips":round(sum(pnls),1),"win_rate":round(wr,1),**b})

    top=sorted(rows,key=lambda r:(r["p5"],r["n"]),reverse=True)[:10]
    print(f"Top 10 {symbol} by p5 floor:")
    for r in top:
        print(f"  {r["strategy"]:7s} n={r["n"]:4d} PF={r["pf"]:5.2f} p5={r["p5"]:5.2f} "
              f"WR={r["win_rate"]:4.1f}% P(<1)={r["pct_below_1"]:4.1f}%  {r["params"]}")
    return rows

if __name__ == "__main__":
    syms = sys.argv[1:] or ["XAUUSD"]
    all_rows=[]
    for s in syms:
        all_rows.extend(sweep_one(s))
    out=Path("data")/f"oxford_sweep_single_{"_".join(syms)}.json"
    out.parent.mkdir(exist_ok=True,parents=True)
    out.write_text(json.dumps(all_rows,indent=2,default=str),encoding="utf-8")
    print(f"Saved {len(all_rows)} rows to {out}", flush=True)
