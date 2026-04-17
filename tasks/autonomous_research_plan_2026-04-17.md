# Autonomous research plan — new edge sources, all asset classes (2026-04-17)

## Context

Indicator-based OHLCV strategies are exhausted across all tested assets. 0/48 regime cells, 0/20+ candidates across 5 families, 22yr data, 9+ symbols. Both shipped XAU strategies failed 22yr deep validation (floors 0.79 and 0.87 — recency artifacts). The bootstrap framework works — it's the hypotheses that are wrong.

This plan tests fundamentally different edge sources that exploit information NOT in OHLCV, across ALL asset classes the system can trade: forex majors, crosses, metals, commodities, and crypto.

## Asset universe

### Forex (MT5)
EURUSD, GBPUSD, USDJPY, AUDUSD, NZDUSD, USDCAD, USDCHF, EURGBP, EURJPY, GBPJPY, AUDJPY, NZDJPY, AUDNZD

### Metals / Commodities (MT5)
XAUUSD, XAGUSD, XPTUSD, WTIUSD (if available on broker), CUUSD (if available)

### Crypto (Binance via ccxt, public REST — no auth needed for OHLCV)
BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT, XRPUSDT, DOGEUSDT, AVAXUSDT, ADAUSDT

### Data sources already in repo
- `data/dukascopy/*_{H1,H4}.parquet` — 22yr FX + metals (EURUSD, GBPUSD, USDJPY, AUDUSD, NZDUSD, USDCAD, USDCHF, EURGBP, AUDNZD, XAUUSD, XAGUSD, XPTUSD, WTIUSD, CUUSD)
- `data/crypto_cache/*.parquet` — BTC/ETH/SOL from 2017-2020 onward via ccxt
- New data fetched per hypothesis as needed. Cache all new data to `data/` as parquet.

## Rules (carry forward + additions)

- Kill-on-fail: if a hypothesis fails on ALL symbols, log it and move on. No re-tuning.
- n >= 30, post-cost PF 90% CI floor >= 1.0 for any promotion.
- Costs per symbol from `instruments.py` `get_total_cost_pips()`. For new symbols, add realistic cost entries before testing.
- All output to E:/ not C:/.
- Write kill/pass report in `tasks/` for every hypothesis.
- LLM agents never output prices or sizes.
- **NEW: test each hypothesis across the full asset universe simultaneously.** Don't test gold-only then expand — run all symbols from the start. This prevents selection bias.
- **NEW: cross-asset overlap check.** Any new strategy that passes on multiple symbols must have entry overlap < 25% between symbol pairs (within ±2 bars). If two symbols fire together, they're the same trade and don't diversify.
- **NEW: portfolio-level validation.** If multiple (strategy, symbol) pairs pass individually, combine them into a portfolio and verify that portfolio Sharpe > best individual Sharpe (confirms diversification benefit).

## Hypotheses to test (in priority order)

Claude Code: work through these sequentially. For each, test ALL symbols in the universe that the hypothesis applies to. If any (strategy, symbol) pair passes, keep it and continue testing remaining symbols. Write results for all symbols, not just survivors.

---

### Hypothesis 1: COT positioning — contrarian signal (Forex + Metals + Crypto)

**Edge theory:** When commercial hedgers are extremely net-long and speculators net-short (or vice versa), price tends to reverse toward the commercial position. Well-documented anomaly in commodity and FX futures.

**Why test this first:** Longest data history (CFTC reports from 1986 for many contracts), covers forex AND metals AND crypto (BTC futures COT from 2018), academic support (Bessembinder 1992, de Roon et al 2000).

**Applicable symbols:**
- Forex: EUR, GBP, JPY, AUD, NZD, CAD, CHF all have dedicated CFTC futures contracts with COT data
- Metals: Gold, Silver, Copper, Platinum all have COT data
- Crypto: Bitcoin futures COT from CME (from ~2018)
- NOT available: individual crypto alts (ETH/SOL/etc have no COT)

**Data to fetch:**
- CFTC COT reports: https://www.cftc.gov/MarketReports/CommitmentsofTraders/HistoricalCompressed/index.htm
- Download "Futures Only" and/or "Futures and Options Combined" reports
- Parse into per-contract time series: commercial_long, commercial_short, noncommercial_long, noncommercial_short, open_interest
- Align to weekly (Tuesday snapshot, published Friday)

