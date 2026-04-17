"""Candidate strategies for evaluation -- NOT live.

These mirror proven H4 edges on the H1 timeframe to boost sample size per
unit of calendar time. They are NOT loaded by runner.py; they are bootstrapped
by scripts/bootstrap_candidates.py. Passing candidates get promoted into
strategies.ALL_STRATEGIES manually after review.

Each candidate is annotated with the original H4 result we're trying to
replicate or extend, so when we see the H1 result we can judge whether the
edge translates down the timeframe stack.
"""

from __future__ import annotations

from forextrader.strategies import (
    EMACrossover,
    MTFPullback,
    RSIMeanReversion,
)


class RSIMeanReversion_H1(RSIMeanReversion):
    """H1 variant of the H4 RSI mean reversion. Same logic, 4x the data."""

    timeframe = "H1"


class EMACrossover_H1(EMACrossover):
    """H1 variant of the H4 EMA crossover."""

    timeframe = "H1"


# ---------------------------------------------------------------------------
# Candidate list. Each entry pairs a strategy config with allowed_symbols. We
# deliberately cast a WIDE net here -- the goal is to discover surprises.
# ---------------------------------------------------------------------------

CANDIDATE_STRATEGIES = [
    # ------ RSIMeanReversion on H1 ------
    # USDJPY at H4 was our best (PF 6.78, floor 2.40, n=11). At H1 we expect
    # many more trades -- the question is whether the edge survives H1 noise.
    RSIMeanReversion_H1(
        oversold=25.0, overbought=75.0,
        sl_atr=1.5, tp_atr=2.5, trailing=False,
        allowed_symbols=["USDJPY"],
    ),
    # Looser thresholds to see if H1 benefits from more frequent entries
    RSIMeanReversion_H1(
        oversold=30.0, overbought=70.0,
        sl_atr=1.5, tp_atr=2.5, trailing=False,
        allowed_symbols=["USDJPY"],
    ),
    # AUDUSD at H4: PF 2.81, floor 1.08, n=14. Tight SL was key (0.75 ATR).
    RSIMeanReversion_H1(
        oversold=30.0, overbought=75.0,
        sl_atr=0.75, tp_atr=1.5, trailing=False,
        allowed_symbols=["AUDUSD"],
    ),
    RSIMeanReversion_H1(
        oversold=30.0, overbought=70.0,
        sl_atr=1.0, tp_atr=2.0, trailing=False,
        allowed_symbols=["AUDUSD"],
    ),
    # XAUUSD: no RSI MR running; probe for a second edge alongside MTF_Pullback
    RSIMeanReversion_H1(
        oversold=30.0, overbought=70.0,
        sl_atr=1.5, tp_atr=2.5, trailing=False,
        allowed_symbols=["XAUUSD"],
    ),
    RSIMeanReversion_H1(
        oversold=25.0, overbought=75.0,
        sl_atr=1.0, tp_atr=2.0, trailing=False,
        allowed_symbols=["XAUUSD"],
    ),
    # NZDUSD: H4 EMA was the winner (PF 3.12); does RSI MR work here too?
    RSIMeanReversion_H1(
        oversold=30.0, overbought=70.0,
        sl_atr=1.0, tp_atr=2.0, trailing=False,
        allowed_symbols=["NZDUSD"],
    ),
    # EURUSD / GBPUSD: never verified. Probe lightly.
    RSIMeanReversion_H1(
        oversold=30.0, overbought=70.0,
        sl_atr=1.0, tp_atr=2.0, trailing=False,
        allowed_symbols=["EURUSD"],
    ),
    RSIMeanReversion_H1(
        oversold=30.0, overbought=70.0,
        sl_atr=1.0, tp_atr=2.0, trailing=False,
        allowed_symbols=["GBPUSD"],
    ),

    # ------ EMACrossover on H1 ------
    # NZDUSD H4: PF 3.12 floor 1.08 n=11 -- see if H1 helps
    EMACrossover_H1(
        fast=5, slow=21,
        sl_atr=1.5, tp_atr=3.0, trailing=False,
        allowed_symbols=["NZDUSD"],
    ),
    # Tighter faster config
    EMACrossover_H1(
        fast=8, slow=21,
        sl_atr=1.0, tp_atr=2.0, trailing=False,
        allowed_symbols=["NZDUSD"],
    ),
    EMACrossover_H1(
        fast=8, slow=21,
        sl_atr=1.0, tp_atr=2.0, trailing=False,
        allowed_symbols=["EURUSD"],
    ),
    EMACrossover_H1(
        fast=8, slow=21,
        sl_atr=1.0, tp_atr=2.0, trailing=False,
        allowed_symbols=["GBPUSD"],
    ),
    EMACrossover_H1(
        fast=8, slow=21,
        sl_atr=1.0, tp_atr=2.0, trailing=False,
        allowed_symbols=["AUDUSD"],
    ),

    # ------ MTFPullback: H1 entry + H4 trend, generalized to more pairs ------
    # Proven on XAUUSD (PF 2.11 floor 1.29 n=66). Same config on other pairs.
    MTFPullback(
        rsi_low=25.0, rsi_high=60.0,
        pullback_atr_dist=1.0,
        sl_atr=1.5, tp_atr=4.0, trailing=False,
        allowed_symbols=["USDJPY"],
    ),
    MTFPullback(
        rsi_low=25.0, rsi_high=60.0,
        pullback_atr_dist=1.0,
        sl_atr=1.5, tp_atr=4.0, trailing=False,
        allowed_symbols=["AUDUSD"],
    ),
    MTFPullback(
        rsi_low=25.0, rsi_high=60.0,
        pullback_atr_dist=1.0,
        sl_atr=1.5, tp_atr=4.0, trailing=False,
        allowed_symbols=["NZDUSD"],
    ),
    MTFPullback(
        rsi_low=25.0, rsi_high=60.0,
        pullback_atr_dist=1.0,
        sl_atr=1.5, tp_atr=4.0, trailing=False,
        allowed_symbols=["EURUSD"],
    ),
    MTFPullback(
        rsi_low=25.0, rsi_high=60.0,
        pullback_atr_dist=1.0,
        sl_atr=1.5, tp_atr=4.0, trailing=False,
        allowed_symbols=["GBPUSD"],
    ),
    # Looser pullback distance & tighter SL
    MTFPullback(
        rsi_low=30.0, rsi_high=65.0,
        pullback_atr_dist=2.0,
        sl_atr=1.0, tp_atr=3.0, trailing=False,
        allowed_symbols=["XAUUSD"],
    ),
]
