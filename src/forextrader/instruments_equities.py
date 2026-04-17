"""Cost + pip-size model for equities and US index CFDs.

Point size for most US equities is $0.01 (regular-hours NBBO is quoted in
cents). Cost per trade is modelled as spread + slippage in "pips" where
1 pip = 1 point = $0.01. Per-share costs rather than per-lot.

These are paper-trade assumptions — the agent has no real execution bridge
for equities; positions are marked to yfinance daily close.
"""

from __future__ import annotations


# Typical bid/ask spread in cents during regular US hours.
_EQUITY_SPREAD_CENTS: dict[str, float] = {
    "SPY": 1.0, "QQQ": 1.0,
    "AAPL": 1.0, "MSFT": 1.0, "GOOGL": 2.0, "AMZN": 2.0,
    "NVDA": 2.0, "TSLA": 3.0, "META": 2.0,
}
_EQUITY_SLIPPAGE_CENTS: float = 1.0

_INDEX_SPREAD_PIPS: dict[str, float] = {
    "US30": 2.0, "US500": 0.5, "NAS100": 1.5,
}


def is_equity_symbol(symbol: str) -> bool:
    return symbol.upper() in _EQUITY_SPREAD_CENTS


def is_index_symbol(symbol: str) -> bool:
    return symbol.upper() in _INDEX_SPREAD_PIPS


def equity_pip_size(symbol: str) -> float:
    """1 pip = $0.01 for listed US equities."""
    return 0.01


def equity_total_cost_pips(symbol: str) -> float:
    """Round-trip spread + slippage in pips (where pip = $0.01)."""
    s = symbol.upper()
    if s in _EQUITY_SPREAD_CENTS:
        return _EQUITY_SPREAD_CENTS[s] + _EQUITY_SLIPPAGE_CENTS
    if s in _INDEX_SPREAD_PIPS:
        return _INDEX_SPREAD_PIPS[s] + 0.5
    return 2.0


def equity_contract_size(symbol: str) -> float:
    """1 share per "lot" for equities; 1 contract = 1 point for indices."""
    return 1.0


__all__ = [
    "is_equity_symbol", "is_index_symbol",
    "equity_pip_size", "equity_total_cost_pips", "equity_contract_size",
]
