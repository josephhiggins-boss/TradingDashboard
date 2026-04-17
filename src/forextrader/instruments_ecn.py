"""ECN raw-spread cost model (Track 2, 2026-04-17).

Estimated from IC Markets / Pepperstone raw-spread advertising + user plan doc.
Used ONLY by Track 2 re-runs to test whether lower execution costs flip any
killed candidate to PASS. NOT the production cost model — that stays
instruments._TYPICAL_SPREADS.
"""

from __future__ import annotations


_ECN_SPREADS_PIPS: dict[str, float] = {
    # FX majors — ECN raw 0.0-0.4 pip average, use midpoint of plan doc range.
    "EURUSD": 0.5,
    "GBPUSD": 0.7,
    "USDJPY": 0.6,
    "AUDUSD": 0.8,
    "NZDUSD": 1.0,
    "USDCAD": 0.8,
    "USDCHF": 1.0,
    # FX crosses
    "EURGBP": 1.2,
    "EURJPY": 1.0,
    "GBPJPY": 1.5,
    "AUDJPY": 1.4,
    "NZDJPY": 1.6,
    "AUDNZD": 1.5,
    # Metals — ECN XAU typically 1.5-2.5 pips
    "XAUUSD": 2.0,
    "XAGUSD": 1.5,
    # Commodities (no ECN-specific estimate, keep static at a 50% discount from standard)
    "XPTUSD": 15.0,
    "WTIUSD": 2.0,
    "CUUSD": 15.0,
    # Crypto: Binance VIP tier ad-valorem 0.06-0.08% taker × 2 round-trip.
    # Using VIP-3 style 0.05% taker → 0.10% round-trip. Same pip-per-unit logic as
    # instruments.py: ad-valorem on typical price ranges.
    #   BTC ~$60k × 0.001 = $60 = 60 pips. Use 40 (VIP discount vs 60 standard).
    #   ETH ~$3k × 0.001 = $3 = 3 pips. Use 2.5 (vs 4 standard).
    #   SOL ~$150 × 0.001 = $0.15 ≈ 0.15 pips. Use 0.2 (vs 0.3 standard).
    "BTCUSD": 40.0,
    "ETHUSD": 2.5,
    "SOLUSD": 0.2,
}

# ECN slippage is also lower (tighter market, deeper book)
_ECN_SLIPPAGE_PIPS: float = 0.2


def get_ecn_spread_pips(symbol: str) -> float:
    return _ECN_SPREADS_PIPS.get(symbol.upper(), 1.0)


def get_total_cost_pips_ecn(symbol: str) -> float:
    return get_ecn_spread_pips(symbol) + _ECN_SLIPPAGE_PIPS


__all__ = ["get_ecn_spread_pips", "get_total_cost_pips_ecn"]
