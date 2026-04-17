# H5 — Crypto funding contrarian: KILL (0/3 survivors)

Date: 2026-04-17
Script: `scripts/h5_crypto_funding.py` (pagination fixed this run — prior
cached files had only 1000 rows per symbol covering ~1yr; full history is
6200–7233 rows spanning 2019-09 through 2026-04-17)
Raw results: `data/h5_crypto_results.json`

## Pre-check (Spearman ρ, funding_rate[lag=1 settlement] vs forward 5d return)

| Symbol | Funding rows | Range | ρ | Sign expected | Sign observed |
|---|---|---|---|---|---|
| BTCUSD | 7233 | 2019-09-10 → 2026-04-17 | **-0.0413** | − (contrarian) | ✅ |
| ETHUSD | 6999 | 2019-11-27 → 2026-04-17 | +0.0552 | − (contrarian) | ❌ (momentum) |
| SOLUSD | 6200 | 2020-09-13 → 2026-04-17 | +0.0310 | − (contrarian) | ❌ (momentum) |

**Only BTC has the hypothesized contrarian sign.** ETH and SOL show the
opposite sign (funding predicts *same*-direction returns, not reversals) —
which on its own would be a momentum rather than contrarian signal. We
didn't test the momentum direction; the plan was contrarian and the plan
is what we kill on.

## Execution (H4 bars, K=5 walk-forward, costs deducted, SL=1.5·ATR, TP=3·ATR)

| Symbol | Signal days | n | PF | floor |
|---|---|---|---|---|
| BTCUSD | 1645 | 71 | 0.642 | 0.347 |
| ETHUSD | 1827 | 83 | 0.760 | 0.424 |
| SOLUSD | 2330 | 136 | 0.561 | 0.358 |

All three cells fail both gates (point PF < 1.0 and floor < 1.0).

## Verdict

**KILL H5.** The FUNDING_THRESH_HIGH=0.0003 / THRESH_LOW=-0.0001 contrarian
signal does not produce positive expectancy on any of BTC/ETH/SOL after cost.

The ETH/SOL wrong-sign finding is informative: in 2020+ crypto, extreme
funding is *not* systematically reverted. Positioning crowding doesn't
unwind on the 5-day horizon the way it used to. BTC preserves a small
contrarian tilt (ρ=-0.04) but not enough to beat the cost + SL/TP hurdle.

Per kill-on-fail: no threshold re-tuning, no variant-switching to momentum.

## Next

All 5 hypotheses complete. Final synthesis report comes next.
