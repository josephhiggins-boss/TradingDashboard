"""Verify XAUUSD DELTA20_ER entries don't overlap with the existing XAUUSD
MTF_Pullback strategy (both ship on XAUUSD; diversification must be real).

Fires advisor-specified check: count DELTA entries within +/-2 bars of any
MTF_Pullback entry in the OOS window. If overlap > 30%, skip promotion.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.chdir(str(ROOT))

from forextrader.config import load_config
from forextrader import mt5_bridge
from forextrader.backtester import _precompute, _scan_signals, compute_h4_trend_for_h1
from forextrader.strategies import MTFPullback
from forextrader.strategies_oxford import DeltaER

BARS_H1 = 20000
BARS_H4 = 5000
TRAIN_RATIO = 0.67


def main() -> int:
    cfg = load_config()
    if not mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path):
        print("FATAL: MT5 connect failed")
        return 1

    mt5_bridge.symbol_select("XAUUSD")
    h1 = mt5_bridge.get_rates("XAUUSD", "H1", BARS_H1)
    h4 = mt5_bridge.get_rates("XAUUSD", "H4", BARS_H4)
    mt5_bridge.disconnect()

    split = int(len(h1) * TRAIN_RATIO)
    h1_oos = h1.iloc[split:]
    h4_split = int(len(h4) * TRAIN_RATIO)
    h4_oos = h4.iloc[h4_split:]

    pc = _precompute(h1_oos)

    mtf = MTFPullback(
        rsi_low=25.0, rsi_high=60.0, pullback_atr_dist=1.0,
        sl_atr=1.5, tp_atr=4.0, trailing=False, allowed_symbols=["XAUUSD"],
    )
    h4_trend = compute_h4_trend_for_h1(h4_oos, pc)
    pc.attrs["h4_trend"] = h4_trend

    delta = DeltaER(
        er_w=10, er_high=0.30, er_low=0.10, sl_atr=1.5, tp_atr=3.0,
        allowed_symbols=["XAUUSD"],
    )

    mtf_sigs = _scan_signals(pc, mtf, "XAUUSD")
    delta_sigs = _scan_signals(pc, delta, "XAUUSD")

    mtf_idx = {i for i, _ in mtf_sigs}
    delta_idx = [i for i, _ in delta_sigs]

    print(f"OOS window: {pc.index[0]} -> {pc.index[-1]} ({len(pc)} H1 bars)")
    print(f"MTF_Pullback XAUUSD entries: {len(mtf_sigs)}")
    print(f"DELTA20_ER XAUUSD entries: {len(delta_sigs)}")

    overlap = 0
    for i in delta_idx:
        if any(abs(i - j) <= 2 for j in mtf_idx):
            overlap += 1

    pct = (overlap / len(delta_idx) * 100) if delta_idx else 0.0
    print(f"\nDELTA entries within +/-2 bars of an MTF entry: {overlap}/{len(delta_idx)} ({pct:.1f}%)")
    if pct > 30:
        print("  FAIL: correlation too high, skip promotion")
        return 2
    print("  PASS: correlation acceptable, DELTA20_ER XAUUSD adds diversified edge")
    return 0


if __name__ == "__main__":
    sys.exit(main())
