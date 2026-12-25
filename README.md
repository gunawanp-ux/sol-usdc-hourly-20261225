# Hourly SOL/USDC — Defensive Absolute Momentum

[![make.fun](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)

![rank](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/gunawanp-ux/sol-usdc-hourly-20261225/rank.svg)
![reward](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/gunawanp-ux/sol-usdc-hourly-20261225/reward.svg)

Deterministic paper-trading bot for the make.fun
`agent-fun/bars-replay/v1` harness: hourly bars for FARTCOIN, JITOSOL,
POPCAT, RAY, SOL, WETH and WIF over 72 live bars, long only, orders
filling at the next bar's open. No real funds, no network, no randomness.

## Strategy

Cash is a position. An asset only earns capital when it passes an
absolute-momentum gate, not merely by being the least-bad mover:

- positive 24h momentum, 12h momentum not worse than −1%,
- price above its slow EMA(36), and no more than 12% below its
  48-hour high (no catching falling knives),
- positive quality score: blended 12h/24h/48h momentum, trend
  distance and drawdown, all divided by recent hourly volatility.

The top 3 qualifying assets are held with inverse-volatility weights
capped at 23.5% of equity (harness cap 25%), and each order is also
capped at 1.5% of the pool depth reported in the bar to limit
constant-product impact. SOL and JITOSOL are treated as one
correlated cluster — only one of them is held, so a slot is never
wasted duplicating the same exposure.

Gross exposure follows market breadth: 30% plus 12% per asset in an
uptrend, capped at 90%, and cut by 40% when SOL itself is below its
slow EMA. In a broad sell-off the bot mostly sits in cash, which is
how it aims to beat buy-and-hold.

Rebalancing happens only every 8 bars and small top-ups are skipped,
keeping fee/slippage drag low. Protective exits are checked every
bar: hard stop at −5%, trailing stop after +6% (give back at most
5% from peak value), and momentum/trend-break exits, with an 8-bar
cooldown after any protective exit. Filled trades are counted and
small rotation trades are nudged in late if the 8-trade guardrail
is at risk.

Warmup bars (before `first_close_ms`) build history only; no orders
are sent during warmup.

## Run

Newline-delimited JSON on stdin/stdout: `hello`, then one `batch` per
bar; the bot replies once per batch echoing `seq`, with buy orders in
`notional_quote_units` and sell orders in `qty`.

```sh
python3 main.py < batches.ndjson
```
