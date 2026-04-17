"""Track 2: re-run killed hypotheses H1-H5 with ECN cost assumptions.

Imports signal-building helpers from each h*_*.py and runs the same harness
with cost_pips from `forextrader.instruments_ecn`. Records which (hypothesis,
symbol, variant) cells flip from FAIL to PASS under lower costs.

Output:
  data/track2_ecn_results.json
  tasks/track2_results_2026-04-17.md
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

from research_harness import (  # type: ignore  # noqa: E402
    bootstrap_pf,
    k_fold_signal_backtest,
)

from forextrader.instruments_ecn import get_total_cost_pips_ecn  # type: ignore  # noqa: E402
from forextrader.instruments import get_total_cost_pips as get_total_cost_pips_standard  # type: ignore  # noqa: E402


def _load_hypothesis(name: str):
    """Load h*_*.py as a module without running its main()."""
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _run_variant(
    symbol: str,
    bars: pd.DataFrame,
    signal: pd.Series,
    hold_max: int,
    sl_atr: float,
    tp_atr: float,
) -> dict:
    """Run harness twice (standard + ECN) for one (symbol, variant)."""
    nonzero = int((signal != 0).sum())
    if nonzero < 30:
        return {"n_sig": nonzero, "skipped": True}

    std_cost = get_total_cost_pips_standard(symbol)
    ecn_cost = get_total_cost_pips_ecn(symbol)

    # Standard (sanity — should match prior kill reports)
    std_pnls, _, _ = k_fold_signal_backtest(
        bars, signal, symbol,
        sl_atr=sl_atr, tp_atr=tp_atr,
        hold_max_bars=hold_max, cost_pips=std_cost,
    )
    std_boot = bootstrap_pf(std_pnls)

    # ECN
    ecn_pnls, _, _ = k_fold_signal_backtest(
        bars, signal, symbol,
        sl_atr=sl_atr, tp_atr=tp_atr,
        hold_max_bars=hold_max, cost_pips=ecn_cost,
    )
    ecn_boot = bootstrap_pf(ecn_pnls)

    return {
        "n_sig": nonzero,
        "std_cost_pips": round(std_cost, 2),
        "ecn_cost_pips": round(ecn_cost, 2),
        "std": std_boot,
        "ecn": ecn_boot,
        "flipped": ecn_boot["n"] >= 30 and ecn_boot["p5"] >= 1.0
                   and not (std_boot["n"] >= 30 and std_boot["p5"] >= 1.0),
        "ecn_pass": ecn_boot["n"] >= 30 and ecn_boot["p5"] >= 1.0,
    }


def run_h1_cot() -> list[dict]:
    """Replicate h1_cot.py's actual variant gates (RSI pullback on H1, EMA20 trend on H4).
    Using the z52-column signal per the original kill report."""
    mod = _load_hypothesis("h1_cot")
    out = []
    print("=== H1: COT positioning ===", flush=True)
    for sym in mod.SYMBOLS:
        cot = mod.load_cot(sym)
        if cot is None or cot.empty:
            continue
        sig_daily = mod.cot_signal_daily(cot, z_col="comm_net_z52")
        if sig_daily.empty:
            continue

        # Variant: h1_pullback (COT z-filter + RSI14<30/>70)
        h1 = mod.load_bars(sym, "H1")
        if h1 is not None:
            sig_h1 = mod.align_signal_to_bars(sig_daily, h1)
            closes = h1["close"]
            delta = closes.diff()
            gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
            loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
            rs = gain / loss.replace(0, np.nan)
            rsi = 100 - 100 / (1 + rs)
            gated = pd.Series(0, index=h1.index, dtype=int)
            gated[(sig_h1 > 0) & (rsi < 30)] = 1
            gated[(sig_h1 < 0) & (rsi > 70)] = -1
            r = _run_variant(sym, h1, gated, mod.HOLD_MAX_H1, mod.SL_ATR, mod.TP_ATR)
            if not r.get("skipped"):
                row = {"hypothesis": "H1_cot", "symbol": sym, "variant": "h1_pullback", **r}
                out.append(row)
                print(f"  {sym} h1_pullback: std_p5={r['std']['p5']} ecn_p5={r['ecn']['p5']} "
                      f"n={r['ecn']['n']} flipped={r['flipped']}", flush=True)

        # Variant: h4_trend (COT z-filter + close vs EMA20)
        h4 = mod.load_bars(sym, "H4")
        if h4 is not None:
            sig_h4 = mod.align_signal_to_bars(sig_daily, h4)
            ema = h4["close"].ewm(span=20, adjust=False).mean()
            gated = pd.Series(0, index=h4.index, dtype=int)
            gated[(sig_h4 > 0) & (h4["close"] > ema)] = 1
            gated[(sig_h4 < 0) & (h4["close"] < ema)] = -1
            r = _run_variant(sym, h4, gated, mod.HOLD_MAX_H4, mod.SL_ATR, mod.TP_ATR)
            if not r.get("skipped"):
                row = {"hypothesis": "H1_cot", "symbol": sym, "variant": "h4_trend", **r}
                out.append(row)
                print(f"  {sym} h4_trend: std_p5={r['std']['p5']} ecn_p5={r['ecn']['p5']} "
                      f"n={r['ecn']['n']} flipped={r['flipped']}", flush=True)
    return out


def run_h2_vrp() -> list[dict]:
    mod = _load_hypothesis("h2_vrp")
    out = []
    print("=== H2: VRP (IV/RV contrarian) ===", flush=True)
    fred_dir = ROOT / "data" / "fred"
    for sym, iv_id, tf in mod.PAIRS:
        bars = mod.load_bars(sym, tf)
        if bars is None:
            continue
        iv_path = fred_dir / f"{iv_id}.parquet"
        if not iv_path.exists():
            print(f"  {sym}/{iv_id}: no FRED parquet", flush=True)
            continue
        iv_df = pd.read_parquet(iv_path)
        iv = pd.Series(iv_df.iloc[:, 0].values, index=pd.to_datetime(iv_df.index))
        sig, _ = mod.build_signal(bars, iv)
        hold = mod.HOLD_MAX_H4 if tf == "H4" else mod.HOLD_MAX_D1
        r = _run_variant(sym, bars, sig, hold, mod.SL_ATR, mod.TP_ATR)
        if r.get("skipped"):
            continue
        row = {"hypothesis": "H2_vrp", "symbol": sym, "variant": f"{iv_id}_{tf}", **r}
        out.append(row)
        print(f"  {sym} {iv_id}/{tf}: std_p5={r['std']['p5']} ecn_p5={r['ecn']['p5']} "
              f"n={r['ecn']['n']} flipped={r['flipped']}", flush=True)
    return out


def run_h3_risk() -> list[dict]:
    mod = _load_hypothesis("h3_risk_composite")
    out = []
    print("=== H3: Risk composite ===", flush=True)
    composite = mod.build_composite()
    if composite is None or composite.empty:
        print("  composite empty — skipping", flush=True)
        return out

    # Test set from h3 (risk-on / risk-off buckets)
    TEST = [
        ("AUDUSD", "H4", "risk_on"),
        ("NZDUSD", "H4", "risk_on"),
        ("XAUUSD", "H4", "risk_on"),
        ("BTCUSD", "H4", "risk_on"),
        ("ETHUSD", "H4", "risk_on"),
        ("USDJPY", "H4", "risk_off"),
    ]
    Z_HIGH = 1.0

    for sym, tf, bucket in TEST:
        bars = mod.load_bars(sym, tf)
        if bars is None:
            continue
        comp = composite.shift(1)  # lag 1 bar
        comp_bars = comp.reindex(bars.index.union(comp.index)).sort_index().ffill().reindex(bars.index)
        sig = pd.Series(0, index=bars.index, dtype=int)
        if bucket == "risk_on":
            # composite high → risk-off sentiment, bearish risk-on assets
            sig[comp_bars >= Z_HIGH] = -1
            sig[comp_bars <= -Z_HIGH] = 1
        else:
            sig[comp_bars >= Z_HIGH] = 1  # USDJPY as risk-off asset
            sig[comp_bars <= -Z_HIGH] = -1
        r = _run_variant(sym, bars, sig, hold_max=30, sl_atr=1.5, tp_atr=3.0)
        if r.get("skipped"):
            continue
        row = {"hypothesis": "H3_risk", "symbol": sym, "variant": bucket, **r}
        out.append(row)
        print(f"  {sym} {bucket}: std_p5={r['std']['p5']} ecn_p5={r['ecn']['p5']} "
              f"n={r['ecn']['n']} flipped={r['flipped']}", flush=True)
    return out


def run_h4_session() -> list[dict]:
    mod = _load_hypothesis("h4_session")
    out = []
    print("=== H4: Session momentum ===", flush=True)
    SYMBOLS = ["EURUSD", "GBPUSD", "USDJPY", "USDCHF", "EURGBP", "AUDNZD", "XAUUSD", "XAGUSD"]
    for sym in SYMBOLS:
        h1 = mod.load_h1(sym)
        if h1 is None:
            continue
        for variant, builder in (
            ("london_breakout", mod.build_london_breakout),
            ("ny_momentum", mod.build_ny_momentum),
            ("overnight_fade", mod.build_overnight_fade),
        ):
            sig = builder(h1)
            r = _run_variant(sym, h1, sig, hold_max=24, sl_atr=1.5, tp_atr=3.0)
            if r.get("skipped"):
                continue
            row = {"hypothesis": "H4_session", "symbol": sym, "variant": variant, **r}
            out.append(row)
            print(f"  {sym} {variant}: std_p5={r['std']['p5']} ecn_p5={r['ecn']['p5']} "
                  f"n={r['ecn']['n']} flipped={r['flipped']}", flush=True)
    return out


def run_h5_funding() -> list[dict]:
    mod = _load_hypothesis("h5_crypto_funding")
    out = []
    print("=== H5: Crypto funding ===", flush=True)
    for spot_sym, perp_sym in mod.SYMBOLS:
        funding = mod.fetch_funding(perp_sym)
        if funding.empty:
            continue
        bars = mod.load_bars_h4(spot_sym)
        if bars is None:
            continue
        sig, _ = mod.build_funding_signal(bars, funding)
        r = _run_variant(spot_sym, bars, sig, hold_max=mod.HOLD_H4, sl_atr=mod.SL_ATR, tp_atr=mod.TP_ATR)
        if r.get("skipped"):
            continue
        row = {"hypothesis": "H5_funding", "symbol": spot_sym, "variant": "contrarian", **r}
        out.append(row)
        print(f"  {spot_sym}: std_p5={r['std']['p5']} ecn_p5={r['ecn']['p5']} "
              f"n={r['ecn']['n']} flipped={r['flipped']}", flush=True)
    return out


def write_report(all_results: list[dict], out_path: Path) -> None:
    flipped = [r for r in all_results if r.get("flipped")]
    ecn_pass = [r for r in all_results if r.get("ecn_pass")]

    lines = [
        "# Track 2 — ECN cost re-run (2026-04-17)",
        "",
        "## Question",
        "",
        "Do any of the H1-H5 killed cells pass the promotion gate (n≥30 AND 90%-CI floor≥1.0)",
        "when re-run with ECN raw-spread cost assumptions instead of standard retail spreads?",
        "",
        "## Method",
        "",
        "- Same harness (`scripts/research_harness.py`) with new optional `cost_pips` param.",
        "- ECN costs from `src/forextrader/instruments_ecn.py` (IC Markets / Pepperstone style).",
        "- Every (hypothesis, symbol, variant) cell re-run twice: standard and ECN. Both PF CIs logged.",
        "- Flipped = ECN pass AND standard fail.",
        "",
        "## Cost-regime summary",
        "",
        "| Symbol | Standard (pips) | ECN (pips) | Reduction |",
        "|---|---|---|---|",
    ]
    seen_symbols = set()
    for r in all_results:
        s = r["symbol"]
        if s in seen_symbols:
            continue
        seen_symbols.add(s)
        std = r["std_cost_pips"]
        ecn = r["ecn_cost_pips"]
        red = (1 - ecn / std) * 100 if std else 0
        lines.append(f"| {s} | {std} | {ecn} | {red:.0f}% |")

    lines += [
        "",
        f"## Results ({len(all_results)} cells re-run)",
        "",
        f"- **Flipped to PASS under ECN costs: {len(flipped)}**",
        f"- Already-passing cells (neither run should have any): {len(ecn_pass) - len(flipped)}",
        "",
    ]

    if flipped:
        lines.append("### Flipped cells")
        lines.append("")
        lines.append("| Hypothesis | Symbol | Variant | n | Std floor | ECN floor | ECN PF |")
        lines.append("|---|---|---|---|---|---|---|")
        for r in flipped:
            lines.append(f"| {r['hypothesis']} | {r['symbol']} | {r['variant']} | "
                         f"{r['ecn']['n']} | {r['std']['p5']} | **{r['ecn']['p5']}** | {r['ecn']['pf']} |")
        lines.append("")
        lines.append("**Note:** These results are conditional on actually executing at ECN raw-spread")
        lines.append("costs. Switching brokers from the current retail setup is a real operational change")
        lines.append("with its own risks (platform quality, deposit trust, slippage under stress).")
    else:
        lines.append("### No flips")
        lines.append("")
        lines.append("No (hypothesis, symbol, variant) cell passes the promotion gate even at ECN costs.")
        lines.append("The cost structure is not the binding constraint — these signals have no edge")
        lines.append("sufficient to clear the 1.0 floor under any realistic broker cost tier.")
        lines.append("")
        lines.append("**Track 2 KILL — cost is not what's killing the signals.**")

    lines += [
        "",
        "## Full table (all cells)",
        "",
        "| Hypothesis | Symbol | Variant | n | Std PF | Std floor | ECN PF | ECN floor | Flipped? |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in sorted(all_results, key=lambda x: -x["ecn"]["p5"]):
        flipped_mark = "✅" if r.get("flipped") else ("—" if r.get("ecn_pass") else "")
        lines.append(
            f"| {r['hypothesis']} | {r['symbol']} | {r['variant']} | "
            f"{r['ecn']['n']} | {r['std']['pf']} | {r['std']['p5']} | "
            f"{r['ecn']['pf']} | {r['ecn']['p5']} | {flipped_mark} |"
        )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"\nReport written: {out_path}", flush=True)


def main() -> int:
    all_results: list[dict] = []
    for runner in (run_h1_cot, run_h2_vrp, run_h3_risk, run_h4_session, run_h5_funding):
        try:
            all_results.extend(runner())
        except Exception as e:
            print(f"  ERROR in {runner.__name__}: {e}", flush=True)
            import traceback; traceback.print_exc()

    out_json = ROOT / "data" / "track2_ecn_results.json"
    out_json.write_text(json.dumps(all_results, default=str, indent=2), encoding="utf-8")
    print(f"\nSaved raw results: {out_json}", flush=True)

    report = ROOT / "tasks" / "track2_results_2026-04-17.md"
    write_report(all_results, report)

    flipped = [r for r in all_results if r.get("flipped")]
    print(f"\nFlipped to PASS at ECN costs: {len(flipped)} / {len(all_results)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