**Build:**
1. `src/forextrader/data/cot_loader.py`: fetch + parse CFTC historical COT data. Map CFTC contract names to our symbol names. Cache as parquet per symbol.
2. `src/forextrader/signals/cot_signal.py`:
   - Compute commercial_net = commercial_long - commercial_short per symbol
   - Z-score vs trailing 52-week and 156-week (3yr) windows
   - Signal: long when commercial z-score > +1.5, short when < -1.5, flat otherwise
   - Also compute: speculative_net z-score (contrarian), open_interest change momentum
3. Execution variants (test all three):
   - **COT-only weekly**: enter Monday open after COT signal flips, hold until signal flips or goes neutral. Weekly bars.
   - **COT + H1 pullback trigger**: COT sets directional bias; enter on H1 pullback within the bias direction (e.g., RSI < 40 dip when COT is long). This generates more trades with tighter stops.
   - **COT + trend confirmation**: COT sets bias; only enter if price is above/below 50-period EMA on H4 in the same direction. Slower but fewer false starts.

**Test (per symbol):**
- Walk-forward K=5 across full available history per contract.
- For forex: 20+ years of COT data → robust walk-forward.
- For gold/silver/copper: similar depth.
- For BTC: only ~6 years of COT → may not meet n >= 30 in enough folds. Use expanding window if needed.
- Bootstrap PF CI on each (symbol, variant) pair. Promotion bar: floor >= 1.0, n >= 30.

**Kill criteria:** If commercial net z-score has Spearman |ρ| < 0.02 with forward 5-day returns across ALL symbols, the signal has no information content at any horizon. Kill immediately, don't test execution variants.

---

### Hypothesis 2: Variance risk premium (Metals + Crypto + FX)

**Edge theory:** Implied volatility consistently exceeds realized volatility across asset classes. This structural premium exists because hedgers pay for insurance. A strategy that is systematically short vol (or enters mean-reversion trades when IV/RV is elevated) captures this premium.

**Applicable symbols:**
- Gold: GVZ (CBOE Gold Volatility Index) — daily, from ~2008
- Major FX: EUR/USD implied vol from FRED or broker (1-month ATM), or use the CBOE EUVIX/BPVIX
- Crypto: Deribit DVOL (BTC/ETH implied vol) — from ~2021. Also: compute HV and compare to exchange-reported IV.
- Equities (for reference/calibration): VIX — longest history

**Data to fetch:**
- GVZ: CBOE or FRED. Try FRED series `GVZCLS`.
- FX implied vol: FRED series for EUR (DEXUSEU related), or Alpha Vantage FX_DAILY with IV if available. Alternative: compute using Garman-Klass estimator for realized vol and compare to any available IV source.
- Crypto DVOL: Deribit API (public), or use a proxy: compute 30-day realized vol and compare to lagged periods.
- For symbols without IV data: use realized vol regime (high vs low HV quantile) as a proxy — not as good but still tests the mean-reversion-in-high-vol hypothesis.

**Build:**
1. `src/forextrader/data/vol_data.py`: fetch IV indices (GVZ, VIX, DVOL), compute realized vol (20-day Garman-Klass or close-to-close), compute IV/RV ratio.
2. `src/forextrader/signals/vrp_signal.py`:
   - IV/RV ratio z-score vs trailing 252-day window
   - Signal variants:
     - **Mean-reversion when IV/RV high**: when IV/RV > 1.2 (vol overpriced), enter mean-reversion trades (fade moves). Exit when IV/RV normalizes or stop-loss.
     - **Trend-follow when IV/RV low**: when IV/RV < 0.8 (vol underpriced → trending market), follow the trend. This is the inverse — capture trending moves when the market isn't pricing in enough movement.
     - **Vol regime filter on existing strategies**: use IV/RV as a filter layer on any surviving COT signals — skip signals when IV/RV is in the "wrong" zone for the strategy type.
3. For symbols without IV: use HV percentile rank (90th percentile = "high vol" → mean-revert; 10th percentile = "low vol" → trend). This is weaker but testable across all symbols.

**Test:**
- Symbols with IV data: walk-forward K=5, full available history.
- Symbols without IV (using HV proxy): walk-forward K=5 on 22yr Dukascopy data.
- Bootstrap per (symbol, variant). Promotion bar: standard.

**Kill criteria:** If IV/RV ratio (or HV percentile) has zero predictive power for forward realized returns direction across ALL symbols (aggregate hit rate not significantly different from 50% by binomial test), kill.

---

### Hypothesis 3: Cross-asset risk-on/risk-off composite (All assets)

**Edge theory:** Assets sort into risk-on (AUD, NZD, BTC, ETH, equities) and risk-off (JPY, CHF, USD, gold, bonds) buckets. A composite risk score constructed from multiple markets provides directional bias for each bucket. When the composite strongly signals risk-off, go long JPY/CHF/gold and short AUD/NZD; vice versa.

