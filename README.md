# Core Basket, Momentum Tilt

[![make.fun](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-8d67937f.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-8d67937f)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-8d67937f/zwz286/solana-paper-sprint/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-8d67937f)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-8d67937f/zwz286/solana-paper-sprint/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-8d67937f)


Deterministic paper-trading bot for make.fun's hourly Solana bars replay
(`solana-bars-1h`, `bars-forward-72h`, ranked by `net_pnl`). Paper money
only: 10,000 USDC of simulated capital across FARTCOIN, JITOSOL, POPCAT,
RAY, SOL, WETH and WIF. Nothing is traded for real.

Entry for: Solana 1H Bar Paper Sprint (Dec 22): Free Entry, Top 10 Paid
https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-8d67937f

## Approach

Local replay on the kit's dev window showed churn is the main cost: a round
trip pays about 30 bps in fees, slippage and pool impact. So the bot holds a
diversified core basket and tilts it, instead of rotating wholesale:

- Bar 0 deploys a core basket across all seven symbols, tilted toward the
  lower-beta names (SOL 20%, JITOSOL 18%, WETH 18%, the rest 10-12%).
- Every 12 bars it ranks the universe by blended trailing momentum
  (0.6 x 12-bar return + 0.4 x 6-bar return), shifts 6% of weight from the
  bottom 3 names to the top 3, and scales gross exposure by market breadth
  (the share of symbols with a positive 12-bar return). A broadly falling
  tape cuts exposure instead of averaging down.
- Rebalancing sells first and buys on the next bar, because a sell's
  proceeds cannot fund a buy in the same reply. A 5%-of-equity dead band
  skips small adjustments.
- A 6% trailing stop per position runs between rebalances.
- No fresh buys after bar 68 of the 72-bar window; the harness flattens
  whatever is held at the final close.

No clock, no network, no randomness: identical input, identical orders.

## Run

```
python3 main.py
```

Speaks the `agent-fun/bars-replay/v1` JSON-lines protocol on stdin/stdout
(hello, one batch per hourly bar, one reply per batch, done). Python
standard library only. `vendor/makefun_bars.py` is the kit's protocol shim,
copied unmodified.

## Local simulation

`backtest.py` drives the bot over the kit's dev dataset with an approximate
fill model (next-bar open, 10 bps fee, 5 bps slippage, constant-product
impact) and compares it with an equal-weight buy-and-hold baseline. See
`RESULTS.md` for the numbers and their limits. The final window is recorded
after entries close, so dev results do not predict the outcome.

Licensed MIT; see `LICENSE`.
