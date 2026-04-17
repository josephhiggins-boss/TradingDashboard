"""Track 1 decision validator.

Rejects or adjusts agent proposals that violate hard rules.
Never silently approves a non-compliant proposal.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..instruments import get_total_cost_pips
from ..instruments_equities import equity_total_cost_pips, is_equity_symbol, is_index_symbol


class ValidationError(ValueError):
    pass


_RISK_BY_CONFIDENCE = {"high": 0.5, "medium": 0.25, "low": 0.1}
MIN_RR = 1.5
MAX_CONCURRENT = 5
MAX_PER_ASSET_CLASS = 2
MAX_PROPOSALS_PER_CYCLE = 3

# Pairs that are effectively the same USD exposure (long A == short B).
# Prevent the agent from stacking correlated FX tickets.
_FX_CORRELATION_PAIRS: list[tuple[tuple[str, str], tuple[str, str]]] = [
    (("EURUSD", "long"),  ("USDCHF", "short")),
    (("EURUSD", "short"), ("USDCHF", "long")),
    (("GBPUSD", "long"),  ("USDCHF", "short")),
    (("GBPUSD", "short"), ("USDCHF", "long")),
    (("AUDUSD", "long"),  ("NZDUSD", "short")),
    (("AUDUSD", "short"), ("NZDUSD", "long")),
]
# Index/ETF pairs: don't stack same-direction broad-index exposure.
_INDEX_GROUPS: list[set[str]] = [
    {"SPY", "US500"},
    {"QQQ", "NAS100"},
]


@dataclass
class ValidationResult:
    ok: bool
    errors: list[str]
    adjusted: dict | None  # if ok, the (possibly cleaned) proposal; else None


_EQUITY_TICKERS = {"SPY", "QQQ", "AAPL", "MSFT", "GOOGL", "AMZN", "NVDA", "TSLA", "META"}
_INDEX_TICKERS = {"US30", "US500", "NAS100"}
_CRYPTO_PREFIXES = ("BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "AVAX", "ADA")


def _pip_size(symbol: str) -> float:
    s = symbol.upper()
    if s in _EQUITY_TICKERS: return 0.01
    if s in _INDEX_TICKERS: return 1.0
    if "XAU" in s or "XPT" in s: return 0.10
    if "XAG" in s: return 0.010
    if "WTI" in s: return 0.01
    if any(c in s for c in _CRYPTO_PREFIXES): return 1.0
    if "JPY" in s: return 0.01
    return 0.0001


def _asset_class(symbol: str) -> str:
    s = symbol.upper()
    if s in _EQUITY_TICKERS: return "equities"
    if s in _INDEX_TICKERS: return "indices"
    if "XAU" in s or "XAG" in s or "XPT" in s: return "metals"
    if any(c in s for c in _CRYPTO_PREFIXES): return "crypto"
    return "forex"


def _cost_pips(symbol: str) -> float:
    if is_equity_symbol(symbol) or is_index_symbol(symbol):
        return equity_total_cost_pips(symbol)
    return get_total_cost_pips(symbol)


class DecisionValidator:
    """Stateless validator — caller supplies open-position count for concurrency check."""

    def __init__(self, min_rr: float = MIN_RR,
                 max_concurrent: int = MAX_CONCURRENT,
                 max_per_asset_class: int = MAX_PER_ASSET_CLASS,
                 max_per_cycle: int = MAX_PROPOSALS_PER_CYCLE):
        self.min_rr = min_rr
        self.max_concurrent = max_concurrent
        self.max_per_asset_class = max_per_asset_class
        self.max_per_cycle = max_per_cycle

    def validate_proposal(self, p: dict, open_symbols: set[str] | None = None) -> ValidationResult:
        errors: list[str] = []
        required = ["symbol", "direction", "entry_price", "stop_loss", "take_profit",
                    "risk_pct", "confidence", "thesis"]
        for f in required:
            if f not in p or p[f] in (None, ""):
                errors.append(f"missing field: {f}")
        if errors:
            return ValidationResult(False, errors, None)

        sym = str(p["symbol"]).upper()
        side = str(p["direction"]).lower()
        if side not in ("long", "short"):
            errors.append(f"invalid direction: {side!r}")
        entry = float(p["entry_price"])
        sl = float(p["stop_loss"])
        tp = float(p["take_profit"])
        risk = float(p["risk_pct"])
        conf = str(p["confidence"]).lower()

        if conf not in _RISK_BY_CONFIDENCE:
            errors.append(f"invalid confidence: {conf!r}")
        else:
            expected_risk = _RISK_BY_CONFIDENCE[conf]
            if abs(risk - expected_risk) > 1e-6:
                errors.append(f"risk_pct {risk} does not match confidence {conf} (expected {expected_risk})")

        # stop / target on correct side of entry
        if side == "long":
            if not (sl < entry < tp):
                errors.append(f"long proposal requires sl < entry < tp; got sl={sl} entry={entry} tp={tp}")
        else:
            if not (tp < entry < sl):
                errors.append(f"short proposal requires tp < entry < sl; got sl={sl} entry={entry} tp={tp}")

        # R:R
        sl_dist = abs(entry - sl)
        tp_dist = abs(tp - entry)
        if sl_dist == 0:
            errors.append("stop_loss equals entry_price")
        else:
            rr = tp_dist / sl_dist
            if rr < self.min_rr - 1e-6:
                errors.append(f"R:R {rr:.2f} below minimum {self.min_rr}")

        # Stop distance at least 1x spread+slippage (else it's just noise)
        pip = _pip_size(sym)
        sl_pips = sl_dist / pip if pip else 0.0
        cost_pips = _cost_pips(sym)
        if sl_pips < cost_pips:
            errors.append(f"stop_loss too tight: {sl_pips:.1f} pips vs cost {cost_pips:.1f}")

        # concurrency / duplicates
        if open_symbols and sym in open_symbols:
            errors.append(f"already have open proposal on {sym}")

        if errors:
            return ValidationResult(False, errors, None)

        adjusted = dict(p)
        adjusted["symbol"] = sym
        adjusted["direction"] = side
        adjusted["sl_pips"] = round(sl_pips, 1)
        adjusted["tp_pips"] = round(tp_dist / pip, 1) if pip else 0.0
        adjusted["rr"] = round(tp_dist / sl_dist, 2) if sl_dist else 0.0
        return ValidationResult(True, [], adjusted)

    def validate_cycle(
        self,
        proposals: list[dict],
        open_positions: int = 0,
        open_positions_detail: list[dict] | None = None,
    ) -> dict:
        """Validate a list of proposals. `open_positions_detail`, if supplied,
        is a list of open-position dicts with at least `symbol` and `direction`;
        it powers per-asset-class and correlation checks."""
        cycle_errors: list[str] = []
        if len(proposals) > self.max_per_cycle:
            cycle_errors.append(f"too many proposals: {len(proposals)} > {self.max_per_cycle}")
            proposals = proposals[: self.max_per_cycle]

        existing: list[tuple[str, str]] = [
            (str(p["symbol"]).upper(), str(p["direction"]).lower())
            for p in (open_positions_detail or [])
        ]
        open_symbols: set[str] = {sym for sym, _ in existing}
        open_by_class: dict[str, int] = {}
        for sym, _ in existing:
            cls = _asset_class(sym)
            open_by_class[cls] = open_by_class.get(cls, 0) + 1

        approved: list[dict] = []
        rejected: list[dict] = []
        for p in proposals:
            if open_positions + len(approved) >= self.max_concurrent:
                rejected.append({"proposal": p,
                                 "errors": [f"max concurrent positions reached ({self.max_concurrent})"]})
                continue
            result = self.validate_proposal(p, open_symbols=open_symbols)
            if not result.ok:
                rejected.append({"proposal": p, "errors": result.errors})
                continue

            adj = result.adjusted
            sym = adj["symbol"]
            side = adj["direction"]
            cls = _asset_class(sym)
            if open_by_class.get(cls, 0) >= self.max_per_asset_class:
                rejected.append({"proposal": p, "errors": [
                    f"asset-class limit: {cls} already has {open_by_class[cls]} "
                    f"positions (max {self.max_per_asset_class})",
                ]})
                continue

            # Correlation / duplicate-exposure checks against open book + new approvals
            new_set = existing + [(a["symbol"], a["direction"]) for a in approved]
            corr_err = self._correlation_error(sym, side, new_set)
            if corr_err:
                rejected.append({"proposal": p, "errors": [corr_err]})
                continue

            approved.append(adj)
            open_symbols.add(sym)
            open_by_class[cls] = open_by_class.get(cls, 0) + 1

        return {"approved": approved, "rejected": rejected, "cycle_errors": cycle_errors}

    @staticmethod
    def _correlation_error(symbol: str, side: str,
                           open_set: list[tuple[str, str]]) -> str | None:
        pair_a = (symbol, side)
        for (a, b) in _FX_CORRELATION_PAIRS:
            if pair_a == a and b in open_set:
                return f"correlation: {symbol} {side} duplicates exposure from {b[0]} {b[1]}"
            if pair_a == b and a in open_set:
                return f"correlation: {symbol} {side} duplicates exposure from {a[0]} {a[1]}"
        for group in _INDEX_GROUPS:
            if symbol in group:
                for other, other_side in open_set:
                    if other != symbol and other in group and other_side == side:
                        return (f"correlation: {symbol} {side} stacks with "
                                f"{other} {other_side} (same broad-index exposure)")
        return None


__all__ = ["DecisionValidator", "ValidationError", "ValidationResult"]
