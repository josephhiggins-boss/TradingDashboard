# Research: New FX/Crypto Strategy Sources for ForexTrader

Date: 2026-04-15
Context: Shipped thin-n FX strategies (EMA NZDUSD, RSI USDJPY, RSI AUDUSD) failed 22-year Dukascopy deep-n bootstrap. Only DELTA20_ER XAUUSD survives. Need fundamentally different edge sources.

## TL;DR

Ranked by expected edge durability after 22-year deep-n bootstrap with costs:

1. **London session breakout on EURUSD, GBPUSD, EURGBP (H1)** — highest conviction. Documented >20 years (Crabel 1990, Dunis & Williams 2002, Zarattini & Aziz 2023). Wide TPs, cost-robust after coil-range filter. Compatible with close[i] + edge-trigger if trigger is "H1 close breaks Asian extreme + 0.2 ATR buffer".
2. **Carry + trend filter on AUDJPY / NZDJPY (D1)** — 40 years of academic support (Lustig/Roussanov/Verdelhan 2011, Brunnermeier/Nagel/Pedersen 2008, Koijen et al. 2018). Holds days-to-weeks; swap income dominates cost.
3. **Regime-conditional mean reversion on EURGBP / AUDNZD / USDCHF (H1)** — *conditional* ADX<20 + narrow-BB filter, not the unconditional RSI approach that just failed.
4. **Post-FOMC volatility mean reversion pooled (USDJPY, EURUSD, XAUUSD, H1)** — Lucca/Moench 2015, Savor/Wilson 2013. Must pool across symbols to clear n>=30/fold.
5. **DXY-filtered EURUSD momentum (H4)** — cheapest, lowest conviction; partially tautological (DXY is 58% EUR).

**Dead ends**: pure carry without trend (2008/2020 kill p5), Tokyo ORB on majors (spreads), month-end London fix (retail fill quality), post-NFP drift (n<30 even pooled), any OHLC transform (same edge source as failed family).

---

## Family 1: Carry / Interest-Rate Differential

**Evidence**: Lustig/Roussanov/Verdelhan 2011 RFS (HML-FX, Sharpe ~0.5 unlevered); Brunnermeier/Nagel/Pedersen 2008 (negative skew, 90/10 regime); Koijen/Moskowitz/Pedersen/Vrugt 2018 JFE (carry as cross-asset factor, FX Sharpe ~0.6); DB G10 Harvest Index, AQR Style Premia.

**Parameterization**:
- Universe: AUDJPY, NZDJPY, AUDCHF, NZDCHF.
- D1 timeframe. Enter long carry pair when 20d swap credit > 0 AND 50-EMA(D1) rising.
- Stop 3.0 * ATR(20,D1). TP trailing 2.5 ATR or 20d Donchian exit.
- Kill-switch: AUDJPY 20d realized vol > 95th percentile -> flat.

**Cost**: ~3 pips round-trip entry+exit. 10-day hold @ +0.8 pip/day swap = +8 pips. Net +5 pips from swap alone before price move. This is why carry clears the bar.

**Risks**: 2008/2011/2015-Aug/2020-Mar/2022-Mar unwinds (-8 to -15% in days); broker-specific swap quotes (MT5 swap history must be stored alongside OHLC); 2005-2007 peak-carry era won't recur — split-sample 2003-2012/2012-2020/2020-2026, require each > 1.0.

**Expected cost-inclusive PF**: 1.15-1.35 with trend filter; 0.95-1.10 without (fails).

---

## Family 2: Session Breakout

**Evidence**: Crabel 1990 (original ORB); Dunis & Williams 2002 (London-open EURUSD/GBPUSD); Zarattini & Aziz 2023 SSRN (modern ORB, SPY ~1.6 PF gross, structure ports to FX); BIS Triennial (London 07-10 UTC + NY 13-16 UTC dominate FX volume; Tokyo thin outside USDJPY).

**Parameterization**:
- Universe: EURUSD, GBPUSD, EURGBP (London); USDJPY, EURUSD, XAUUSD (NY).
- H1 bars. Asian range = high/low 22:00-06:00 UTC.
- Long: first H1 close >= 07:00 UTC where close > Asian_high + 0.2*ATR(20,H1). Short symmetric.
- Stop: min(opposite Asian extreme, 1.5 ATR). TP 2.5 * ATR(20,H1). Time-stop 15:00 UTC.
- **Coil filter**: only trade when Asian range < 0.8 * ATR(20,D1).