**Applicable symbols:** ALL — every symbol in the universe has a risk-on or risk-off beta.

**Data to fetch (all free):**
- VIX daily: FRED series `VIXCLS` (from 1990)
- Credit spread: FRED `BAMLH0A0HYM2` (ICE BofA HY OAS, from 1997)
- US 10yr yield: FRED `DGS10`
- DXY: compute from EUR/GBP/JPY basket (already have data) or fetch from FRED
- US 2yr yield: FRED `DGS2` (for yield curve slope = 10yr - 2yr)
- S&P 500: FRED or Alpha Vantage (for equity risk signal)
- TED spread or SOFR-Treasury spread (interbank stress)

**Build:**
1. `src/forextrader/data/macro_data.py`: fetch all FRED series, align to daily, forward-fill holidays.
2. `src/forextrader/signals/risk_composite.py`:
   - Compute composite: z-score of (VIX + credit_spread + DXY_change) - (yield_curve_slope + equity_momentum). Higher = more risk-off.
   - Map each symbol to its risk beta:
     - Risk-off assets (long when composite high): XAUUSD, XAGUSD, USDJPY(short=long JPY), USDCHF(short=long CHF)
     - Risk-on assets (long when composite low): AUDUSD, NZDUSD, AUDJPY, NZDJPY, BTCUSDT, ETHUSDT, SOLUSDT
     - Mixed/unclear: EURUSD, GBPUSD, USDCAD (test both directions)
   - Signal: when composite z-score > +1.0, take risk-off positions. When < -1.0, take risk-on positions. Neutral in between.
3. Execution: daily signal, H4 or H1 entry with trend confirmation (price vs 20-EMA).

**Test:**
- Walk-forward K=5 on each (symbol, direction) pair. Credit spread data limits to ~1997+ for full composite; VIX-only variant testable from 1990.
- For crypto: composite only available from 2017+ (when crypto data starts). Shorter window but crypto has more volatility → potentially higher n.
- Bootstrap per (symbol, direction). Then portfolio-level test on all survivors combined.

**Kill criteria:** If composite has Spearman |ρ| < 0.02 with forward returns for BOTH risk-on and risk-off buckets simultaneously, no signal. Kill.

---

### Hypothesis 4: Session momentum / time-of-day effects (Forex + Metals)

**Edge theory:** Institutional order flow clusters at session opens (London 07:00 UTC, NY 13:30 UTC). The first 1-2 hours of each session show momentum (large orders push price in one direction). This is a microstructure effect, not a pattern-recognition signal.

**Applicable symbols:** All forex pairs and metals (session structure matters). NOT crypto (24/7 market, no session opens — though exchange-specific effects may exist around CME open for BTC).

**Data needed:** Already have — 22yr Dukascopy H1 bars have timestamps. Just need to tag by session.

**Build:**
1. `src/forextrader/signals/session_momentum.py`:
   - Tag each H1 bar with session: Asian (00:00-07:00 UTC), London (07:00-12:00), NY (12:00-17:00), overlap (12:00-15:00 subset), late NY (17:00-22:00).
   - Compute session-open metrics:
     - London open bar direction and magnitude (close - open, normalized by ATR)
     - NY open bar direction and magnitude
     - Asian range (high - low of Asian session) as context
   - Signal variants:
     - **Session-open momentum**: if London first bar > +0.5 ATR, go long for 3 bars (3 hours). Same for NY open.
     - **Asian range breakout**: if London open bar breaks above/below Asian session high/low, follow the breakout. Classic London breakout but with modern cost accounting.
     - **Session reversal**: if London session moved > 1.5 ATR in one direction by NY open, fade it at NY open (mean-reversion of intraday overextension).
2. Important: test with TIME-SPECIFIC spread costs. Spreads widen during Asian session and at session boundaries. Use `get_total_cost_pips(symbol) * 1.5` for Asian-session entries.

**Test:**
- 22yr walk-forward K=5 on all forex + metals symbols.
- High trade count expected (1-2 signals per day × 250 days × 22 years = potentially thousands).
- This is the opposite of the n problem — may have TOO many trades, which is good for statistical power.
- Bootstrap per (symbol, variant).

**Kill criteria:** If no (symbol, variant) pair achieves win_rate > 48% AND avg_win/avg_loss > 1.1 after session-adjusted costs, the microstructure effect doesn't survive retail execution. Kill.

---

### Hypothesis 5: Crypto-specific signals (funding rate, exchange flows, dominance)

