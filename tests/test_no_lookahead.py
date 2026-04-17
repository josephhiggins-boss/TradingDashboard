"""AST scan for future-data leaks in strategies.py.

Flags three patterns that would read bars past the current index:
  - `.shift(-N)` with a negative integer literal (pulls future values backward)
  - `df[...].iloc[i + N]` or similar: Add/Sub with a positive RHS in an iloc subscript
  - `self.data.close[k]` / `data.high[k]` with k a positive integer literal

Backtester structurally prevents future access, but this test is cheap insurance
against a future edit that reintroduces the bug the Oxford fix corrected.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

STRATEGIES_PATH = Path(__file__).resolve().parents[1] / "src" / "forextrader" / "strategies.py"


def _is_positive_int_literal(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, int) and node.value > 0


def _is_negative_int_literal(node: ast.AST) -> bool:
    # ast represents negative literals as UnaryOp(USub, Constant(positive_int))
    return (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, ast.USub)
        and isinstance(node.operand, ast.Constant)
        and isinstance(node.operand.value, int)
        and node.operand.value > 0
    )


def _iloc_has_forward_offset(subscript_slice: ast.AST) -> bool:
    """Return True if `.iloc[<slice>]` indexes with a forward offset like i+1."""
    s = subscript_slice
    if isinstance(s, ast.BinOp) and isinstance(s.op, ast.Add):
        # i + N  ->  positive N on either side
        return _is_positive_int_literal(s.right) or _is_positive_int_literal(s.left)
    if isinstance(s, ast.BinOp) and isinstance(s.op, ast.Sub):
        # i - (-N) is silly; only flag if RHS is a negative literal (rare but possible)
        return _is_negative_int_literal(s.right)
    return False


def test_no_forward_looking_access_in_strategies():
    src = STRATEGIES_PATH.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(STRATEGIES_PATH))

    offenders: list[str] = []

    for node in ast.walk(tree):
        # Pattern 1: .shift(-N)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "shift"
            and len(node.args) >= 1
            and _is_negative_int_literal(node.args[0])
        ):
            offenders.append(f"line {node.lineno}: .shift(<negative literal>) — future leak")

        # Pattern 2: <expr>.iloc[<forward offset>]
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "iloc"
            and _iloc_has_forward_offset(node.slice)
        ):
            offenders.append(f"line {node.lineno}: .iloc[i + positive] — future leak")

        # Pattern 3: self.data.<series>[positive_int] or data.<series>[positive_int]
        # e.g. self.data.close[1] in backtrader-style code
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Attribute)
            and node.value.attr in {"close", "open", "high", "low", "volume"}
            and _is_positive_int_literal(node.slice)
        ):
            # sanity-filter: parent should look like a .data access
            val = node.value.value
            is_data_access = (
                (isinstance(val, ast.Attribute) and val.attr == "data")
                or (isinstance(val, ast.Name) and val.id == "data")
            )
            if is_data_access:
                offenders.append(
                    f"line {node.lineno}: data.{node.value.attr}[positive] — future leak"
                )

    assert not offenders, "Lookahead pattern(s) detected in strategies.py:\n  " + "\n  ".join(offenders)


def test_scan_actually_flags_seeded_leak(tmp_path: Path):
    """Self-test: make sure the scanner would catch a real leak if introduced."""
    src = """
import pandas as pd
def bad(df):
    return df["close"].shift(-1)
def bad2(df, i):
    return df["close"].iloc[i + 3]
class X:
    def m(self):
        return self.data.close[1]
"""
    tree = ast.parse(src)
    hits = 0
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "shift"
            and node.args
            and _is_negative_int_literal(node.args[0])
        ):
            hits += 1
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "iloc"
            and _iloc_has_forward_offset(node.slice)
        ):
            hits += 1
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Attribute)
            and node.value.attr in {"close", "open", "high", "low", "volume"}
            and _is_positive_int_literal(node.slice)
        ):
            val = node.value.value
            if (isinstance(val, ast.Attribute) and val.attr == "data") or (
                isinstance(val, ast.Name) and val.id == "data"
            ):
                hits += 1
    assert hits == 3, f"Seeded-leak self-test expected 3 hits, got {hits}"
