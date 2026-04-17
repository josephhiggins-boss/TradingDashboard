"""Multi-symbol directional edge test for Kronos on FX/commodity H4.

Sample N random points per symbol (after lookback warmup), predict 24 bars
ahead, compare sign of predicted close drift vs realized close drift.
Report overall accuracy per symbol AND by confidence bucket.

Null is 50%. We want 55%+ on at least the confident subset to justify
building a gate.
"""
from __future__ import annotations
import sys, time, json, random
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path("E:/Projects/ForexTrader")
sys.path.insert(0, str(ROOT / "external" / "Kronos"))
from model import Kronos, KronosTokenizer, KronosPredictor  # noqa: E402

SEED = 42
N_PER_SYMBOL = 100
SYMBOLS = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "NZDUSD", "XAUUSD"]
LOOKBACK = 256
PRED_LEN = 24
SAMPLE_COUNT = 1


def atr(df, period=20):
    hl = df["high"] - df["low"]
    hc = (df["high"] - df["close"].shift()).abs()
    lc = (df["low"] - df["close"].shift()).abs()
    return pd.concat([hl, hc, lc], axis=1).max(axis=1).rolling(period).mean()


def run_symbol(symbol, predictor, rng):
    path = ROOT / f"data/dukascopy/{symbol}_H4.parquet"
    df = pd.read_parquet(path).sort_index()
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    df["atr"] = atr(df, 20)
    df = df.dropna().reset_index(drop=False)
    valid = list(range(LOOKBACK, len(df) - PRED_LEN))
    sample_idx = sorted(rng.sample(valid, N_PER_SYMBOL))

    results = []
    t0 = time.time()
    for k, i in enumerate(sample_idx):
        x_df = df.iloc[i - LOOKBACK:i][["open", "high", "low", "close"]].reset_index(drop=True)
        x_ts = pd.Series(df["timestamp"].iloc[i - LOOKBACK:i].values)
        y_ts = pd.Series(df["timestamp"].iloc[i:i + PRED_LEN].values)
        try:
            pred = predictor.predict(df=x_df, x_timestamp=x_ts, y_timestamp=y_ts,
                                      pred_len=PRED_LEN, T=1.0, top_p=0.9,
                                      sample_count=SAMPLE_COUNT, verbose=False)
        except Exception as e:
            print(f"  [{symbol} {k}] fail: {e}", flush=True)
            continue
        entry_close = float(df.iloc[i - 1]["close"])
        pred_drift = float(pred.iloc[-1]["close"]) - entry_close
        truth_drift = float(df.iloc[i + PRED_LEN - 1]["close"]) - entry_close
        atr_i = float(df.iloc[i - 1]["atr"])
        conf = abs(pred_drift) / atr_i if atr_i > 0 else 0
        results.append({
            "pred_drift": pred_drift, "truth_drift": truth_drift,
            "conf_atr": conf, "agree": (pred_drift * truth_drift) > 0,
        })
        if (k + 1) % 25 == 0:
            acc_so_far = sum(1 for r in results if r["agree"]) / len(results)
            print(f"  [{symbol} {k+1}/{N_PER_SYMBOL}] acc {acc_so_far:.3f} "
                  f"({time.time()-t0:.0f}s)", flush=True)
    return results


def summarise(symbol, results):
    n = len(results)
    if n == 0:
        return None
    acc = sum(1 for r in results if r["agree"]) / n
    # Top-quartile confidence accuracy
    confs = sorted(r["conf_atr"] for r in results)
    thresh25 = confs[int(n * 0.75)] if n >= 4 else 0
    top25 = [r for r in results if r["conf_atr"] >= thresh25]
    acc25 = sum(1 for r in top25 if r["agree"]) / max(1, len(top25))
    ps = np.array([r["pred_drift"] for r in results])
    ts = np.array([r["truth_drift"] for r in results])
    corr = float(np.corrcoef(ps, ts)[0, 1]) if n > 1 else 0.0
    return {"symbol": symbol, "n": n, "acc_all": round(acc, 3),
            "acc_top25pct_conf": round(acc25, 3), "top25_n": len(top25),
            "corr_pred_truth": round(corr, 3)}


def main():
    print("Loading Kronos-small on CPU...", flush=True)
    tok = KronosTokenizer.from_pretrained("NeoQuasar/Kronos-Tokenizer-base")
    model = Kronos.from_pretrained("NeoQuasar/Kronos-small")
    predictor = KronosPredictor(model, tok, device="cpu", max_context=512)

    rng = random.Random(SEED)
    all_summ = []
    for sym in SYMBOLS:
        print(f"\n=== {sym} ({N_PER_SYMBOL} samples) ===", flush=True)
        results = run_symbol(sym, predictor, rng)
        summ = summarise(sym, results)
        all_summ.append(summ)
        print(f"  {sym}: acc_all={summ['acc_all']} acc_top25%={summ['acc_top25pct_conf']} "
              f"corr={summ['corr_pred_truth']}", flush=True)

    print("\n" + "=" * 80, flush=True)
    print(f"{'Symbol':8s} {'n':>4s} {'acc_all':>9s} {'acc_top25':>11s} {'corr':>7s}", flush=True)
    for s in all_summ:
        print(f"{s['symbol']:8s} {s['n']:>4d} {s['acc_all']:>9.3f} "
              f"{s['acc_top25pct_conf']:>11.3f} {s['corr_pred_truth']:>7.3f}", flush=True)

    # Pooled
    total_n = sum(s["n"] for s in all_summ)
    pooled_acc = sum(s["acc_all"] * s["n"] for s in all_summ) / total_n
    print(f"{'POOLED':8s} {total_n:>4d} {pooled_acc:>9.3f}", flush=True)

    out = {"run_date": "2026-04-15", "seed": SEED,
           "lookback": LOOKBACK, "pred_len": PRED_LEN,
           "per_symbol": all_summ, "pooled_acc": pooled_acc}
    (ROOT / "data").mkdir(exist_ok=True)
    (ROOT / "data/kronos_direction_test.json").write_text(json.dumps(out, indent=2))
    print("\nSaved data/kronos_direction_test.json", flush=True)


if __name__ == "__main__":
    main()
