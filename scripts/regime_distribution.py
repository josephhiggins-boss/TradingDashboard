"""Per-symbol per-timeframe regime histogram over 22yr Dukascopy history.

Sanity check for Phase B: every regime should have >= 2000 bars per symbol,
otherwise n dilution makes regime-segmented bootstrap useless.
"""

from __future__ import annotations

import json
import os
import sys
from collections import Counter
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.chdir(str(ROOT))

from forextrader.regime import RegimeDetector, RegimeExt

MIN_BARS_PER_REGIME = 2000
DATA_DIR = Path("data/dukascopy")

# Symbols + TFs Phase B will touch. D1 carry pairs flagged for low-confidence warning.
SCOPE = [
    ("XAUUSD", "H1"),
    ("XAUUSD", "H4"),
    ("EURUSD", "H1"),
    ("EURUSD", "H4"),
    ("GBPUSD", "H1"),
    ("GBPUSD", "H4"),
    ("USDJPY", "H1"),
    ("USDJPY", "H4"),
    ("AUDUSD", "H4"),
    ("NZDUSD", "H4"),
    ("EURGBP", "H1"),
    ("AUDNZD", "H1"),
    ("USDCHF", "H1"),
    ("AUDJPY", "D1"),  # low-confidence flag
    ("NZDJPY", "D1"),  # low-confidence flag
]


def load_df(symbol: str, tf: str) -> pd.DataFrame | None:
    path = DATA_DIR / f"{symbol}_{tf}.parquet"
    if not path.exists():
        return None
    df = pd.read_parquet(path).sort_index()
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    return df


def main() -> int:
    detector = RegimeDetector()
    results: list[dict] = []
    all_regimes = list(RegimeExt)

    print(
        f"{'Symbol':8s} {'TF':4s} {'bars':>7s}  " +
        "  ".join(f"{r.value[:18]:>18s}" for r in all_regimes)
    )
    print("-" * (8 + 4 + 7 + 2 + (20 * len(all_regimes))))

    warnings: list[str] = []
    for symbol, tf in SCOPE:
        df = load_df(symbol, tf)
        if df is None:
            print(f"{symbol:8s} {tf:4s}  (missing)")
            continue

        tags = detector.tag_series(df)
        hist = Counter(tags)
        counts = {r.value: hist.get(r, 0) for r in all_regimes}
        total = len(df)

        row = {
            "symbol": symbol,
            "tf": tf,
            "bars": total,
            "date_range": [str(df.index[0]), str(df.index[-1])],
            "counts": counts,
        }
        results.append(row)

        cells = "  ".join(f"{counts[r.value]:>18d}" for r in all_regimes)
        print(f"{symbol:8s} {tf:4s} {total:>7d}  {cells}")

        is_daily = tf == "D1"
        threshold = 300 if is_daily else MIN_BARS_PER_REGIME
        for r in all_regimes:
            if counts[r.value] < threshold:
                warnings.append(
                    f"{symbol} {tf}: regime {r.value} has only {counts[r.value]} bars "
                    f"(< {threshold} threshold{' — D1 low-confidence flag' if is_daily else ''})"
                )

    out = Path("data/regime_distribution.json")
    out.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"\nSaved {len(results)} rows to {out}")

    if warnings:
        print("\nWARNINGS (thin regime buckets):")
        for w in warnings:
            print(f"  - {w}")
    else:
        print("\nAll regimes have sufficient bars per symbol.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
