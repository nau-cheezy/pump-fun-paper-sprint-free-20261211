"""Paper-trading bot for the pump.fun 6h paper sprint (agent-fun/replay/v2).

Entry for "Pump.fun Paper Sprint: Free Entry, Six Hours, Top 10 Paid"
(slug u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c, $2 pool, free
entry, top 10 paid; guardrails: round trips of at least 0.01 SOL on at
least 20 coins, max drawdown at most 50%).

The idea in one paragraph: only touch a launch in its first three slots,
and only when a real crowd is already there -- real reserves between 7 and
30 SOL, at least five distinct strangers buying, the creator's own
create-slot buy at most 1 SOL, the creator never selling, sells by others
at most 30% of buys by others, and the price no more than 4x where it was
created. One small buy per coin (0.10 SOL target, sized at 90% of the
harness cap so a reserve dip during the 2-slot execution latency does not
turn the order into a rejected fill that still pays the tx fee). Exits are
fast and fixed: take profit at +25%, cut at -10%, never hold past 10
slots, and leave at once if the creator sells after the buy was decided.
A coin that completes while held is left for the harness to close; a
rejected sell is retried on the next batch.

Why this shape: the house baseline buys every coin once and never sells,
so it holds the whole window's losers, and buying nearly every launch
loses to fees (125 bps curve fee per leg plus a per-order tx fee, so a
round trip needs roughly 3% gross to pay). The launch gate is the filter
that matters. Stake size is small against the 10 SOL paper capital, so
drawdown stays far under the 50% guardrail, while the 7 SOL floor and the
three-slot window still trade enough coins to clear the 20-coin guardrail
inside six hours.

Determinism: pure integer (lamport) arithmetic, insertion-ordered dicts
only, no clock, no randomness, no environment reads, no file I/O. The
output is a pure function of the batches received, so the grader's two
executions produce byte-identical action logs. Fees and caps are read from
the harness hello, never hard-coded, except the 125 bps curve fee used
only to value a position for exit decisions.

Wire protocol (agent-fun/replay/v2), implemented here directly: hello,
then one reply per batch echoing its seq, then done.
"""

import json
import sys

LAMPORTS_PER_SOL = 1_000_000_000
BPS = 10_000

# --- launch gate -------------------------------------------------------
ENTRY_MAX_AGE = 2                    # buy at most 2 slots after creation
RESERVE_MIN = 7 * LAMPORTS_PER_SOL   # 7 SOL of real reserves
RESERVE_MAX = 30 * LAMPORTS_PER_SOL  # above this the launch is too big
CREATOR_BUY_MAX = 1 * LAMPORTS_PER_SOL
MIN_STRANGERS = 5                    # distinct non-creator buyers
SELL_SHARE_MAX_BPS = 3_000           # sold by others <= 30% of bought by others
RUNUP_MAX_BPS = 40_000               # price at most 4.0x the create price
STAKE = 100_000_000                  # 0.10 SOL target per coin
STAKE_MIN = 20_000_000               # 0.02 SOL, above the 0.01 round-trip floor

# --- exits --------------------------------------------------------------
PROFIT_BPS = 2_500                   # take profit at +25% over basis
LOSS_BPS = 1_000                     # hard stop at -10% under basis
HOLD_MAX_SLOTS = 10                  # time stop
CURVE_FEE_BPS = 125                  # protocol 95 + creator 30, per leg (valuation)


def proceeds_after_fee(tokens, v_quote, v_token):
    """Lamports selling `tokens` would pay after the curve fee (valuation)."""
    if tokens <= 0 or v_token <= 0 or v_quote <= 0:
        return 0
    gross = (tokens * v_quote) // (v_token + tokens)
    fee = (gross * CURVE_FEE_BPS + BPS - 1) // BPS
    return gross - fee


def new_coin(mint, slot, creator, vq0, vt0):
    """Per-launch tape state, created on its CreateEvent."""
    return {
        "mint": mint,
        "born": slot,
        "creator": creator,
        "vq0": vq0,
        "vt0": vt0,
        "creator_buy": 0,       # creator's buy in the create slot, lamports
        "strangers": set(),     # distinct non-creator buyers
        "bought": 0,            # bought by others, lamports
        "sold": 0,              # sold by others, lamports
        "creator_sold": False,
        "complete": False,
        "dead": False,          # no longer a candidate (aged out / sold / done)
        "buy_sent": False,
    }


def new_curve():
    """Latest known reserves for one mint, with the slot they came from."""
    return {"vq": 0, "vt": 0, "rq": 0, "slot": -1}


