"""Track 3: weekly/monthly timeframe re-test of COT, risk composite, and VRP.

Rationale (plan doc): H1/H4 kills may be cost-dominated when expected move per
trade is 6-15 pips vs 2-pip cost. On weekly bars the same edge faces a
proportionally tiny cost (100-300+ pips per FX trade, 5000-20000 pips per BTC
trade). This re-tests the three hypotheses at their natural frequency.

Output:
  data/track3_weekly_results.json
  tasks/track3_results_2026-04-17.md
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from research_harness import bootstrap_pf, k_fold_signal_backtest  # type: ignore  # noqa: E402


FRED_DIR = ROOT / "data" / "fred"
COT_DIR = ROOT / "data" / "cot_cache"
BAR_DIR = ROOT / "data" / "dukascopy"
CRYPTO_DIR = ROOT / "data" / "crypto_cache"

FX_SYMBOLS = [
    "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "NZDUSD", "USDCAD", "USDCHF",
    "EURGBP", "AUDNZD",
]
METAL_SYMBOLS = ["XAUUSD", "XAGUSD"]
CRYPTO_SYMBOLS = ["BTCUSD", "ETHUSD", "SOLUSD"]

# ATR multiples at weekly scale. SL wider to tolerate weekly noise.
SL_ATR = 2.0
TP_ATR = 3.0
HOLD_MAX_WEEKS = 8          # up to ~2 months
HOLD_MAX_MONTHS = 3         # for monthly VRP

# Promotion gate
MIN_N = 30
MIN_FLOOR = 1.0


def _load_bars(symbol: str, tf: str) -> pd.DataFrame | None:
    if symbol in CRYPTO_SYMBOLS:
        path = CRYPTO_DIR / f"{symbol}_{tf}.parquet"
    else:
        path = BAR_DIR / f"{symbol}_{tf}.parquet"
    if not path.exists():
        return None
    df = pd.read_parquet(path).sort_index()
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    return df


def aggregate_weekly(h1: pd.DataFrame) -> pd.DataFrame:
    """H1 → weekly (Monday open → Friday/Sunday close, inclusive of weekend crypto)."""
    # Pandas W-MON means weeks labeled Monday-ending — use W-SUN so the label
    # is Sunday (weekend close) and each week aggregates Mon-Sun.
    w = h1.resample("W-SUN").agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum") if "volume" in h1.columns else ("close", "count"),
    ).dropna()
    return w


def aggregate_monthly(h1: pd.DataFrame) -> pd.DataFrame:
    m = h1.resample("ME").agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
    ).dropna()
    return m


def load_cot_weekly_zscore(symbol: str, zcol: str = "comm_net_z52",
                           long_thresh: float = -1.5, short_thresh: float = 1.5,
                           ) -> pd.Series:
    """Returns weekly-indexed signal series. +1=long, -1=short, 0=none."""
    path = COT_DIR / f"{symbol}_cot.parquet"
    if not path.exists():
        return pd.Series(dtype=int)
    cot = pd.read_parquet(path).sort_values("report_date")
    if zcol not in cot.columns:
        return pd.Series(dtype=int)
    z = pd.Series(cot[zcol].values, index=pd.to_datetime(cot["report_date"]))
    sig = pd.Series(0, index=z.index, dtype=int)
    sig[z >= short_thresh] = 1   # commercials heavily long → follow them
    sig[z <= long_thresh] = -1
    return sig


def load_fred_series(series_id: str) -> pd.Series | None:
    path = FRED_DIR / f"{series_id}.parquet"
    if not path.exists():
        return None
    df = pd.read_parquet(path)
    if "date" in df.columns and "value" in df.columns:
        s = pd.Series(df["value"].values, index=pd.to_datetime(df["date"]))
    else:
        s = pd.Series(df.iloc[:, 0].values, index=pd.to_datetime(df.index))
    return pd.to_numeric(s, errors="coerce").dropna().sort_index()


def zscore(s: pd.Series, window: int = 252) -> pd.Series:
    mu = s.rolling(window).mean()
    sd = s.rolling(window).std()
    return (s - mu) / sd


def build_risk_composite_weekly() -> pd.Series:
    """Same as h3_risk_composite.build_composite but resampled to weekly."""
    vix = load_fred_series("VIXCLS")
    hy = load_fred_series("BAMLH0A0HYM2")
    slope = load_fred_series("T10Y2Y")
    # DXY proxied by inverse EURUSD D1 momentum; Gold via XAU D1 — but we don't have D1 FX.
    # For weekly, we use FRED-only components. This is the core risk composite.
    dxy = load_fred_series("DGS10")  # 10yr as USD proxy (pragmatic — no DXY FRED series)
    # Fall back: build composite from what we have. If any missing, skip.
    missing = []
    if vix is None: missing.append("VIXCLS")
    if hy is None: missing.append("BAMLH0A0HYM2")
    if slope is None: missing.append("T10Y2Y")
    if missing:
        print(f"  composite missing: {missing}", flush=True)
        return pd.Series(dtype=float)

    # Daily-index alignment then standardize each
    idx = vix.index.union(hy.index).union(slope.index).sort_values()
    vix_aligned = vix.reindex(idx).ffill()
    hy_aligned = hy.reindex(idx).ffill()
    slope_aligned = slope.reindex(idx).ffill()
    composite = zscore(vix_aligned) + zscore(hy_aligned) - zscore(slope_aligned)
    # Resample to weekly (Sunday-ending)
    weekly = composite.resample("W-SUN").last().dropna()
    return weekly


def build_weekly_signal_from_threshold(weekly_composite: pd.Series,
                                        z_high: float = 1.0,
                                        bucket: str = "risk_on") -> pd.Series:
    sig = pd.Series(0, index=weekly_composite.index, dtype=int)
    if bucket == "risk_on":
        sig[weekly_composite >= z_high] = -1   # composite high → risk-off → short risk_on asset
        sig[weekly_composite <= -z_high] = 1
    else:  # risk_off
        sig[weekly_composite >= z_high] = 1
        sig[weekly_composite <= -z_high] = -1
    return sig


def build_vrp_monthly_signal(bars_monthly: pd.DataFrame, iv_id: str,
                             thresh_high: float = 1.3, thresh_low: float = 0.8) -> pd.Series | None:
    """Monthly IV/RV ratio → mean-reversion signal (vol elevated → long, depressed → short)."""
    iv = load_fred_series(iv_id)
    if iv is None:
        return None
    # Monthly realized vol of bar closes (previous month, annualized)
    logret = np.log(bars_monthly["close"] / bars_monthly["close"].shift(1))
    rv = logret.rolling(12).std() * np.sqrt(12) * 100   # 12-period (1yr monthly)
    iv_monthly = iv.resample("ME").last().reindex(bars_monthly.index).ffill()
    ratio = iv_monthly / rv
    lag = ratio.shift(1)
    sig = pd.Series(0, index=bars_monthly.index, dtype=int)
    sig[lag >= thresh_high] = 1
    sig[lag <= thresh_low] = -1
    return sig


def align_weekly_signal(weekly_sig: pd.Series, bars_weekly: pd.DataFrame) -> pd.Series:
    """Forward-fill signal on the weekly bar index."""
    if weekly_sig.empty:
        return pd.Series(0, index=bars_weekly.index, dtype=int)
    aligned = weekly_sig.reindex(bars_weekly.index.union(weekly_sig.index)).sort_index().ffill()
    return aligned.reindex(bars_weekly.index).fillna(0).astype(int)


def _evaluate(symbol: str, bars: pd.DataFrame, sig: pd.Series,
              sl_atr: float, tp_atr: float, hold_max: int,
              min_slice_bars: int = 80) -> dict:
    """min_slice_bars lowered for weekly/monthly data (default harness=500 for H1)."""
    nonzero = int((sig != 0).sum())
    if nonzero < 5:
        return {"n_sig": nonzero, "skipped": True, "reason": "n_sig<5"}
    pnls, _, folds = k_fold_signal_backtest(
        bars, sig, symbol, sl_atr=sl_atr, tp_atr=tp_atr,
        hold_max_bars=hold_max, k=3,  # K=3 for sparse weekly data
        train_frac=0.67,
        min_slice_bars=min_slice_bars,
    )
    boot = bootstrap_pf(pnls)
    return {
        "n_sig": nonzero,
        "n_trades": boot["n"],
        "pf": boot["pf"],
        "p5": boot["p5"],
        "p50": boot["p50"],
        "folds": folds,
        "pass": boot["n"] >= MIN_N and boot["p5"] >= MIN_FLOOR,
    }


def run_cot_weekly() -> list[dict]:
    out = []
    print("=== COT weekly ===", flush=True)
    # Universe: every symbol with a COT parquet and a weekly-aggregated bar set
    targets = FX_SYMBOLS + METAL_SYMBOLS + ["BTCUSD"]
    for sym in targets:
        sig_weekly_raw = load_cot_weekly_zscore(sym)
        if sig_weekly_raw.empty:
            continue
        h1 = _load_bars(sym, "H1")
        if h1 is None:
            h1 = _load_bars(sym, "H4")
        if h1 is None:
            continue
        weekly = aggregate_weekly(h1)
        if len(weekly) < 50:
            continue
        sig = align_weekly_signal(sig_weekly_raw, weekly)
        r = _evaluate(sym, weekly, sig, sl_atr=SL_ATR, tp_atr=TP_ATR, hold_max=HOLD_MAX_WEEKS)
        if r.get("skipped"):
            print(f"  {sym}: skipped ({r.get('reason')})", flush=True)
            continue
        row = {"hypothesis": "cot_weekly", "symbol": sym, **r}
        out.append(row)
        print(f"  {sym}: n={r['n_trades']} PF={r['pf']} floor={r['p5']} pass={r['pass']}", flush=True)
    return out


def run_risk_weekly() -> list[dict]:
    out = []
    print("=== Risk composite weekly ===", flush=True)
    composite = build_risk_composite_weekly()
    if composite.empty:
        print("  composite empty — skipping", flush=True)
        return out
    # Test the same buckets as h3
    TEST = [
        ("AUDUSD", "risk_on"),
        ("NZDUSD", "risk_on"),
        ("XAUUSD", "risk_on"),
        ("BTCUSD", "risk_on"),
        ("ETHUSD", "risk_on"),
        ("USDJPY", "risk_off"),
    ]
    for sym, bucket in TEST:
        h1 = _load_bars(sym, "H1")
        if h1 is None:
            h1 = _load_bars(sym, "H4")
        if h1 is None:
            continue
        weekly = aggregate_weekly(h1)
        if len(weekly) < 50:
            continue
        sig_raw = build_weekly_signal_from_threshold(composite, bucket=bucket)
        sig = align_weekly_signal(sig_raw, weekly)
        r = _evaluate(sym, weekly, sig, sl_atr=SL_ATR, tp_atr=TP_ATR, hold_max=HOLD_MAX_WEEKS)
        if r.get("skipped"):
            print(f"  {sym} {bucket}: skipped ({r.get('reason')})", flush=True)
            continue
        row = {"hypothesis": "risk_weekly", "symbol": sym, "variant": bucket, **r}
        out.append(row)
        print(f"  {sym} {bucket}: n={r['n_trades']} PF={r['pf']} floor={r['p5']} pass={r['pass']}", flush=True)
    return out


def run_vrp_monthly() -> list[dict]:
    out = []
    print("=== VRP monthly (IV/RV mean-reversion) ===", flush=True)
    PAIRS = [
        ("XAUUSD", "GVZCLS"),
        ("EURUSD", "VIXCLS"),   # VIX as coarse FX IV proxy
        ("BTCUSD", "VIXCLS"),
    ]
    for sym, iv_id in PAIRS:
        h1 = _load_bars(sym, "H1")
        if h1 is None:
            h1 = _load_bars(sym, "H4")
        if h1 is None:
            continue
        monthly = aggregate_monthly(h1)
        if len(monthly) < 30:
            continue
        sig = build_vrp_monthly_signal(monthly, iv_id)
        if sig is None:
            continue
        r = _evaluate(sym, monthly, sig, sl_atr=SL_ATR, tp_atr=TP_ATR, hold_max=HOLD_MAX_MONTHS)
        if r.get("skipped"):
            print(f"  {sym} {iv_id}: skipped ({r.get('reason')})", flush=True)
            continue
        row = {"hypothesis": "vrp_monthly", "symbol": sym, "variant": iv_id, **r}
        out.append(row)
        print(f"  {sym} {iv_id}: n={r['n_trades']} PF={r['pf']} floor={r['p5']} pass={r['pass']}", flush=True)
    return out


def write_report(all_results: list[dict], out_path: Path) -> None:
    passers = [r for r in all_results if r.get("pass")]
    lines = [
        "# Track 3 — Weekly/monthly timeframe re-test (2026-04-17)",
        "",
        "## Question",
        "",
        "Does the same hypothesis (COT / risk composite / VRP) show edge when tested at",
        "its NATURAL frequency (weekly for COT, weekly composite, monthly for VRP IV/RV)",
        "where the cost-to-expected-move ratio is much smaller than H1/H4?",
        "",
        "## Method",
        "",
        "- Aggregate H1 parquets → weekly (W-SUN) or monthly (ME) OHLCV.",
        "- Build signals at that frequency (no intraday gating).",
        "- K=3 walk-forward bootstrap (K=5 leaves too few trades per fold at weekly).",
        "- Standard retail cost assumptions — this test is timeframe effect, not cost effect.",
        f"- Promotion gate: n ≥ {MIN_N} and 90% CI floor ≥ {MIN_FLOOR}.",
        f"- ATR SL={SL_ATR}·ATR, TP={TP_ATR}·ATR.",
        "",
        f"## Results ({len(all_results)} cells tested)",
        "",
        f"- **Passers (n≥{MIN_N} AND floor≥{MIN_FLOOR}): {len(passers)}**",
        "",
    ]

    if passers:
        lines.append("### Passers")
        lines.append("")
        lines.append("| Hypothesis | Symbol | Variant | n | PF | Floor |")
        lines.append("|---|---|---|---|---|---|")
        for r in passers:
            lines.append(f"| {r['hypothesis']} | {r['symbol']} | {r.get('variant','')} | "
                         f"{r['n_trades']} | {r['pf']} | **{r['p5']}** |")
        lines.append("")
        lines.append("These candidates would next need: out-of-sample validation, slippage")
        lines.append("stress test, and an execution plan compatible with weekly/monthly bars.")
    else:
        lines.append("### No passers")
        lines.append("")
        lines.append("The same hypotheses fail at their natural frequency too.")
        lines.append("Combined with H1/H4 kills (55 cells) and regime cells (48 cells), this")
        lines.append("is a comprehensive negative result: no tested signal family carries edge")
        lines.append("at any tested timeframe.")
        lines.append("")
        lines.append("**Track 3 KILL.**")

    lines += [
        "",
        "## Full table",
        "",
        "| Hypothesis | Symbol | Variant | n_sig | n_trades | PF | Floor | Pass |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in sorted(all_results, key=lambda x: -x["p5"]):
        lines.append(
            f"| {r['hypothesis']} | {r['symbol']} | {r.get('variant','')} | "
            f"{r['n_sig']} | {r['n_trades']} | {r['pf']} | {r['p5']} | "
            f"{'✅' if r.get('pass') else ''} |"
        )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"\nReport written: {out_path}", flush=True)


def main() -> int:
    all_results: list[dict] = []
    for runner in (run_cot_weekly, run_risk_weekly, run_vrp_monthly):
        try:
            all_results.extend(runner())
        except Exception as e:
            print(f"  ERROR in {runner.__name__}: {e}", flush=True)
            import traceback; traceback.print_exc()

    out_json = ROOT / "data" / "track3_weekly_results.json"
    out_json.write_text(json.dumps(all_results, default=str, indent=2), encoding="utf-8")
    print(f"\nSaved raw results: {out_json}", flush=True)

    report = ROOT / "tasks" / "track3_results_2026-04-17.md"
    write_report(all_results, report)

    passers = [r for r in all_results if r.get("pass")]
    print(f"\nPassers: {len(passers)} / {len(all_results)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
