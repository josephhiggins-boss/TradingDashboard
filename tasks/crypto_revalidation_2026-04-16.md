# Crypto strategies — post-fix re-bootstrap (2026-04-16)

## Outcome

All 3 shipped crypto strategies **FAIL** the promotion bar after re-validation through the corrected (post-commit `7846b41`) backtester. All remain `verified=False, capital_weight=0.0` in `_VERIFIED_ALLOCATIONS`.

Promotion bar: pooled n ≥ 30 across K=5 walk-forward folds; bootstrap 90% CI floor (p5) ≥ 1.0; costs deducted via `get_total_cost_pips(symbol)`.

| Strategy | Symbol | TF | Bars | Pooled n | PF (point) | p5 floor | Verdict |
|---|---|---|---|---|---|---|---|
| RSIMeanReversion | BTCUSD | H4 | 18,971 | 173 | 0.65 | **0.39** | KILL |
| EMACrossover     | ETHUSD | H4 | 18,971 | 71  | 1.24 | **0.73** | KILL |
| MTFPullback      | SOLUSD | H1 | 49,764 | 391 | 0.68 | **0.51** | KILL |

## Per-fold detail

### RSI BTCUSD H4 — 4/5 folds losing, -36k pips net
```
fold0: n= 36 PF=0.29 pnl= -4447p
fold1: n= 33 PF=1.06 pnl= +1846p
fold2: n= 35 PF=0.51 pnl= -4394p
fold3: n= 40 PF=0.60 pnl=-13662p
fold4: n= 29 PF=0.41 pnl=-15485p
```

### EMA ETHUSD H4 — 3/5 folds losing; point PF flattering
```
fold0: n= 11 PF=0.52 pnl=  -62p
fold1: n= 15 PF=1.98 pnl=+1814p
fold2: n= 16 PF=0.76 pnl= -226p
fold3: n= 19 PF=0.83 pnl= -344p
fold4: n= 10 PF=1.23 pnl= +229p
```
Point PF 1.24 is driven almost entirely by fold1; remove it and the aggregate goes negative. p5 = 0.73 confirms no lower-bound edge.

### MTFPullback SOLUSD H1 — 5/5 folds losing
```
fold0: n= 78 PF=0.87 pnl= -26p
fold1: n= 88 PF=0.13 pnl= -64p
fold2: n= 81 PF=0.69 pnl= -53p
fold3: n= 90 PF=0.78 pnl= -36p
fold4: n= 54 PF=0.42 pnl= -42p
```
Structurally net-losing across the entire 2020-08 → 2026-04 window — no sub-period of the Binance history where it works.

## Root cause

These three strategies shipped based on the pre-fix Oxford sweep (commit `7846b41`, 2026-04-15). Pre-fix sweep used next-bar-open entries + level-triggers while the live backtester uses `close[i]` + edge-triggers. On crypto H1 the pre-fix sweep produced 80/225 false-pass combos; post-fix the same grid passes only 2/225 and those two are near-breakeven ETH ALPHA20 variants.

The original commit-time PF claims (RSI BTC 1.78, EMA ETH 1.16, MTF SOL 1.31) were all from the broken sweep harness. None survive a proper K=5 walk-forward on the fixed backtester.

## Disposition

- Leave `_VERIFIED_ALLOCATIONS` entries for crypto strategies absent (defaults to `(False, 0.0)`). Signals will continue to log to the ledger with `status='gated_unverified'` per `runner.py` gating block.
- Do **not** iterate parameters on these three. Per the 2026-04-14 EMA/RSI trap rule: kill on fail, don't re-tune noise.
- Crypto execution path (binance_bridge.py, SOLUSD routing) remains wired but has no verified strategy to feed it. Keep infrastructure; it's cheap to hold and may be useful if a crypto edge appears from the commodity-transfer or future research track.

## Script + data

- Script: `scripts/bootstrap_crypto_shipped.py`
- Raw JSON: `data/bootstrap_crypto_shipped.json`
- Log: `tasks/logs/bootstrap_crypto_shipped.log`
- Data cache: `data/crypto_cache/*.parquet` (public ccxt binance spot, 2017-08 / 2020-08 → 2026-04)

## Next

Step 4: commodity-transfer research (XPT / Cu / WTI / XAG) with β-residual and entry-overlap gates. Crypto vertical is now a research graveyard until a fundamentally different edge source appears.
