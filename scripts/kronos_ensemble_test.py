"""Ensemble retest: sample_count=20 averaged across paths. CLI: source symbol [n].

Hypothesis: single-path sampling at T=1.0 is noise-dominated. An averaged
ensemble should converge toward the model's expected-value forecast and reveal
any latent directional signal.

source: 'equity' | 'crypto' | 'fx'
Writes data/kronos_ens_{tag}.json
"""
from __future__ import annotations
import os, sys, time, json, random
from pathlib import Path

os.environ.setdefault("OMP_NUM_THREADS", "2")
os.environ.setdefault("MKL_NUM_THREADS", "2")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

import numpy as np
import pandas as pd

ROOT = Path("E:/Projects/ForexTrader")
sys.path.insert(0, str(ROOT / "external" / "Kronos"))
from model import Kronos, KronosTokenizer, KronosPredictor  # noqa: E402

SEED = 42
LOOKBACK = 256
PRED_LEN = 24
SAMPLE_COUNT = 20


def atr(df, period=20):
    hl = df["high"] - df["low"]
    hc = (df["high"] - df["close"].shift()).abs()
    lc = (df["low"] - df["close"].shift()).abs()
    return pd.concat([hl, hc, lc], axis=1).max(axis=1).rolling(period).mean()


def fetch_equity(ticker):
    import yfinance as yf
    df = yf.download(ticker, period="20y", interval="1d", auto_adjust=False, progress=False)
    if df.empty: raise RuntimeError(f"no data {ticker}")
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0] for c in df.columns]
    df = df.rename(columns=str.lower)[["open","high","low","close","volume"]]
    df.index = pd.to_datetime(df.index)
    if df.index.tz is not None: df.index = df.index.tz_localize(None)
    return df


def fetch_crypto(symbol):
    import ccxt
    ex = ccxt.binance({"enableRateLimit": True})
    bars = []
    since = ex.parse8601("2021-01-01T00:00:00Z")
    while True:
        b = ex.fetch_ohlcv(symbol, "4h", since=since, limit=1500)
        if not b: break
        bars.extend(b)
        if len(b) < 1500: break
        since = b[-1][0] + 4*60*60*1000
        time.sleep(0.2)
    df = pd.DataFrame(bars, columns=["ts","open","high","low","close","volume"])
    df["timestamp"] = pd.to_datetime(df["ts"], unit="ms")
    df = df.drop(columns="ts").set_index("timestamp")
    return df[["open","high","low","close","volume"]]


def fetch_fx(symbol):
    df = pd.read_parquet(ROOT / f"data/dukascopy/{symbol}_H4.parquet").sort_index()
    if df.index.tz is not None: df.index = df.index.tz_localize(None)
    return df


def main():
    if len(sys.argv) < 3:
        print("usage: kronos_ensemble_test.py {equity|crypto|fx} SYMBOL [N]"); sys.exit(2)
    source, symbol = sys.argv[1], sys.argv[2]
    n_samples = int(sys.argv[3]) if len(sys.argv) > 3 else 50
    tag = f"{source}_{symbol.replace('/', '')}"
    print(f"[{tag}] ENSEMBLE start sc={SAMPLE_COUNT} n={n_samples}", flush=True)

    t0 = time.time()
    if source == "equity": df = fetch_equity(symbol)
    elif source == "crypto": df = fetch_crypto(symbol)
    elif source == "fx": df = fetch_fx(symbol)
    else: raise SystemExit(f"unknown source {source}")
    print(f"[{tag}] {len(df)} bars in {time.time()-t0:.1f}s", flush=True)

    t0 = time.time()
    tok = KronosTokenizer.from_pretrained("NeoQuasar/Kronos-Tokenizer-base")
    model = Kronos.from_pretrained("NeoQuasar/Kronos-small")
    predictor = KronosPredictor(model, tok, device="cpu", max_context=512)
    print(f"[{tag}] loaded in {time.time()-t0:.1f}s", flush=True)

    df = df.copy()
    df["atr"] = atr(df, 20)
    df = df.dropna().reset_index(drop=False)
    ts_col = df.columns[0]
    valid = list(range(LOOKBACK, len(df) - PRED_LEN))
    rng = random.Random(SEED + hash(symbol) % 1000)
    sample_idx = sorted(rng.sample(valid, n_samples) if len(valid) >= n_samples else valid)

    results = []
    t_start = time.time()
    for k, i in enumerate(sample_idx):
        x_df = df.iloc[i - LOOKBACK:i][["open","high","low","close"]].reset_index(drop=True)
        x_ts = pd.Series(df[ts_col].iloc[i - LOOKBACK:i].values)
        y_ts = pd.Series(df[ts_col].iloc[i:i + PRED_LEN].values)
        try:
            pred = predictor.predict(df=x_df, x_timestamp=x_ts, y_timestamp=y_ts,
                                     pred_len=PRED_LEN, T=1.0, top_p=0.9,
                                     sample_count=SAMPLE_COUNT, verbose=False)
        except Exception as e:
            print(f"[{tag}] {k} fail: {e}", flush=True); continue
        entry_close = float(df.iloc[i - 1]["close"])
        pred_drift = float(pred.iloc[-1]["close"]) - entry_close
        truth_drift = float(df.iloc[i + PRED_LEN - 1]["close"]) - entry_close
        atr_i = float(df.iloc[i - 1]["atr"])
        conf = abs(pred_drift) / atr_i if atr_i > 0 else 0
        results.append({
            "pred_drift": pred_drift, "truth_drift": truth_drift,
            "conf_atr": conf, "agree": (pred_drift * truth_drift) > 0,
        })
        if (k + 1) % 5 == 0:
            acc = sum(1 for r in results if r["agree"]) / len(results)
            elapsed = time.time() - t_start
            eta = elapsed / (k+1) * (len(sample_idx) - (k+1))
            print(f"[{tag}] {k+1}/{len(sample_idx)} acc={acc:.3f} "
                  f"({elapsed:.0f}s, eta {eta:.0f}s)", flush=True)

    n = len(results)
    if n == 0:
        print(f"[{tag}] NO RESULTS", flush=True); return
    acc = sum(1 for r in results if r["agree"]) / n
    confs = sorted(r["conf_atr"] for r in results)
    thresh25 = confs[int(n * 0.75)] if n >= 4 else 0
    top25 = [r for r in results if r["conf_atr"] >= thresh25]
    acc25 = sum(1 for r in top25 if r["agree"]) / max(1, len(top25))
    ps = np.array([r["pred_drift"] for r in results])
    ts = np.array([r["truth_drift"] for r in results])
    corr = float(np.corrcoef(ps, ts)[0, 1]) if n > 1 else 0.0

    summ = {"source": source, "symbol": symbol, "tag": tag,
            "sample_count": SAMPLE_COUNT, "n": n, "acc_all": round(acc, 3),
            "acc_top25pct": round(acc25, 3), "corr": round(corr, 3)}
    print(f"[{tag}] DONE n={n} acc_all={acc:.3f} top25={acc25:.3f} corr={corr:.3f}", flush=True)
    out = ROOT / f"data/kronos_ens_{tag}.json"
    out.write_text(json.dumps(summ, indent=2))
    print(f"[{tag}] saved {out}", flush=True)


if __name__ == "__main__":
    main()
