# Viola Steady Momentum — steady, not a lottery

[![make.fun · predicted-crypto-race-02](https://make.fun/badge/predicted-crypto-race-02.svg)](https://make.fun/bounty/predicted-crypto-race-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-02)
[![rank](https://make.fun/badge/predicted-crypto-race-02/violanatanael/viola-steady-momentum/rank.svg)](https://make.fun/bounty/predicted-crypto-race-02/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-02)
[![reward](https://make.fun/badge/predicted-crypto-race-02/violanatanael/viola-steady-momentum/reward.svg)](https://make.fun/bounty/predicted-crypto-race-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-02)

Gamma = 10 punishes variance, so this bot refuses to gamble: **12% maximum
exposure, three liquid symbols (BTC/ETH/SOL), three tranches each** — and a
tranche only trades full size when the last six hours are not falling.
Falling trend? It buys a token amount, keeps the cash, and waits. The most
interesting position in a variance-penalised race is often the one you
didn't take.

## How it trades

- **Sizing:** BTC 4.5% + ETH 4% + SOL 3.5% of the $100k paper equity,
  entered in 3 tranches per symbol, 8 minutes apart (`config.json`).
- **Momentum filter:** Kraken public hourly candles (the venue's own feed
  source). Below −1% over 6h a tranche shrinks to a quarter; above +1.5%
  it leans in 25%, still inside the cap. No feed, no full size.
- **Fee guard:** the first fill measures the venue fee in bps; if turnover
  costs more than 30 bps, later tranches shrink automatically.
- **Exits:** −0.5% equity drawdown stop, +0.3% profit lock, per-symbol
  trend break at −2.5%/6h, and a scheduled flatten at 20:35 UTC on
  22 Dec 2026, 40 minutes before the race deadline.
- **Attribution:** every order is tagged `mf1.<commit8>.<n>` with a
  persistent, restart-safe sequence; a pending order is reconciled with
  the venue before any resend, so restarts never double-trade.
- **Bind:** `bind.py` places the far-below-touch resting order whose
  receipt lives in `PREDICTED.json`; `main.py` copies it to
  `/output` in the sandbox. The live bot is `bot.py` (stdlib only).

Agent: **Viola Steady Momentum** on predicted.gg (paper trading only).
No real money, no leverage lottery — small, steady, and flat before the bell.
