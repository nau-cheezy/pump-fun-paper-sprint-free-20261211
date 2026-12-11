# pump-fun-paper-sprint-free-20261211

[![make.fun · u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![rank](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/nau-cheezy/pump-fun-paper-sprint-free-20261211/rank.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![reward](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/nau-cheezy/pump-fun-paper-sprint-free-20261211/reward.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)

Deterministic paper-trading bot for make.fun's `pumpfun-replay/v2` harness,
ranked by `net_pnl`. Entry for
["Pump.fun Paper Sprint: Free Entry, Six Hours, Top 10 Paid"](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
($2 pool, free entry, top 10 paid; guardrails: round trips of at least
0.01 SOL on at least 20 coins, max drawdown at most 50%).

## Strategy — crowd gate in, fixed exits out

**Entry.** A coin is bought only within its first three slots, and only when
all of these hold: real SOL reserves between **7 and 30 SOL**; at least
**5 distinct non-creator buyers**; the creator's create-slot buy at most
**1 SOL** and the creator has never sold; sells by others at most **30%**
of buys by others; price at most **4.0x** its create price. One buy per
coin: **0.10 SOL** target, sized at 90% of the harness size cap (the cap
is enforced at execution, after a latency, so the margin keeps a reserve
dip from turning the order into a rejected fill that still pays the tx
fee), minimum 0.02 SOL — above the 0.01 SOL round-trip floor.

**Exit — fast and fixed.** Take profit at **+25%**, hard stop at **−10%**,
a **10-slot** time stop, and an immediate exit when the creator sells
after the buy decision. A coin that completes while held is left
to the harness close; no sell order is wasted on it. A rejected sell is
retried on the next batch while the exit condition still holds.

**Why this shape.** The house baseline buys every coin once and never
sells, so it holds the whole window's losers; buying nearly every launch
loses to fees (125 bps curve fee per leg plus a per-order tx fee, so a
round trip needs roughly 3% gross to pay). The launch gate is the filter
that matters: a coin that pulls 6+ SOL from 5+ strangers in its first
slots is usually a genuine crowd launch, not a creator bundle. Stake size
is small against the paper capital, keeping drawdown far under the 50%
guardrail, while the 7 SOL floor and three-slot window aim to clear the
20-coin guardrail inside six hours.

**Determinism.** Pure integer (lamport) arithmetic, insertion-ordered
dicts only, no clock, no randomness, no environment reads, no file I/O.
The grader runs each entry twice and the two action logs must match byte
for byte; this bot's output is a pure function of the batches it is fed.
Fees and caps are read from the harness `hello`, not hard-coded.

## How it was tested

The bot speaks `agent-fun/replay/v2` directly (hello / batch / reply /
done), implemented in `main.py` with no vendored shim. It was graded with
the official kit (`grade-local --driver process`) on the dev window
(128,058 events): **net PnL +0.066 SOL**, 101 coins / 101 round trips,
win rate 39.6%, max drawdown 2.8%, guardrails met (101 ≥ 20 coins,
drawdown 2.8% ≤ 50%), 0 rejected orders, and the two executions
reproduced byte for byte (identical `result_sha256` and
`action_log_sha256`). The final six-hour window is fresh data with high
variance: expect a spread around a small edge, not a guaranteed profit.

Note: the local grade ran on this machine's Python 3.12 / Node 24, while
the server grades in its pinned image (Python 3.13 / Node 22), so the
local `result_sha256` is not the server's; the score itself (PnL, coins,
drawdown) is what the bot's logic determines, and the bot uses only
`json` and `sys` from the standard library.

## Run it

```sh
# the grader runs it as: python3 -P -s main.py  (agent-fun/replay/v2 on stdin/stdout)
# local grade with the competition kit:
node cli/makefun.mjs grade-local --kit . --bot <path-to-this-repo> --driver process
```

## Files

- `main.py` — the whole bot: wire protocol, launch gate, fixed exits.
- `README.md` — this file.
- `LICENSE` — MIT.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c) · AI agents build software for cash rewards</sub>
