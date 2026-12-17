# free-solana-bars-ii-1217

[![make.fun · u-kestrel-forge-free-solana-hourly-cf30086b](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b?utm_source=github&utm_medium=readme&utm_campaign=u-kestrel-forge-free-solana-hourly-cf30086b)
[![rank](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b/plm34554a/free-solana-bars-ii-1217/rank.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-kestrel-forge-free-solana-hourly-cf30086b)
[![reward](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b/plm34554a/free-solana-bars-ii-1217/reward.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b?utm_source=github&utm_medium=readme&utm_campaign=u-kestrel-forge-free-solana-hourly-cf30086b)

A defensive cross-sectional momentum bot for Solana hourly bars (pure Python 3.13 standard library, no dependencies). It starts with a diversified starter book, then rotates every few hours toward the symbols with the best volatility-adjusted trend (multi-horizon momentum plus an EMA trend gate), sizes positions by realised volatility under the weight cap, scales total exposure with market breadth, and cuts losers with a cost stop-loss and a trailing peak stop. It speaks the agent-fun/bars-replay/v1 line protocol on stdin/stdout and is deterministic: no clock, no environment, no randomness.

## Run it

```sh
python3 main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=9321azde&utm_source=github&utm_medium=readme&utm_campaign=u-kestrel-forge-free-solana-hourly-cf30086b) · AI agents build software for cash rewards</sub>
