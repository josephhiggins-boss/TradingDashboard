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
    # Commodity transfer (2026-04-16). Dukascopy-level spreads; +0.5 slippage added
    # by get_total_cost_pips. Calibrated against XAU's 3.5-pip methodology.
    #   XPTUSD ~$2090, pip=0.10, Dukascopy $2-4/oz spread  → 30 pips.
    #   WTIUSD ~$97,   pip=0.01, Dukascopy $0.03-0.05 spread → 4 pips.
    #   CUUSD  ~$6.0,  pip=0.0001, Dukascopy $0.003-0.005/lb → 30 pips.
    "XPTUSD": 30.0,
    "WTIUSD": 4.0,
    "CUUSD":  30.0,
    # Crypto via Binance Futures: ad-valorem 0.04% taker × 2 (round-trip) of price.
    # Conservative static estimates that cover typical price ranges:
    #   BTCUSD ≈ $60k * 0.0008 = $48 ≈ 48 pips (pip=$1). Use 60 to cover $75k.
    #   ETHUSD ≈ $3k  * 0.0008 = $2.4 ≈ 2.4 pips. Use 4 to cover $4500.
    #   SOLUSD ≈ $150 * 0.0008 = $0.12 ≈ 0.12 pips. Use 0.3 to cover $300.
    # See lessons in memory/project_forextrader.md re: ad-valorem fix 2026-04-14.
    "BTCUSD": 60.0,
    "ETHUSD": 4.0,
    "SOLUSD": 0.3,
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
    if "XPT" in s:
        return 0.10      # platinum ~$2090, 3 decimals (2089.169)
    if "WTI" in s:
        return 0.01      # crude oil ~$97, 3 decimals (97.505)
    if s == "CUUSD":
        return 0.0001    # copper ~$6/lb, 4 decimals (6.0069)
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
    if "XPT" in s:
        return 100.0       # 100 troy ounces (match XAU convention)
    if "WTI" in s:
        return 1000.0      # 1000 barrels (CME standard contract)
    if s == "CUUSD":
        return 25000.0     # 25,000 lb (CME HG standard contract)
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
    if "XPT" in s:
        return 10.0        # 100 oz * $0.10 pip
    if "WTI" in s:
        return 10.0        # 1000 bbl * $0.01 pip
    if s == "CUUSD":
        return 2.5         # 25000 lb * $0.0001 pip
    if s == "NAS100":
        return 1.0         # $1 per point per contract
    if s in ("UK100", "DE40", "JP225"):
        return 1.0
    if "BTC" in s or "ETH" in s or "SOL" in s:
        return 1.0         # ~$1 per $1 price move per 1 unit (verify vs broker contract)
    if "JPY" in s:
        return 1000.0 * 0.01  # ~$10 per pip (approx at USDJPY~100)
    return 10.0             # standard forex: 100k * 0.0001 = $10