**Edge theory:** Crypto markets have unique data sources with no equivalent in traditional finance. Funding rates on perpetual futures reflect leverage positioning. Exchange inflow/outflow tracks whale accumulation/distribution. BTC dominance shifts signal rotation between BTC and alts. These are information-rich and underexploited.

**Applicable symbols:** All crypto — BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT, XRPUSDT, DOGEUSDT, AVAXUSDT, ADAUSDT.

**Data to fetch:**
- **Funding rates**: Binance Futures API (public endpoint, no auth). Historical funding rate for each perpetual contract. 8-hourly data from contract inception.
- **Open interest**: Binance Futures API. Historical OI changes.
- **BTC dominance**: CoinGecko or CoinMarketCap API (free tier). Or compute from BTC mcap / total mcap.
- **Exchange net flows**: this is harder — CryptoQuant or Glassnode APIs (may need paid tier). If unavailable, skip this sub-signal and use funding + OI only.

**Build:**
1. `src/forextrader/data/crypto_signals_data.py`: fetch funding rates, OI, BTC dominance. Cache as parquet.
2. `src/forextrader/signals/crypto_signals.py`:
   - **Funding rate contrarian**: when funding rate is extremely positive (> 0.05% per 8hr, i.e., longs paying heavily), the market is overleveraged long → fade it. When extremely negative, overleveraged short → go long. Z-score vs trailing 30-day window.
   - **OI divergence**: price making new highs while OI declining = weak rally (longs closing, not new longs entering) → short signal. Price making new lows while OI declining = weak selloff → long signal.
   - **BTC dominance rotation**: when BTC dominance is rising, go long BTC and short (or avoid) alts. When falling, go long alts vs BTC. Pairs-trade variant: long ETHUSDT / short BTCUSDT when dominance falling.
   - **Combined**: funding z-score + OI divergence + dominance direction → composite crypto signal per symbol.
3. Execution on H1 or H4 (crypto trades 24/7, no session effects).

**Test:**
- Funding rate data from ~2019 for BTC, shorter for alts. Limited history.
- Walk-forward K=3 (shorter data → fewer folds) with expanding window for newer contracts.
- For BTC/ETH: 5-7 years of funding data → reasonable n.
- For newer alts: may not reach n >= 30. Test but don't promote on thin data (lesson from 2026-04-14).
- Bootstrap per (symbol, signal variant).

**Kill criteria:** If funding rate z-score extreme quintiles have no statistically significant different forward 24hr returns vs middle quintiles (Mann-Whitney p > 0.10) across ALL crypto symbols, no signal. Kill.

---

## After all hypotheses

### If any (strategy, symbol) pairs survive:
1. Combine ALL survivors into a portfolio.
2. Check pairwise entry overlap (must be < 25% for each pair).
3. Compute portfolio Sharpe, max DD, PF on the combined equity curve.
4. Run portfolio through drawdown breaker simulation (2% daily, 5% weekly).
5. Report to user with: per-strategy metrics, portfolio metrics, recommended sizing (half-Kelly off weakest floor, capped at 0.5%/trade), and a paper-trading plan.

### If NO pairs survive across all 5 hypotheses:
Write a comprehensive kill report. Conclusions:
- Retail cost structure at current broker eliminates edge across FX, metals, and crypto for all tested signal types (OHLCV indicators, regime filters, COT positioning, variance premium, risk-off composite, session microstructure, crypto funding/flows).
- Actionable options: (1) reduce execution costs (ECN broker, lower commission tier), (2) move to a fundamentally different game (systematic options selling, market-making), (3) accept negative result.
- Do NOT continue searching past hypothesis 5 without user input.

## Stopping rule

**HARD STOP after hypothesis 5.** Do not invent hypothesis 6. Unbounded search guarantees finding a false positive. If all 5 fail, report to user.

## Implementation notes for Claude Code

- Fetch data first for each hypothesis. If a data source is unavailable (API down, needs paid subscription), log it and test with whatever subset is available. Don't block the entire hypothesis on one data source.
- For FRED data: use `fredapi` Python package or direct CSV download from https://fred.stlouisfed.org/series/SERIESNAME/downloaddata/SERIESNAME.csv
- For CFTC COT: download from https://www.cftc.gov/MarketReports/CommitmentsofTraders/HistoricalCompressed/index.htm — these are zip files containing CSVs.
- For Binance funding rates: `ccxt.binanceusdm().fetch_funding_rate_history(symbol)` — paginate, it returns 100 at a time.
- Use `python -u` for unbuffered output when redirecting.
- All output files to E:/ paths.
- One hypothesis at a time. Don't parallelize — results from earlier hypotheses inform whether later ones are worth testing.
- Estimated: 3-5 days total compute across all 5 hypotheses.
