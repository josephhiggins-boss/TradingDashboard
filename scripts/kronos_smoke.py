"""Smoke test: load Kronos-small, run one forecast on XAUUSD H4, measure latency."""
from __future__ import annotations
import sys, time
from pathlib import Path

import pandas as pd

ROOT = Path("E:/Projects/ForexTrader")
sys.path.insert(0, str(ROOT / "external" / "Kronos"))

from model import Kronos, KronosTokenizer, KronosPredictor  # noqa: E402

print("Loading tokenizer & model from HF...", flush=True)
t0 = time.time()
tokenizer = KronosTokenizer.from_pretrained("NeoQuasar/Kronos-Tokenizer-base")
model = Kronos.from_pretrained("NeoQuasar/Kronos-small")
print(f"  loaded in {time.time()-t0:.1f}s", flush=True)

predictor = KronosPredictor(model, tokenizer, device="cpu", max_context=512)

df = pd.read_parquet(ROOT / "data/dukascopy/XAUUSD_H4.parquet").sort_index()
if df.index.tz is not None:
    df.index = df.index.tz_localize(None)
print(f"XAU H4 bars: {len(df)}  range {df.index.min()} .. {df.index.max()}", flush=True)

lookback = 256
pred_len = 24

cutoff = len(df) // 2
x_df = df.iloc[cutoff-lookback:cutoff][["open", "high", "low", "close"]].reset_index(drop=True)
x_ts = pd.Series(df.index[cutoff-lookback:cutoff])
y_ts = pd.Series(df.index[cutoff:cutoff+pred_len])

print(f"Input: lookback={lookback}, pred_len={pred_len}", flush=True)
print(f"x_ts tail: {x_ts.tail(2).tolist()}", flush=True)
print(f"y_ts head: {y_ts.head(2).tolist()}", flush=True)

t0 = time.time()
pred = predictor.predict(
    df=x_df, x_timestamp=x_ts, y_timestamp=y_ts,
    pred_len=pred_len, T=1.0, top_p=0.9, sample_count=1, verbose=False,
)
elapsed = time.time() - t0
print(f"Prediction in {elapsed:.2f}s (CPU, Kronos-small, lookback={lookback}, pred_len={pred_len})", flush=True)
print("pred head:", flush=True)
print(pred.head(), flush=True)

ground = df.iloc[cutoff:cutoff+pred_len][["open","high","low","close"]].reset_index(drop=True)
entry_close = float(df.iloc[cutoff-1]["close"])
pred_close_end = float(pred.iloc[-1]["close"])
truth_close_end = float(ground.iloc[-1]["close"])
print(f"Entry close: {entry_close:.2f}", flush=True)
print(f"Pred close @ +{pred_len}: {pred_close_end:.2f}  (drift {pred_close_end-entry_close:+.2f})", flush=True)
print(f"Truth close @ +{pred_len}: {truth_close_end:.2f}  (drift {truth_close_end-entry_close:+.2f})", flush=True)
print(f"Directional agreement: {(pred_close_end-entry_close)*(truth_close_end-entry_close) > 0}", flush=True)
