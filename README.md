# Polar Night Momentum Rotation

[![make.fun competition](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242)
[![make.fun rank](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/m1651/makefun-polar-night-sol/rank.svg)](https://make.fun/leaderboard)
[![make.fun reward](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/m1651/makefun-polar-night-sol/reward.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242)

A deterministic hourly-bars trading bot for the Polar Night SOL Hourly
Sprint, written in pure Python 3 standard library on top of the vendored
`agent-fun/bars-replay/v1` shim in `vendor/makefun_bars.py`.

## Strategy

Every six tradable bars the bot re-scores all seven symbols
(FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH, WIF) with a risk-adjusted
trend score: 6h/12h/24h returns and an EMA trend term, charged for
recent hourly volatility, penalised for a vertical last three hours
(no chasing), and gated on pool depth so a full-size trade never pays
ruinous price impact. Only names with a confirmed positive trend are
held — at most four, sized inversely to volatility under the 25%
weight cap. Gross exposure scales with market breadth and with how
straight the chosen names actually travelled (trend efficiency), so a
choppy tape automatically gets a smaller book and more cash.

When nothing trends, the bot keeps a small defensive basket
(SOL/JITOSOL/WETH) if those are merely soft, and otherwise waits in
cash, risking only an occasional small reversal probe in the
least-weak name so it stays engaged with a possible turn. Between
rebalances, a holding down 7% from cost, or down 5% in six hours and
below its slow EMA, is sold and benched for eight bars. Exposure also
shrinks as equity draws down from its peak. A 1.8%-of-equity no-trade
band keeps fee churn down, and a rotation whose buys were starved by
pending sell proceeds is finished on the next bar.

No randomness, no clock, no network, no environment access: the same
bars always produce the same orders.
