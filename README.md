# Cash-Brake Momentum Rotation — Hourly Solana Paper Trading

[![make.fun bounty](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b)
![rank](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/zalana28/solana-hourly-sprint-entry/rank.svg)
![reward](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/zalana28/solana-hourly-sprint-entry/reward.svg)


Bounty: https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b

An automated hourly trading bot for the make.fun **Hourly Solana Trading Bot
Sprint**: $10,000 of paper money across seven Solana assets (FARTCOIN,
JITOSOL, POPCAT, RAY, SOL, WETH, WIF) on hourly bars replayed from on-chain
prices recorded after entries close. Nothing is traded for real. Places go by
net PnL, and an entry must beat buy-and-hold to qualify for a placement reward.

## Strategy

The final window is only 3 days (72 hourly bars) with no warm-up history, so
the bot is built around one asymmetry: **cash beats buy-and-hold in a
downtrend, and concentrated momentum can beat it in an uptrend** — while
bounce-chasing inside a downtrend loses more than buy-and-hold.

- **Probe entry (bar 0):** a small slice (scaled by first-bar breadth) into
  the four strongest first bars, ranked by return per unit of range. This
  seeds the trade count without committing the book before any regime is
  visible.
- **Regime-tiered exposure:** every 12 bars the book rebalances toward
  target weights, but total exposure is tiered by the cross-sectional median
  24h return — bear regime ≈ near-cash, neutral ≈ partial, confirmed
  uptrend (24h and 12h medians both positive) ≈ near-full. A 12h bounce
  inside a 24h downtrend is still treated as a downtrend. Before 24h of
  history exists, exposure is capped at partial.
- **Vol-adjusted momentum rotation:** names are scored on 3h/6h/12h/24h
  returns divided by hourly volatility, trend-gated by price vs its trailing
  mean. Only positive-score names (top 4, each under the 25% weight cap) get
  weight; the rest of the book is cash. Small rebalances (<5% of equity) are
  skipped — in local replay, churn was the single biggest cost.
- **Hourly guards:** per-position trailing stop (6% below peak close since
  entry) and hard stop (7% below cost), a 16-bar no-rebuy cooldown for
  stopped names, and a portfolio drawdown brake (5% below equity peak →
  exit to cash, 12-bar cooldown, peak baseline reset so re-entry is not
  instantly brake-sold).
- **Deterministic:** no clock, no randomness, sorted iteration everywhere;
  two executions produce byte-identical action logs.

## Layout

- `main.py` — the bot (Python 3.13, standard library only), speaking
  `agent-fun/bars-replay/v1` on stdin/stdout.
- `vendor/makefun_bars.py` — the competition kit's Python shim, vendored
  byte-identical as the template requires.
- `NOTES.md` — design notes and local replay results.
- `LICENSE` — MIT.

Orders decided on a bar fill at the next bar's open under the harness's fee,
slippage and pool-impact model; the bot bounds `max_slippage_bps` at 300 and
respects the weight cap, min-notional and order-count caps from `hello`.