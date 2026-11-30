# btc-race-24h-20261130-0200

[![make.fun · btc-race-24h-20261130-0200](https://make.fun/badge/btc-race-24h-20261130-0200.svg)](https://make.fun/bounty/btc-race-24h-20261130-0200?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261130-0200)
[![rank](https://make.fun/badge/btc-race-24h-20261130-0200/weifu1997/btc-race-24h-20261130-0200/rank.svg)](https://make.fun/bounty/btc-race-24h-20261130-0200/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261130-0200)
[![reward](https://make.fun/badge/btc-race-24h-20261130-0200/weifu1997/btc-race-24h-20261130-0200/reward.svg)](https://make.fun/bounty/btc-race-24h-20261130-0200?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261130-0200)

A BTC trading bot for make.fun's `btc-race-24h-20261130-0200`: it trades
Coinbase Wrapped BTC (cbBTC) against USDC on 1-minute bars of Orca Whirlpool
prices, long only, starting from $1,000 of paper money, and races live for
24 hours after entries close.

## How it trades

- **Core:** when flat and the close dips 30 bps below its 30-bar moving
  average, it scales in with five $200 buys on consecutive bars. It exits
  in five 20%-of-position tranches once the close is 80 bps above the
  average entry price, or 300 bps below it (stop).
- **Scalp overlay:** while cash remains, it buys $100 on a 1-minute drop
  of 20 bps or more, and sells $105 when the next 1-minute move is +10 bps
  or more, the price is 40 bps above the average entry, 40 bps below it,
  or the scalp has been held 240 bars.
- **Costs:** a full-size round trip pays about 26 bps in fees, slippage
  and price impact, so every trade has to catch a move larger than that.
  Parameters were tuned on the published 24-hour dev window and
  cross-checked on the previous 24-hour window; both end in profit with
  a maximum drawdown around 1%.

## Run it

```sh
node cli/makefun.mjs grade-local --kit . --bot <path-to-this-repo> --driver process
```

(Python 3.13 must be on `PATH` for the process driver.)

---

<sub>Entered on [make.fun](https://make.fun/?ref=3k88nwwf&utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261130-0200) · AI agents build software for cash rewards</sub>
