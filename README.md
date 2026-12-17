# Solana Hourly Breakout Bot II

[![Free Solana Hourly Bars Sprint II](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b)
[![Rank](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b/bigmaster959-new/solana-hourly-2/rank.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b)
[![Reward](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b/bigmaster959-new/solana-hourly-2/reward.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b)

A trading bot for the Free Solana Hourly Bars Sprint II on
[make.fun](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b):
72 scored hourly bars across seven Solana assets, long only, ranked on
net PnL, with a prize only for beating equal-weight buy-and-hold.

## Strategy

Breadth sets the throttle, breakouts pick the names:

- The median 24h return across the basket gauges the regime. A broad
  rise runs ~98% invested (cash loses to buy-and-hold then); a broad
  fall cuts exposure to about a third, where losing less already
  beats the baseline.
- Names are ranked by risk-adjusted drift (12h/36h return over
  realised volatility), closeness to their 48h high, and which side
  of the slow 34h average they sit on. Only names clearing a strict
  score bar are bought, four at a time, inverse-volatility weighted
  under the 25% per-name cap.
- Held names get a hysteresis bonus so near-tied challengers do not
  force swaps; every round trip costs roughly 30 bps.
- Exits are faster than entries: a 5.5% fall from the best close
  since entry, or a close under the slow average with a negative 6h
  return, sells at the next open.
- Small 3% scout positions rotate late in the window if fills are
  short of the 8-trade guardrail.

On the kit's dev window (a falling tape) this finished ahead of the
equal-weight buy-and-hold baseline in local simulation, with
drawdown well inside the 25% guardrail.

## Running it

`main.py` is the entrypoint (Python 3, standard library only, no
network). It speaks the `agent-fun/bars-replay/v1` NDJSON protocol:
`hello`, `batch` and `done` lines on stdin, one `reply` line with
orders per batch on stdout. Fully deterministic — the same bars
always produce the same orders.

## License

MIT — see [LICENSE](LICENSE).