**Cost**: EURUSD/GBPUSD London ~0.8-1.2 pip round trip; TP ~18-25 pips on EURUSD H1. Cost 5-7% of target. Strong margin.

**Risks**: 2015-01 CHF, 2016 Brexit, 2020-03 COVID whipsaws — skip days with ECB/BoE/NFP in window; grid-test buffer [0.1/0.2/0.3] × filter [0.6/0.8/1.0] for knife-edge detection; use 1.5 pip flat for pre-2015 EURUSD, 2.0 pip for pre-2010 GBPUSD.

**Live-backtester compatibility**: uses close[i] + edge trigger exclusively. No next-bar-open dependency; this is what killed the Oxford crypto sweep, and we avoid it deliberately.

**Expected cost-inclusive PF**: 1.20-1.50. Top-shelf candidate.

---

## Family 3: Vol-Scaled / Cross-Asset Momentum

**Evidence**: Moskowitz/Ooi/Pedersen 2012 JFE (TS momentum, Sharpe ~1.3 gross); Baltas/Kosowski 2013 (FX subset); Menkhoff/Sarno/Schmeling/Schrimpf 2012 JFE (FX momentum weaker than equity/commodity).

**3a. Vol-scaled TS momentum D1**: Universe EURUSD/GBPUSD/USDJPY/AUDUSD/USDCAD/USDCHF/XAUUSD. Sign of 60d return on D1, size to 10% annualized vol per leg. Stop 2 ATR, trail 3 ATR.

**3b. DXY-filtered EURUSD H4**: long EURUSD Donchian(20) breakouts only when DXY < DXY 50-EMA on H4. Stop 1.5 ATR, TP 2.5 ATR.

**3c. AUDJPY regime gate**: AUDJPY D1 > 200-EMA = risk-on flag; gate long carry/AUD breakouts on flag. Overlay not standalone.

**Risks**: 2018-2020 TS-momentum drawdown (SG CTA) dominates p5 tail; DXY is 58% EUR so DXY-filter partially tautological — ablation vs. pure EURUSD 50-EMA filter required; AUDJPY-S&P correlation was ~0.1 pre-2008, ~0.6 post — regime-split test.

**Expected cost-inclusive PF**: 1.10-1.25 TS D1; 1.05-1.15 DXY-filtered H4; AUDJPY gate adds 0.05-0.10 PF.

---

## Family 4: Regime-Conditional Mean Reversion

**Evidence**: Jegadeesh 1990 (short-term reversal); Neely & Weller 2013 (decline of simple MR, persistence of regime-conditional); EURGBP/AUDNZD structurally range-bound.

**Parameterization**:
- Universe: EURGBP, AUDNZD, USDCHF. (EURCHF excluded: pre-2015 SNB peg, post-2015 sample too short.)
- H1. Filter: ADX(14,H1)<20 AND BB(20,2.0) width < P30 of trailing 500.
- Entry long: close < lower BB AND RSI(7)<20. Short symmetric. (RSI(7), not 14.)
- Stop 1.0 ATR beyond entry-bar extreme. TP max(1.8 ATR, 15 pips).
- **Regime-exit**: ADX > 25 -> flat immediately.

**Cost**: EURGBP ~1.0-1.5 pip spread vs. 15-25 pip targets. Marginal without filter — unconditional MR is exactly what just died in the bootstrap.

**Risks**: filter cuts samples — verify n/fold ~300 before promotion; regime-break days cost 3-5 ATR, capped by ADX exit; 2:1 SL:TP is hit-rate-sensitive, watch p5.

**Expected cost-inclusive PF**: 1.10-1.25 with filter; ~0.95 without.

---

## Family 5: Event-Anchored

**Evidence**: Lucca/Moench 2015 JF (pre-FOMC drift); Savor/Wilson 2013 JFQA (macro announcement premium); Mueller/Tahbaz-Salehi/Vedolin 2017 JF (FOMC FX vol).

**5a. Post-FOMC vol MR (the keeper)**:
- Universe USDJPY, EURUSD, XAUUSD. 4h post-release window (~19:00-23:00 UTC).
- If realized range > 2.5 * 20d avg H1 range, counter-trend entry at +1 ATR extension from release price.
- Stop 1.5 ATR, TP 2.0 ATR, 24h time-stop.
- Sample budget: 8 FOMC/yr × 3 × 22 × ~0.45 filter = n~250; K=5 -> ~50/fold. **Must pool symbols** for bootstrap.

