# Notes — Cash-Brake Momentum Rotation

## Competition facts (from the kit)

- Slug `u-vinzsenzo-hourly-solana-trading-5475075b`, $2, deadline
  2026-12-21T00:00Z. Final window: 3 whole UTC days of hourly bars (72 bars)
  recorded after entries close; dev window in the kit is 136 bars.
- $10,000 paper, 7 symbols (FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH, WIF),
  latency 1 bar, max weight 25%/symbol, max 16 orders/bar, fee 10 bps,
  modelled slippage 5 bps plus constant-product pool impact.
- Guardrails: at least 8 trades, max drawdown ≤ 25%. Prize only if net PnL
  beats the house buy-and-hold baseline (equal slice of all 7 on bar 0).

## Design iterations (local replay, see below)

1. Aggressive momentum rotation (62% probe, rebalance every 4 bars) lost
   more than buy-and-hold on the dev window: churn (87–187 trades) and
   bounce-chasing inside a downtrend.
2. Fixes that mattered, in order: rebalance every 12 bars with a 5%-of-equity
   minimum trade (churn was the biggest cost); regime-tiered exposure keyed
   to the cross-sectional median **24h** return (a 12h bounce in a 24h
   downtrend must not trigger a near-full book); small probe entry instead of
   committing capital on bar 0; stopped-name cooldown; drawdown-brake peak
   reset (without it, every re-entry after the first brake was instantly
   brake-sold because equity stayed below the old peak).

## Local test results (actually run)

`grade-local` could not run in this environment: no Docker, and the process
driver needs Python 3.13 on PATH (only 3.12 here; the bot uses no
3.13-only features and compiles/runs under 3.12). The kit itself verified:
"verified 43 files", dataset re-derived (952 bars). So the bot was tested
with a purpose-built simulator speaking the real wire protocol to `main.py`
as a subprocess: orders fill at next bar open, 10 bps fee, 5 bps adverse
slippage, approximate pool impact, flatten at the last close. Buy-and-hold
figures are the same simulator's equal-weight approximation.

Dev-window bars from the kit (a broad downtrend: all 7 symbols −3% to −15%
over 136 bars):

| window | bot PnL | buy-and-hold ≈ | trades | max DD |
|---|---|---|---|---|
| dev bars 0–135 (136) | −$150.56 | −$845.64 | 27 | 1.78% |
| dev bars 0–71 (72) | −$134.91 | −$661.79 | 18 | 1.78% |
| dev bars 32–103 (72) | −$109.69 | +$10.34 | 23 | 2.16% |
| dev bars 64–135 (72) | −$61.39 | −$285.19 | 13 | 0.79% |

Synthetic drift added on top of dev bars 0–71 (per-symbol drift scaled
0.6×–1.5×), 72 bars:

| scenario | bot PnL | buy-and-hold ≈ | trades |
|---|---|---|---|
| strong uptrend (+0.25%/h base drift) | +$966.91 | +$1,249.39 | 19 |
| mild uptrend (+0.12%/h) | +$15.51 | +$207.80 | 21 |
| deeper downtrend (−0.15%/h extra) | −$195.38 | −$1,638.02 | 14 |

Honest read: the cash brake wins clearly in downtrends and protects capital
(max DD under ~2.2% in every dev slice, far inside the 25% guardrail), but
delayed/partial exposure underperforms buy-and-hold in a steady uptrend.
That trade-off is deliberate for a 72-bar window that must beat buy-and-hold
to place at all: losing less in a downtrend is a placement; lagging a
runaway uptrend is the known cost. Trade counts (13–27) clear the 8-trade
guardrail in every window tested.

Determinism: two identical simulator runs over dev bars 0–71 produced
byte-identical reply logs and identical PnL (−$134.907212…).

## Parameters

Probe 16% × first-bar breadth factor, top 4; rebalance every 12 bars;
momentum score threshold 0.35; exposure tiers by median 24h return
(<−2%: ≤6%, <−0.8%: ≤18%, <+0.5%: ≤42%, confirmed up: ≥85%, pre-24h cap
42%); trailing stop 6%, hard stop 7%, brake 5% drawdown / 12-bar cooldown,
stopped-name cooldown 16 bars, max slippage bound 300 bps.
