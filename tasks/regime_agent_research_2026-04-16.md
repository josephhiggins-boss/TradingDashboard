# Research track: regime-segmented walk-forward + AI agent in backtest pipeline

## Status: DESIGN APPROVED — ready for implementation

## Motivation

22yr flat K=5 walk-forward is the gold standard for avoiding false positives, but it may be filtering out strategies with real but regime-specific edges. A strategy that works in "high-vol trending" but not "low-vol chop" could be tradeable if we can reliably detect the regime in advance and only deploy in matching conditions.

Separately: we want to integrate an LLM agent into the backtesting pipeline as a signal scorer/filter, measured rigorously with the same bootstrap discipline we apply to everything else.

These two goals combine: the agent classifies regimes, the regime gates strategy deployment, and the whole thing is backtestable.

## Architecture

### Phase A — Deterministic regime classifier (build first, no LLM)

Before adding an LLM, build a simple quantitative regime classifier as a baseline. The LLM must beat this to earn its place.

Create `src/forextrader/regime_classifier.py`:

```python
@dataclass
class RegimeLabel:
    regime: str          # "trending_up" | "trending_down" | "range" | "volatile_chop" | "crisis"
    confidence: float    # 0-1
    features: dict       # the inputs that produced this label (for audit)

def classify_regime(
    df: pd.DataFrame,       # OHLCV, last N bars up to current bar (no future)
    lookback: int = 100,    # bars to consider
) -> RegimeLabel:
    """Deterministic regime classifier using:
    - ADX (trend strength): >25 = trending, <20 = ranging
    - Realized vol percentile (vs trailing 252-bar window)
    - 50-bar EMA slope sign and magnitude
    - ATR expansion ratio (current ATR / 100-bar median ATR)
    """
```

Regime definitions (initial, tune via walk-forward):
- `trending_up`: ADX > 25, EMA slope > 0, vol percentile < 80
- `trending_down`: ADX > 25, EMA slope < 0, vol percentile < 80
- `range`: ADX < 20, vol percentile < 50
- `volatile_chop`: ADX < 20, vol percentile > 50
- `crisis`: vol percentile > 90, ATR expansion > 2.0

### Phase B — Regime-segmented walk-forward

Modify `scripts/bootstrap_pf_deep.py` (or create `scripts/bootstrap_regime_segmented.py`):

1. For each fold in K=5, tag every bar with its regime label from Phase A.
2. For each (strategy, symbol, regime) triple:
   - Collect only the trades that occurred during that regime.
   - Bootstrap PF CI on those trades.
   - Report per-regime metrics separately.
3. Promotion bar for regime-conditional strategies:
   - Within-regime n >= 30 (pooled across folds that contain that regime)
   - Within-regime post-cost PF 90% CI floor >= 1.0
   - The regime must occur >= 20% of the time historically (otherwise too rare to trade)
   - Strategy must ALSO not catastrophically lose in other regimes (max loss per excluded-regime fold < 3% of book equity) — we don't want a strategy that makes 5% in trend and loses 10% in chop before the regime filter catches it.

Run this on:
- The near-miss strategies from prior research: any strategy with point PF > 1.0 but CI floor < 1.0
- The existing verified strategies (to understand their regime profile)
- The killed crypto and commodity strategies (to see if any have regime-specific pockets of edge)

### Phase C — LLM agent as regime classifier (must beat Phase A baseline)

Create `src/forextrader/agents/regime_agent.py`:

```python
class RegimeAgent:
    """LLM-based regime classifier for backtesting pipeline.

    CRITICAL DESIGN CONSTRAINTS:
    1. NO dates in prompt. NO ticker names. NO news. Anonymized numerical data only.
    2. Outputs categorical labels only — never prices, sizes, or directions.
    3. All responses cached by content hash → deterministic backtests.
    4. Pluggable backend: OpenAI API or local Ollama.
    """

    def __init__(
        self,
        model: str = "gpt-4o-mini",  # or "ollama/llama3" for local
        cache_dir: Path = Path("data/agent_cache"),
        prompt_version: str = "v1",   # bump when prompt changes → cache invalidation
    ):
        ...

    def classify_regime(
        self,
        ohlcv_window: pd.DataFrame,   # last N bars, columns: open/high/low/close/volume
        indicators: dict,              # pre-computed: ADX, RSI, ATR, EMA slope, vol_pctile
        bar_index: int,                # position in backtest (NOT a date)
    ) -> RegimeLabel:
        """
        Build an anonymized prompt from the numerical data.
        Check cache first. If miss, call LLM, cache response.

        Prompt structure (anonymized):
        - Normalized OHLCV (divide by first bar's close → all relative)
        - Indicator values (raw numbers, no labels that leak identity)
        - Recent pattern description (e.g., "3 consecutive lower highs")
        - Ask: "Classify the current market regime as one of: ..."
        """
```

