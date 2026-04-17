# Lessons — process patterns that work

This file captures validated collaboration patterns between the trader (user) and Claude.
Updated after corrections OR after a non-obvious approach is confirmed to work.
Refer at session start before starting a research sprint.

---

## 2026-04-17 — Signal-agnostic harness + edge-trigger + ρ pre-check + kill-on-fail

**Pattern:** One backtest path, five hypotheses, 55 cells, 0 false positives, clean kill.

**What it is:**
1. **Signal-agnostic harness** (`scripts/research_harness.py`): accept a precomputed `pd.Series` of {-1, 0, +1} signals aligned to bar index, rather than subclassing `Strategy`. Any hypothesis expressible as "condition ⇒ long/short" drops in without re-coding the backtester.
2. **Edge-trigger semantics**: enter on signal transitions only (0→±1 or sign-flip), not on condition-holds. When signal returns to 0, **reset `last_sig=0`** (this is the fix that H1 exposed — without it re-entries never fire and trade counts are ~10× too low).
3. **ρ pre-check gate**: before running 5000-resample K=5 walk-forward, compute Spearman ρ between signal-feature (lagged) and forward return (5d or equivalent). Plan threshold `|ρ|<0.02 = kill before execution` saves compute and flags degenerate signals (e.g., always-on signals that edge-trigger once).
4. **Kill-on-fail**: when a cell fails the promotion gate (n≥30 AND 90%-CI floor≥1.0 after cost), write the kill report and move on. No threshold re-tuning, no SL/TP variation, no embargo re-bootstrap to squeeze near-misses over the line. Multiple-comparison hygiene.

**Why it works:**
- Harness isolation means hypothesis code is small (~150–200 lines each) and audit-friendly — no backtester edits per hypothesis means no chance of Oxford-style lookahead bugs creeping back in.
- Edge-trigger + last_sig=0 reset is non-obvious; the natural `if s != 0 and s != last_sig: enter` without the reset hides re-entries. Keep this rule front-of-mind whenever modifying signal loops.
- ρ pre-check is cheap (seconds) and catches signals that would fail execution anyway. Also surfaces sign-flip findings (H5: ETH/SOL funding ρ was +, not − — funding has become momentum, not contrarian). That's a useful negative result even when the sprint kills.
- Kill-on-fail is the only discipline that beats the multiple-comparison trap. Across a 55-cell sprint, ~1–2 cells landing within 0.01 of a floor gate is expected under the null. Promoting any such near-miss is a false discovery.

**How to apply:**
- When starting a new research sprint (>1 hypothesis or >6 cells), build on `research_harness.py` rather than writing cell-specific backtesters.
- Express every hypothesis as a precomputed signal series. If a hypothesis doesn't fit this shape, that's usually a sign the hypothesis is underspecified.
- Always compute ρ with the lagged signal-feature and ≥5d forward return before bootstrapping. Print the result. If |ρ| < plan threshold, stop — don't waste the bootstrap.
- Write the kill report `tasks/<family>_validation_YYYY-MM-DD.md` the moment execution fails. Same day, before context shifts.
- Final synthesis report should acknowledge pre-check gate violations explicitly if any slipped through (H2/H3 this sprint ran execution despite low ρ; gate was advisory not enforcing — noted so next sprint codes the enforcement).

**Caveats:**
- The harness assumes SL=1.5·ATR, TP=3·ATR, `hold_max_bars` per TF, and `get_total_cost_pips(symbol)` deduction. Cells that don't fit that structure (e.g., options-style delta-hedged) won't work without extension.
- K=5 with train_frac=0.67 on H4 means each fold is ~2k bars OOS on a 22yr dataset. Thin-data symbols (XPT n=7060 days) may produce fold-level n<30 and be silently excluded.
- Edge-trigger fires entries, not exits. Exits are still time-stop / SL / TP. Don't confuse the two.

## Related patterns (already in CLAUDE.md §2)

- `close[i]` entry + cost deduction (Oxford fix, commit 7846b41)
- n≥30 minimum
- No trailing stops without strategy-specific sweep
- No LLM numerical outputs
- All logs → E: drive (C: is full)
- `python -u` for unbuffered Windows output

Refer to `CLAUDE.md §2 "Rules that have emerged from real kills"` for the full list.