**5b. Pre-FOMC drift H4**: low conviction, unclear post-2023 Fed regime; not prioritized.

**5c. Month-end London fix**: rejected — institutional flow, retail MT5 can't compete at 16:00.

**5d. Post-NFP drift**: rejected — ~264 events in 22 years, post-filter <100, fails n>=30/fold.

**Event data sources**:
- FOMC: federalreserve.gov/monetarypolicy/fomccalendars.htm back to 1994.
- NFP: BLS first-Friday schedule.
- ECB: ecb.europa.eu/press/calendars.
- Action: build `events/fomc.csv`, `events/ecb.csv` (UTC) before backtest.

**Cost**: event entries cross widened spreads (2-5x). Use 3 pip event-cost model, not 1.5. Post-FOMC USDJPY TP 2 ATR ~= 30 pips vol-expanded — still clears.

**Risks**: event windows overlap session-breakout family — event strategy must veto session-breakout same day/symbol; 5 Fed regimes in 22 years (pre-ZLB, ZLB-I, hike-I, ZLB-II/QE, hike-II) — require edge in >= 3 of 5.

**Expected cost-inclusive PF**: 1.15-1.30 pooled.

---

## Shortlist (implementation-priority order)

1. **London breakout**: EURUSD/GBPUSD/EURGBP H1, Asian 22:00-06:00 UTC range, buffer 0.2 ATR, coil-filter 0.8 ATR(D1), SL min(opposite, 1.5 ATR), TP 2.5 ATR, time-stop 15:00 UTC.
2. **Carry + trend**: AUDJPY/NZDJPY D1, 50-EMA rising + 20d swap credit > 0, SL 3 ATR, TP trail 2.5 ATR / 20d Donchian, vol kill-switch P95.
3. **Range MR**: EURGBP/AUDNZD/USDCHF H1, ADX<20 + BB width <P30, close<lower BB + RSI(7)<20, SL 1 ATR, TP max(1.8 ATR, 15 pips), regime-exit ADX>25.
4. **Post-FOMC vol MR**: USDJPY/EURUSD/XAUUSD H1 pooled, fade >2.5x avg range in 4h post-release, SL 1.5 ATR, TP 2.0 ATR, 24h time-stop. Requires `events/fomc.csv`.
5. **DXY-filtered EURUSD**: H4 Donchian(20) breakout filtered by DXY<DXY 50-EMA H4, SL 1.5 ATR, TP 2.5 ATR. Must beat pure-EURUSD-EMA-filter ablation.

---

## Dead ends

- Tokyo ORB on majors (spreads/liquidity).
- Pure carry no trend (2008/2020 tails).
- Month-end London fix (retail fill quality).
- Post-NFP drift (n<30 even pooled).
- Sunday-gap / day-of-week effects (<3 pips, cost eats them).
- ML feature-soup on pure OHLC (same edge source that just failed).
- Ichimoku / Heiken-Ashi / price-action patterns (OHLC transforms).
- Crypto basis / funding-rate carry (outside H1/H4 MT5+Binance FX scope; separate doc).

---

## Open questions

1. Does MT5 broker provide per-symbol swap history to 2003, or must we reconstruct from policy rates + OIS + markup estimate? Reconstruction inflates p5 tail.
2. Spread model 2003-2010: Dukascopy feed likely overstates tradeability; apply 1.5 pip EURUSD/GBPUSD pre-2015, 2.5 pip JPY crosses pre-2010; sensitivity analysis mandatory.
3. Verify pooled FOMC n>=30/fold empirically before promoting candidate 4.
4. Split-sample AUDJPY regime gate pre-/post-2008 (correlation structure shift).
5. DST handling in session breakout: Europe/London local time, not fixed UTC offset. Verify backtester bar semantics.
6. Enforce shared parameters within family; only ATR/pip scaling allowed per-symbol. Per-symbol overfit likely contributed to the current thin-n failure.

---

## Promotion bar

n >= 30 pooled across K=5 walk-forward folds; p5 cost-inclusive PF floor >= 1.0; TP_atr >= 2.0; close[i] + edge-trigger compatible; shared parameters within family. If a shortlist candidate fails any, kill it — do not iterate parameters on a failing candidate. That was the EMA/RSI trap.
