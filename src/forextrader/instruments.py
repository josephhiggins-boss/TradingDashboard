"""Instrument-specific constants: pip sizes, contract sizes, pip values, spreads."""

from __future__ import annotations


# Typical spreads in pips for each instrument (during London/NY session).
# These are conservative estimates -- actual spreads vary by broker and time of day.
_TYPICAL_SPREADS: dict[str, float] = {
    "EURUSD": 1.2,
    "GBPUSD": 1.8,
    "USDJPY": 1.5,
    "AUDUSD": 1.4,
    "NZDUSD": 2.0,
    "USDCAD": 2.0,
    "USDCHF": 1.8,
    "XAUUSD": 3.5,
    "XAGUSD": 3.0,
    "BTCUSD": 25.0,
    "ETHUSD": 15.0,
    # "SOLUSD": 1.5,  # backtest 2026-04: not profitable — revisit if vol/spread improves
    "NAS100": 1.5,
    "US30": 2.0,
}

# Slippage estimate in pips (added on top of spread)
_SLIPPAGE_PIPS: float = 0.5


def get_spread_pips(symbol: str) -> float:
    """Return typical spread in pips for a symbol."""
    return _TYPICAL_SPREADS.get(symbol.upper(), 2.0)


def get_total_cost_pips(symbol: str) -> float:
    """Spread + slippage in pips. This is deducted from every backtest trade."""
    return get_spread_pips(symbol) + _SLIPPAGE_PIPS


def is_crypto_symbol(symbol: str) -> bool:
    """True for crypto CFD symbols (BTC/ETH and similar quote conventions)."""
    s = symbol.upper()
    return "BTC" in s or "ETH" in s or "SOL" in s


def get_pip_size(symbol: str) -> float:
    """Return the pip size for a given symbol (price change per 1 pip)."""
    s = symbol.upper()
    if "XAU" in s:
        return 0.10
    if "XAG" in s:
        return 0.010
    if s in ("NAS100", "UK100", "US30", "DE40", "JP225"):
        return 1.0
    if "BTC" in s or "ETH" in s or "SOL" in s:
        return 1.0
    if "JPY" in s:
        return 0.01
    return 0.0001


def get_contract_size(symbol: str) -> float:
    """Standard contract size used for demo position sizing."""
    s = symbol.upper()
    if "XAU" in s:
        return 100.0       # 100 troy ounces
    if "XAG" in s:
        return 5000.0      # 5000 troy ounces
    if s in ("NAS100", "UK100", "US30", "DE40", "JP225"):
        return 1.0         # 1 contract = 1 index point
    if "BTC" in s:
        return 1.0
    if "ETH" in s:
        return 1.0
    if "SOL" in s:
        return 1.0
    return 100_000.0       # standard forex lot


def pip_value_per_lot(symbol: str) -> float:
    """
    Approximate USD value of 1 pip move for 1 standard lot.
    Used for demo equity tracking.
    """
    s = symbol.upper()
    if "XAU" in s:
        return 10.0        # 100 oz * $0.10 pip
    if "XAG" in s:
        return 50.0        # 5000 oz * $0.01 pip
    if s == "NAS100":
        return 1.0         # $1 per point per contract
    if s in ("UK100", "DE40", "JP225"):
        return 1.0
    if "BTC" in s or "ETH" in s or "SOL" in s:
        return 1.0         # ~$1 per $1 price move per 1 unit (verify vs broker contract)
    if "JPY" in s:
        return 1000.0 * 0.01  # ~$10 per pip (approx at USDJPY~100)
    return 10.0             # standard forex: 100k * 0.0001 = $10
