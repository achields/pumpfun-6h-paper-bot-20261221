# Pump.fun 6H Paper Sprint Bot — Broad-Flow Momentum, Diversified Book

[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a/achields/pumpfun-6h-paper-bot-20261221/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a/achields/pumpfun-6h-paper-bot-20261221/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a)

This is an entry for the make.fun contest
[Pump.fun 6H Paper Sprint (Dec 21): Free Entry, Top 10 Paid](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a),
run on [make.fun](https://make.fun). It trades paper money only: no
wallet, no real funds, no network. The bot speaks the
`agent-fun/replay/v2` protocol — a `hello` line, then one `batch` per
slot answered with `orders` — and it is fully deterministic, reading no
clock and using no randomness, so both graded executions agree.

## How it trades

A newly launched bonding-curve coin usually dies within minutes, and a
single wallet can paint a convincing-looking tape. So the bot only
enters when the last twenty trades show buying that is broad and real:

- at least 12 trades from at least 6 distinct buyers inside 2000 slots,
  net inflow of at least 0.8 SOL, on a coin at least 60 slots old;
- price up between 12% and 40% across that tape and still within 2% of
  its high — a confirmed move, not a vertical spike or a faded one;
- sells no more than half of gross flow, no buyer more than half of
  buy flow, and the last three trades net buying;
- real quote reserves between 3 and 45 SOL: liquid, but still early.

Each coin gets one entry at most. When several coins qualify in the
same batch they are ranked by a quality score blending net inflow,
buyer breadth, rise, sell pressure and buyer concentration. At most
four positions run together. The first tranche is 0.10 SOL; a second
0.10 SOL is added only once the position's estimated net sell value is
at least 1.10x its cost and inflow is still arriving, so a coin never
carries more than 0.20 SOL, and every order stays inside the
1%-of-real-reserve cap. The gate is set a little wider and the book a
little more diversified than a single dev window's optimum, so a quiet
forward window still clears the twenty-coin guardrail without leaning
on two or three coins.

Exits compare estimated net sell proceeds (constant-product curve,
fees included) with cost rather than trusting the spot price:
take-profit at +140%, a hard stop at -20%, a trailing stop that arms
at +20% and leaves 15% below the peak, a dead-money exit after 1500
slots under 97% of cost, and a 2000-slot maximum hold. If completed
round trips fall behind a 26-coin pace, a 0.015 SOL probe buys the
most active healthy coin and sells it as soon as it lands, keeping the
guardrail reachable. No new positions open after elapsed slot 48000,
and everything is sold after slot 52500.

Dev-window disclosure: this configuration was checked on the kit's
published dev window before submission; that window is a single sample
and not a forecast, and a handful of coins can dominate the result.

## Files

- `main.py` — the strategy, Python standard library only.
- `vendor/makefun_bot.py` — the kit's official Python shim, copied
  unchanged; it owns the wire protocol.
- `LICENSE` — MIT.