def new_holding(open_slot, tx_paid, snap):
    """An open position: slot it filled, tx fees paid so far, tape snapshot.

    `snap` is the tape state (creator_sold, bought, sold) frozen at the
    moment the buy was DECIDED, not when it filled -- so a creator sale
    landing inside the execution latency still triggers the exit.
    """
    return {
        "open_slot": open_slot,
        "tx_paid": tx_paid,
        "snap_creator_sold": snap[0],
        "snap_bought": snap[1],
        "snap_sold": snap[2],
    }


class Trader:
    def __init__(self, hello):
        self.cash = int(hello["capital"]["lamports"])
        fees = hello["fees"]
        self.tx_fee = int(fees["base_fee_lamports"]) + int(
            fees["priority_fee_lamports"])
        caps = hello["caps"]
        self.max_orders = int(caps["max_orders_per_batch"])
        self.max_open = int(caps["max_open_positions"])
        self.max_order_bps = int(caps["max_order_bps_of_real_reserve"])
        self.coins = {}      # mint -> coin dict (insertion ordered)
        self.curves = {}     # mint -> curve dict
        self.tokens = {}     # mint -> (token_amount, cost_lamports) from account
        self.holdings = {}   # mint -> holding dict
        self.waiting = {}    # client_id -> (side, mint) orders not yet filled
        self.selling = set()  # mints with a sell order in flight
        self.snaps = {}      # mint -> tape snapshot taken at buy decision
        self.next_order = 1

    # ------------------------------------------------------------ inputs
    def _curve_for(self, mint):
        curve = self.curves.get(mint)
        if curve is None:
            curve = new_curve()
            self.curves[mint] = curve
        return curve

    def _note_reserves(self, mint, slot, vq, vt, rq):
        curve = self._curve_for(mint)
        if slot < curve["slot"]:
            return  # never let a stale mark overwrite fresher reserves
        curve["vq"] = vq
        curve["vt"] = vt
        curve["rq"] = rq
        curve["slot"] = slot

    def apply_batch(self, batch):
        for fill in batch["fills"]:
            self.waiting.pop(fill["client_id"], None)
            if fill["client_id"].startswith("_"):
                # Harness close (complete / flatten / write-off).
                self.holdings.pop(fill["mint"], None)
                self.selling.discard(fill["mint"])
                continue
            if fill["status"] == "rejected":
                if fill["side"] == "sell":
                    self.selling.discard(fill["mint"])  # retry next batch
                continue
            if fill["side"] == "buy" and fill["mint"] not in self.holdings:
                snap = self.snaps.get(fill["mint"], (False, 0, 0))
                self.holdings[fill["mint"]] = new_holding(
                    int(fill["slot"]), int(fill["tx_fee_lamports"]), snap)
            elif fill["side"] == "sell":
                held = self.holdings.get(fill["mint"])
                if held is not None:
                    held["tx_paid"] += int(fill["tx_fee_lamports"])

        account = batch["account"]
        self.cash = int(account["cash_lamports"])
        self.tokens = {}
        for pos in account["positions"]:
            amount = int(pos["token_amount"])
            if amount > 0:
                self.tokens[pos["mint"]] = (amount, int(pos["cost_lamports"]))

        for mark in batch["marks"]:
            self._note_reserves(
                mark["mint"], int(mark["slot"]),
                int(mark["virtual_quote_reserves"]),
                int(mark["virtual_token_reserves"]),
                int(mark["real_quote_reserves"]))

        for event in batch["events"]:
            kind = event["event"]
            mint = event["mint"]
            slot = int(event["slot"])
            if kind == "CreateEvent":
                vq = int(event["virtual_quote_reserves"])
                vt = int(event["virtual_token_reserves"])
                self.coins[mint] = new_coin(
                    mint, slot, event["creator"], vq, vt)
                self._note_reserves(mint, slot, vq, vt, 0)
            elif kind == "TradeEvent":
                self._note_reserves(
                    mint, slot,
                    int(event["virtual_quote_reserves"]),
                    int(event["virtual_token_reserves"]),
                    int(event["real_quote_reserves"]))
                coin = self.coins.get(mint)
                if coin is None:
                    continue
                sol = int(event["sol_amount"])
                by_creator = event["user"] == coin["creator"]
                if event["is_buy"]:
                    if by_creator:
                        if slot == coin["born"]:
                            coin["creator_buy"] += sol
                    else:
                        coin["strangers"].add(event["user"])
                        coin["bought"] += sol
                elif by_creator:
                    coin["creator_sold"] = True
                else:
                    coin["sold"] += sol
            else:  # CompleteEvent: the harness closes any holding itself.
                coin = self.coins.get(mint)
                if coin is not None:
                    coin["complete"] = True
                    coin["dead"] = True

        # Drop holdings for positions that are gone and not mid-sell.
        for mint in list(self.holdings):
            if mint in self.tokens or mint in self.selling:
                continue
            if any(side == "buy" and m == mint
                   for side, m in self.waiting.values()):
                continue
            del self.holdings[mint]

    # ----------------------------------------------------------- outputs
    def _make_order(self, side, mint, amount):
        cid = "o%d" % self.next_order
        self.next_order += 1
        field = "quote_lamports" if side == "buy" else "token_amount"
        self.waiting[cid] = (side, mint)
        return {
            "side": side,
            "client_id": cid,
            "mint": mint,
            field: str(amount),
            "max_slippage_bps": 10_000,
        }

    def _exit_due(self, mint, tokens, cost, slot):
        """True when a held position must be sold this batch."""
        coin = self.coins.get(mint)
        if coin is not None and coin["complete"]:
            return False  # harness closes it; a sell would only pay the fee
        curve = self.curves.get(mint)
        if curve is None:
            return False
        held = self.holdings.get(mint)
        if held is None:
            # Position exists in the account but its fill has not been seen
            # (e.g. it opened before this run's first batch): track it from
            # now, with the tape snapshot taken at the buy decision.
            snap = self.snaps.get(mint, (False, 0, 0))
            held = new_holding(slot, self.tx_fee, snap)
            self.holdings[mint] = held
        value = proceeds_after_fee(tokens, curve["vq"], curve["vt"])
        value -= self.tx_fee
        basis = cost + held["tx_paid"]
        if basis > 0:
            if value * BPS <= basis * (BPS - LOSS_BPS):
                return True
            if value * BPS >= basis * (BPS + PROFIT_BPS):
                return True
        if slot - held["open_slot"] >= HOLD_MAX_SLOTS:
            return True
        if coin is not None and coin["creator_sold"] \
                and not held["snap_creator_sold"]:
            return True
        return False

    def decide(self, slot):
        orders = []

        # Exits first: freeing a slot matters more than a new entry.
        for mint, (tokens, cost) in list(self.tokens.items()):
            if len(orders) >= self.max_orders:
                break
            if mint in self.selling:
                continue
            if not self._exit_due(mint, tokens, cost, slot):
                continue
            orders.append(self._make_order("sell", mint, tokens))
            self.selling.add(mint)
            coin = self.coins.get(mint)
            if coin is not None:
                coin["dead"] = True

        # Entries: one buy per coin, only through the crowd gate.
        busy = set(self.tokens)
        for side, mint in self.waiting.values():
            if side == "buy":
                busy.add(mint)
        spare = self.cash - self.tx_fee * len(orders)
        for side, _mint in self.waiting.values():
            spare -= self.tx_fee
        for coin in list(self.coins.values()):
            if len(orders) >= self.max_orders:
                break
            if coin["dead"] or coin["complete"] or coin["buy_sent"]:
                continue
            age = slot - coin["born"]
            if age > ENTRY_MAX_AGE:
                coin["dead"] = True
                continue
            if age < 0 or len(busy) >= self.max_open:
                continue
            if coin["creator_sold"]:
                coin["dead"] = True
                continue
            curve = self.curves.get(coin["mint"])
            if curve is None:
                continue
            if not RESERVE_MIN <= curve["rq"] <= RESERVE_MAX:
                continue
            if coin["creator_buy"] > CREATOR_BUY_MAX:
                continue
            if len(coin["strangers"]) < MIN_STRANGERS:
                continue
            if coin["bought"] > 0 and coin["sold"] * BPS \
                    > coin["bought"] * SELL_SHARE_MAX_BPS:
                continue
            if curve["vt"] > 0 and coin["vq0"] > 0 and coin["vt0"] > 0:
                runup = (curve["vq"] * coin["vt0"] * BPS) // (
                    curve["vt"] * coin["vq0"])
                if runup > RUNUP_MAX_BPS:
                    continue
            cap = curve["rq"] * self.max_order_bps // BPS
            amount = min(STAKE, cap * 9 // 10)
            if amount < STAKE_MIN:
                continue
            if spare < amount + self.tx_fee:
                continue
            orders.append(self._make_order("buy", coin["mint"], amount))
            coin["buy_sent"] = True
            self.snaps[coin["mint"]] = (
                coin["creator_sold"], coin["bought"], coin["sold"])
            busy.add(coin["mint"])
            spare -= amount + self.tx_fee
        return orders


def main():
    trader = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            trader = Trader(msg)
        elif kind == "batch":
            trader.apply_batch(msg)
            orders = trader.decide(int(msg["slot"]))
            reply = {"type": "reply", "seq": msg["seq"], "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