**Anonymization protocol for the prompt:**
- Normalize OHLCV: divide all prices by the first bar's close price. The LLM sees relative moves (1.000, 1.003, 0.998...) not absolute prices ($2,340.50).
- No dates anywhere. Use "bar 1, bar 2, ..." or just present the series.
- No symbol names, exchange names, or asset class hints.
- Indicators presented as raw numbers (ADX: 28.3, RSI: 42.1, ...) without labeling which asset.
- Volume presented as relative to N-bar average (1.2x, 0.8x, ...) not absolute.

**Cache key:** `sha256(prompt_text + model + prompt_version)` → `data/agent_cache/{hash}.json`

**A/B test:** Run the same regime-segmented walk-forward twice:
1. With Phase A deterministic classifier
2. With Phase C LLM classifier
Compare: does the LLM produce better regime separation (higher within-regime PF, fewer false regime labels)?

Only adopt the LLM classifier if it measurably improves regime detection. If it doesn't, keep the deterministic one — it's faster, cheaper, and has no API dependency.

### Phase D — LLM signal scorer (only after Phase C proves value)

If the regime agent earns its place, add a second agent role:

Create `src/forextrader/agents/signal_scorer.py`:

```python
class SignalScorer:
    """LLM-based conviction scorer for strategy signals.

    Takes a strategy signal + market context (anonymized) and outputs
    a conviction score: {strong, moderate, weak, skip}.

    Used as a FILTER: skip signals scored "weak" or "skip".
    Never generates signals — only gates existing ones.

    Same anonymization + caching rules as RegimeAgent.
    """
```

The scorer sees:
- The anonymized OHLCV window
- The regime label (from Phase A or C)
- The strategy's signal direction (long/short) and the indicator values that produced it
- Recent trade history for this strategy (last 5 trades: win/loss, pips, hold time) — anonymized

It does NOT see: dates, tickers, news, or prices in absolute terms.

A/B test: run regime-segmented walk-forward with and without the signal scorer. Measure Sharpe, PF floor, and trade count. The scorer must improve risk-adjusted returns without reducing trade count below n=30.

### Phase E — Multi-pair expansion (only after D proves value on XAU)

With regime gating + signal scoring validated on XAU, re-run the killed FX candidates through the regime-conditional promotion bar:

Priority order:
1. GBPUSD ALPHA20 (was -41% drift flat; check if regime-gated version survives)
2. USDJPY DELTA20 (was -30% drift; check trending-regime subset)
3. EURUSD ALPHA20 (was -40% drift; large sample, worth segmenting)

For each:
- Tag all trades by regime
- Bootstrap within "matching regime" trades only
- Apply the promotion bar from Phase B
- If any survive: they deploy ONLY when the regime classifier says conditions match

This is how you get multi-pair without abandoning discipline. The regime gate is the new instrument — you're not loosening the bar, you're adding a condition.

## Rules for this research track

1. **Phase A must be built and baselined before any LLM touches the pipeline.** The deterministic classifier is the control group.
2. **All LLM prompts are anonymized. No dates, no tickers, no news in backtests.** This is non-negotiable — it's the only way to prevent training-data lookahead.
3. **Cache every LLM response by content hash.** Backtests must be deterministic.
4. **The LLM agent must beat the deterministic baseline to earn its place.** If it doesn't, ship the deterministic version.
5. **Kill-on-fail still applies.** If regime-segmented walk-forward doesn't rescue any candidates, log the kill and move on. Don't iterate the regime definitions endlessly.
6. **One phase at a time.** Don't start Phase C until Phase B has results. Don't start D until C proves value.
7. **Log all results in `tasks/regime_agent_research_YYYY-MM-DD.md`.**

## Implementation order for Claude Code

1. Build `src/forextrader/regime_classifier.py` — deterministic, tested, no external deps.
2. Build `scripts/bootstrap_regime_segmented.py` — reuses existing bootstrap infra.
3. Run Phase B on all near-miss + verified + killed strategies. Write results report.
4. If any candidates show regime-specific edge: build the LLM agent (Phase C).
5. A/B test deterministic vs LLM regime classifier.
6. If LLM wins: build signal scorer (Phase D), A/B test.
7. If scoring works on XAU: re-run killed FX candidates through the full pipeline (Phase E).

## Expected timeline

- Phase A: half a day
- Phase B: 1-2 days (compute-heavy, lots of bootstrap runs)
- Phase C: 1 day build + 1 day A/B testing
- Phase D: 1 day build + 1 day testing
- Phase E: 1-2 days

Total: ~1 week if phases are sequential. Phases A+B are the gate — if regime segmentation doesn't reveal anything, C-E are moot.

## Success criteria

The research track succeeds if EITHER:
- At least one previously-killed strategy passes the regime-conditional promotion bar, adding a genuinely diversified (overlap < 25%) pair to the book, OR
- The existing XAU book's risk-adjusted returns improve measurably with regime gating (higher Sharpe, lower max DD), even without new pairs.

The research track fails (and we log the kill) if:
- No strategy shows regime-specific edge after Phase B, OR
- The LLM adds cost/complexity without measurable improvement over deterministic regime detection.
