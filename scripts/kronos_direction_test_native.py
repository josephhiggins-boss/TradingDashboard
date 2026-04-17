"""Directional edge test on Kronos's NATIVE turf: equities + crypto.

If accuracy is also random/anti-predictive here, the model itself is broken
for backtest use and there's no point fine-tuning it for FX. If it works
here but not on FX, then FX needs domain adaptation.

Equities: SPY, QQQ, AAPL daily via yfinance.
Crypto:   BTCUSDT, ETHUSDT, SOLUSDT 4h via ccxt binanceusdm public REST.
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
LOOKBACK = 256
PRED_LEN = 24
SAMPLE_COUNT = 1

EQUITIES = ["SPY", "QQQ", "AAPL"]
CRYPTO = ["BTC/USDT", "ETH/USDT", "SOL/USDT"]


def atr(df, period=20):
    hl = df["high"] - df["low"]
    hc = (df["high"] - df["close"].shift()).abs()
    lc = (df["low"] - df["close"].shift()).abs()
    return pd.concat([hl, hc, lc], axis=1).max(axis=1).rolling(period).mean()


def fetch_equity_daily(ticker: str) -> pd.DataFrame:
    import yfinance as yf
    print(f"  fetching {ticker} daily...", flush=True)
    df = yf.download(ticker, period="20y", interval="1d", auto_adjust=False, progress=False)
    if df.empty:
        raise RuntimeError(f"no data for {ticker}")
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0] for c in df.columns]
    df = df.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]]
    df.index = pd.to_datetime(df.index)
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    return df


def fetch_crypto_4h(symbol: str) -> pd.DataFrame:
    import ccxt
    print(f"  fetching {symbol} 4h via binanceusdm...", flush=True)
    ex = ccxt.binanceusdm({"enableRateLimit": True})
    all_bars = []
    since = ex.parse8601("2021-01-01T00:00:00Z")
    while True:
        bars = ex.fetch_ohlcv(symbol, "4h", since=since, limit=1500)
        if not bars:
            break
        all_bars.extend(bars)
        last_ts = bars[-1][0]
        if len(bars) < 1500:
            break
        since = last_ts + 4 * 60 * 60 * 1000
        time.sleep(0.2)
    df = pd.DataFrame(all_bars, columns=["ts", "open", "high", "low", "close", "volume"])
    df["timestamp"] = pd.to_datetime(df["ts"], unit="ms")
    df = df.drop(columns="ts").set_index("timestamp")
    return df[["open", "high", "low", "close", "volume"]]


def run(symbol, df, predictor, rng):
    df = df.copy()
    df["atr"] = atr(df, 20)
    df = df.dropna().reset_index(drop=False)
    ts_col = df.columns[0]  # 'index' or 'timestamp' or 'Date'
    valid = list(range(LOOKBACK, len(df) - PRED_LEN))
    if len(valid) < N_PER_SYMBOL:
        print(f"  [{symbol}] only {len(valid)} valid points; using all", flush=True)
        sample_idx = sorted(valid)
    else:
        sample_idx = sorted(rng.sample(valid, N_PER_SYMBOL))

    results = []
    t0 = time.time()
    for k, i in enumerate(sample_idx):
        x_df = df.iloc[i - LOOKBACK:i][["open", "high", "low", "close"]].reset_index(drop=True)
        x_ts = pd.Series(df[ts_col].iloc[i - LOOKBACK:i].values)
        y_ts = pd.Series(df[ts_col].iloc[i:i + PRED_LEN].values)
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
            acc = sum(1 for r in results if r["agree"]) / len(results)
            print(f"  [{symbol} {k+1}/{len(sample_idx)}] acc {acc:.3f} ({time.time()-t0:.0f}s)",
                  flush=True)
    return results


def summarise(symbol, results):
    n = len(results)
    if n == 0: return None
    acc = sum(1 for r in results if r["agree"]) / n
    confs = sorted(r["conf_atr"] for r in results)
    thresh25 = confs[int(n * 0.75)] if n >= 4 else 0
    top25 = [r for r in results if r["conf_atr"] >= thresh25]
    acc25 = sum(1 for r in top25 if r["agree"]) / max(1, len(top25))
    ps = np.array([r["pred_drift"] for r in results])
    ts = np.array([r["truth_drift"] for r in results])
    corr = float(np.corrcoef(ps, ts)[0, 1]) if n > 1 else 0.0
    return {"symbol": symbol, "n": n, "acc_all": round(acc, 3),
            "acc_top25pct": round(acc25, 3), "corr": round(corr, 3)}


def main():
    print("Loading Kronos-small on CPU...", flush=True)
    tok = KronosTokenizer.from_pretrained("NeoQuasar/Kronos-Tokenizer-base")
    model = Kronos.from_pretrained("NeoQuasar/Kronos-small")
    predictor = KronosPredictor(model, tok, device="cpu", max_context=512)

    rng = random.Random(SEED)
    all_summ = []

    print("\n--- EQUITIES (daily, yfinance) ---", flush=True)
    for sym in EQUITIES:
        try:
            df = fetch_equity_daily(sym)
        except Exception as e:
            print(f"  [{sym}] fetch fail: {e}", flush=True); continue
        print(f"  {sym}: {len(df)} bars  range {df.index.min()} .. {df.index.max()}", flush=True)
        results = run(sym, df, predictor, rng)
        summ = summarise(sym, results)
        if summ:
            all_summ.append(summ)
            print(f"  >> {sym}: acc_all={summ['acc_all']} top25={summ['acc_top25pct']} corr={summ['corr']}",
                  flush=True)

    print("\n--- CRYPTO (4h, binance public) ---", flush=True)
    for sym in CRYPTO:
        try:
            df = fetch_crypto_4h(sym)
        except Exception as e:
            print(f"  [{sym}] fetch fail: {e}", flush=True); continue
        print(f"  {sym}: {len(df)} bars  range {df.index.min()} .. {df.index.max()}", flush=True)
        results = run(sym, df, predictor, rng)
        summ = summarise(sym, results)
        if summ:
            all_summ.append(summ)
            print(f"  >> {sym}: acc_all={summ['acc_all']} top25={summ['acc_top25pct']} corr={summ['corr']}",
                  flush=True)

    print("\n" + "=" * 80, flush=True)
    print(f"{'Symbol':10s} {'n':>4s} {'acc_all':>9s} {'acc_top25':>11s} {'corr':>7s}", flush=True)
    for s in all_summ:
        print(f"{s['symbol']:10s} {s['n']:>4d} {s['acc_all']:>9.3f} "
              f"{s['acc_top25pct']:>11.3f} {s['corr']:>7.3f}", flush=True)

    if all_summ:
        total_n = sum(s["n"] for s in all_summ)
        pooled = sum(s["acc_all"] * s["n"] for s in all_summ) / total_n
        print(f"{'POOLED':10s} {total_n:>4d} {pooled:>9.3f}", flush=True)

    out = {"run_date": "2026-04-15", "lookback": LOOKBACK, "pred_len": PRED_LEN,
           "per_symbol": all_summ}
    (ROOT / "data").mkdir(exist_ok=True)
    (ROOT / "data/kronos_direction_native.json").write_text(json.dumps(out, indent=2))
    print("\nSaved data/kronos_direction_native.json", flush=True)


if __name__ == "__main__":
    main()
