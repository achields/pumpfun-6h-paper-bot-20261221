"""Broad-flow momentum bot for the Pump.fun 6H paper sprint.

Protocol: agent-fun/replay/v2.  The harness sends a ``hello`` line, then
one ``batch`` line per slot (events, marks, fills, account); this bot
answers every batch with ``orders``.  Everything here is a pure function
of the batches seen so far -- no clock, no randomness, no I/O -- so the
two graded executions produce identical action logs.

Idea: a fresh bonding-curve coin is only worth touching when buying is
broad rather than one wallet painting the tape.  Entries therefore look
at the last twenty trades and demand many distinct buyers, real net
inflow, a confirmed but not vertical rise, limited sell pressure and
limited buyer concentration.  Positions are small, at most four run at
once, a second tranche is added only after the first is in profit with
flow still arriving, and exits are decided by the estimated net sell
proceeds of the whole position versus its cost.  A tiny probe round
trip keeps the twenty-coin guardrail on pace when qualifying entries
are scarce, and the book is flattened well before the window ends.
"""

import os
import sys
from collections import deque

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")
)

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- window shape -------------------------------------------------------
WINDOW_SLOTS = 54_000          # six hours of slots
NO_NEW_AFTER = 48_000          # elapsed slots; stop opening positions
FLATTEN_AFTER = 52_500         # elapsed slots; sell everything held

# --- entry gate (last-20-trades tape) -----------------------------------
TAPE_LEN = 20
MIN_AGE_SLOTS = 60
MIN_TAPE_TRADES = 12
MIN_BUYERS = 6
MIN_NET_INFLOW = int(0.8 * SOL)
MAX_TAPE_SPAN = 2_000
RISE_LOW = 0.12
RISE_HIGH = 0.40
NEAR_HIGH = 0.98               # price within 2% of the tape high
MAX_SELL_SHARE = 0.50
MAX_BUYER_SHARE = 0.50
MIN_REAL_RESERVE = 3 * SOL
MAX_REAL_RESERVE = 45 * SOL
COOLDOWN_SLOTS = 1_200

# --- sizing -------------------------------------------------------------
MAX_CONCURRENT = 4
TRANCHE = SOL // 10            # 0.10 SOL
PER_COIN_CAP = SOL // 5        # 0.20 SOL across both tranches
BUY_SLIPPAGE_BPS = 4_000
SELL_SLIPPAGE_BPS = 10_000
ADD_MIN_RATIO = 1.10           # net sell value vs cost before adding
ADD_MIN_NET = int(0.3 * SOL)

# --- exits (net sell value / cost) --------------------------------------
TAKE_PROFIT = 2.40
HARD_STOP = 0.80
TRAIL_ARM = 1.20
TRAIL_DROP = 0.85              # exit 15% under the peak ratio
DEAD_AFTER = 1_500
DEAD_RATIO = 0.97
MAX_HOLD = 2_000
CURVE_FEE = 0.0125             # protocol + creator fee estimate

# --- guardrail probe ------------------------------------------------------
PROBE_SIZE = int(0.015 * SOL)
PROBE_PACE_COINS = 26          # aim ahead of the 20-coin guardrail
PROBE_GAP_SLOTS = 2_400
ROUND_TRIP_MIN = SOL // 100    # 0.01 SOL


class Tape:
    """The last twenty trades of one coin, oldest first."""

    __slots__ = ("rows", "last_slot")

    def __init__(self):
        self.rows = deque(maxlen=TAPE_LEN)
        self.last_slot = -1

    def push(self, slot, is_buy, quote, user, price):
        self.rows.append((slot, is_buy, quote, user, price))
        self.last_slot = slot


class Desk:
    """All mutable strategy state, advanced one batch at a time."""

    def __init__(self):
        self.start_slot = None
        self.tapes = {}          # mint -> Tape
        self.meta = {}           # mint -> position bookkeeping dict
        self.entered = set()     # mints that already had their one entry
        self.cooldown_until = {}  # mint -> slot
        self.bought_big = set()  # filled buys of at least ROUND_TRIP_MIN
        self.round_tripped = set()
        self.last_probe_slot = None

    # -- bookkeeping from fills -------------------------------------------
    def note_fills(self, batch):
        for fill in batch["fills"]:
            mint = fill["mint"]
            if fill["status"] != "filled":
                # A refused buy never opened anything: forget the attempt
                # so the coin is not burned by a slippage rejection.  A
                # refused confirmation add instead rolls its tranche back
                # so a later batch may try again while flow persists.
                meta = self.meta.get(mint)
                if fill["side"] == "buy" and meta is not None and meta.get("add_pending"):
                    meta["add_pending"] = False
                    meta["tranches"] -= 1
                    meta["spent"] -= meta.pop("add_amount", 0)
                elif fill["side"] == "buy" and mint not in self.bought_big:
                    self.meta.pop(mint, None)
                    self.entered.discard(mint)
                continue
            if fill["side"] == "buy":
                meta = self.meta.get(mint)
                if meta is not None:
                    meta["add_pending"] = False
                    meta.pop("add_amount", None)
                if int(fill["quote_lamports"]) >= ROUND_TRIP_MIN:
                    self.bought_big.add(mint)
            elif mint in self.bought_big:
                self.round_tripped.add(mint)

    def note_events(self, batch):
        """Fold trade events into tapes; return mints touched, in order."""
        touched = []
        seen = set()
        for event in batch["events"]:
            if event["event"] != "TradeEvent":
                continue
            mint = event["mint"]
            tape = self.tapes.get(mint)
            if tape is None:
                tape = self.tapes[mint] = Tape()
            quote = int(event.get("quote_amount") or event["sol_amount"])
            v_quote = int(
                event.get("virtual_quote_reserves")
                or event["virtual_sol_reserves"]
            )
            v_token = int(event["virtual_token_reserves"])
            price = v_quote / v_token if v_token else 0.0
            tape.push(
                event["slot"], bool(event["is_buy"]), quote,
                event["user"], price,
            )
            if mint not in seen:
                seen.add(mint)
                touched.append(mint)
        return touched


DESK = Desk()


def tape_stats(tape):
    """Summarise a tape, or return None when it is too short to judge."""
    rows = list(tape.rows)
    if len(rows) < MIN_TAPE_TRADES:
        return None
    buy_total = 0
    sell_total = 0
    by_buyer = {}
    for _slot, is_buy, quote, user, _price in rows:
        if is_buy:
            buy_total += quote
            by_buyer[user] = by_buyer.get(user, 0) + quote
        else:
            sell_total += quote
    gross = buy_total + sell_total
    tail = rows[-3:]
    return {
        "span": rows[-1][0] - rows[0][0],
        "net": buy_total - sell_total,
        "buyers": len(by_buyer),
        "sell_share": sell_total / gross if gross else 1.0,
        "top_buyer_share": (
            max(by_buyer.values()) / buy_total if buy_total else 1.0
        ),
        "first_price": rows[0][4],
        "high_price": max(row[4] for row in rows),
        "tail_buys": sum(1 for row in tail if row[1]),
        "tail_net": sum(row[2] if row[1] else -row[2] for row in tail),
    }


def net_sell_value(curve, token_amount):
    """Estimated lamports from selling everything into the curve now.

    Constant-product against the virtual reserves, less the combined
    protocol/creator fee.  This is the number exits compare to cost,
    because the spot price of a thin curve flatters a full exit.
    """
    v_quote = curve.virtual_quote_reserves
    v_token = curve.virtual_token_reserves
    if not v_quote or not v_token or not token_amount:
        return 0.0
    gross = v_quote * token_amount / (v_token + token_amount)
    return gross * (1.0 - CURVE_FEE)


def quality(stats, rise):
    """Rank same-batch candidates; broad, calm flow beats a spike."""
    return (
        stats["net"] / SOL
        + 0.12 * stats["buyers"]
        + 1.6 * rise
        - 1.4 * stats["sell_share"]
        - 0.9 * stats["top_buyer_share"]
    )


def on_batch(state, batch):
    slot = batch["slot"]
    if DESK.start_slot is None:
        DESK.start_slot = slot
        DESK.last_probe_slot = slot
    elapsed = slot - DESK.start_slot

    DESK.note_fills(batch)
    touched = DESK.note_events(batch)

    caps = state.hello["caps"]
    order_cap = caps["max_orders_per_batch"]
    tx_fee = state.tx_fee_lamports()
    free_cash = state.free_cash_lamports()
    pending_mints = {p.order["mint"] for p in state.pending.values()}
    orders = []

    def room_for_order():
        return len(orders) < order_cap

    def send_buy(mint, amount):
        nonlocal free_cash
        if amount <= 0 or free_cash < amount + tx_fee or not room_for_order():
            return False
        orders.append({
            "side": "buy",
            "mint": mint,
            "quote_lamports": amount,
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        })
        free_cash -= amount + tx_fee
        pending_mints.add(mint)
        return True

    def send_sell(mint, token_amount):
        nonlocal free_cash
        if token_amount <= 0 or not room_for_order():
            return False
        orders.append({
            "side": "sell",
            "mint": mint,
            "token_amount": token_amount,
            "max_slippage_bps": SELL_SLIPPAGE_BPS,
        })
        free_cash -= tx_fee
        pending_mints.add(mint)
        return True

    # Positions that vanished since the last batch start their cooldown.
    for mint in list(DESK.meta):
        if mint not in state.positions and mint not in pending_mints:
            if mint in DESK.bought_big:
                DESK.cooldown_until[mint] = slot + COOLDOWN_SLOTS
            del DESK.meta[mint]

    # -- exits first: they free both cash and concurrency slots ---------
    for mint in sorted(state.positions):
        if mint in pending_mints:
            continue
        holding = state.positions[mint]
        curve = state.curves.get(mint)
        meta = DESK.meta.setdefault(mint, {
            "opened_slot": slot, "peak": 0.0, "tranches": 1,
            "spent": holding.cost_lamports, "probe": False,
        })
        if elapsed >= FLATTEN_AFTER or meta["probe"]:
            send_sell(mint, holding.token_amount)
            continue
        if curve is None or curve.complete or not holding.cost_lamports:
            continue
        ratio = net_sell_value(curve, holding.token_amount) / (
            holding.cost_lamports
        )
        meta["peak"] = max(meta["peak"], ratio)
        held_for = slot - meta["opened_slot"]
        should_exit = (
            ratio >= TAKE_PROFIT
            or ratio <= HARD_STOP
            or (meta["peak"] >= TRAIL_ARM and ratio <= TRAIL_DROP * meta["peak"])
            or (held_for >= DEAD_AFTER and ratio < DEAD_RATIO)
            or held_for >= MAX_HOLD
        )
        if should_exit:
            send_sell(mint, holding.token_amount)

    if elapsed >= NO_NEW_AFTER:
        return orders

    committed = state.committed_position_count() + sum(
        1 for order in orders if order["side"] == "buy"
    )

    # -- confirmation adds on positions already working ------------------
    for mint in sorted(state.positions):
        if mint in pending_mints or not room_for_order():
            continue
        meta = DESK.meta.get(mint)
        if meta is None or meta["probe"] or meta["tranches"] >= 2:
            continue
        holding = state.positions[mint]
        curve = state.curves.get(mint)
        tape = DESK.tapes.get(mint)
        if curve is None or curve.complete or tape is None:
            continue
        if not holding.cost_lamports:
            continue
        ratio = net_sell_value(curve, holding.token_amount) / (
            holding.cost_lamports
        )
        stats = tape_stats(tape)
        if ratio < ADD_MIN_RATIO or stats is None:
            continue
        if stats["net"] < ADD_MIN_NET or stats["sell_share"] > MAX_SELL_SHARE:
            continue
        amount = min(
            TRANCHE,
            state.max_buy_lamports(mint),
            PER_COIN_CAP - meta["spent"],
        )
        if amount >= ROUND_TRIP_MIN and send_buy(mint, amount):
            meta["tranches"] += 1
            meta["spent"] += amount
            meta["add_pending"] = True
            meta["add_amount"] = amount

    # -- fresh entries among coins that traded in this batch -------------
    candidates = []
    for mint in touched:
        if mint in DESK.entered or mint in state.positions:
            continue
        if mint in pending_mints or slot < DESK.cooldown_until.get(mint, 0):
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete or curve.created_slot is None:
            continue
        if slot - curve.created_slot < MIN_AGE_SLOTS:
            continue
        if not MIN_REAL_RESERVE <= curve.real_quote_reserves <= MAX_REAL_RESERVE:
            continue
        stats = tape_stats(DESK.tapes[mint])
        if stats is None or stats["span"] > MAX_TAPE_SPAN:
            continue
        if stats["buyers"] < MIN_BUYERS or stats["net"] < MIN_NET_INFLOW:
            continue
        if stats["sell_share"] > MAX_SELL_SHARE:
            continue
        if stats["top_buyer_share"] > MAX_BUYER_SHARE:
            continue
        if stats["tail_buys"] < 2 or stats["tail_net"] <= 0:
            continue
        if not curve.virtual_token_reserves or not stats["first_price"]:
            continue
        price = curve.virtual_quote_reserves / curve.virtual_token_reserves
        rise = price / stats["first_price"] - 1.0
        if not RISE_LOW <= rise <= RISE_HIGH:
            continue
        if price < NEAR_HIGH * stats["high_price"]:
            continue
        candidates.append((quality(stats, rise), mint))

    candidates.sort(key=lambda item: (-item[0], item[1]))
    for _score, mint in candidates:
        if committed >= MAX_CONCURRENT or not room_for_order():
            break
        amount = min(TRANCHE, state.max_buy_lamports(mint))
        if amount < ROUND_TRIP_MIN:
            continue
        if send_buy(mint, amount):
            committed += 1
            DESK.entered.add(mint)
            DESK.meta[mint] = {
                "opened_slot": slot, "peak": 0.0, "tranches": 1,
                "spent": amount, "probe": False,
            }

    # -- guardrail probe when round trips lag the pace --------------------
    pace_target = PROBE_PACE_COINS * elapsed / WINDOW_SLOTS
    probe_due = (
        len(DESK.round_tripped) < pace_target
        and slot - DESK.last_probe_slot >= PROBE_GAP_SLOTS
        and committed < MAX_CONCURRENT
        and room_for_order()
    )
    if probe_due:
        best = None
        for mint, tape in DESK.tapes.items():
            if mint in DESK.entered or mint in state.positions:
                continue
            if mint in pending_mints or mint in DESK.round_tripped:
                continue
            if slot < DESK.cooldown_until.get(mint, 0):
                continue
            if slot - tape.last_slot > 300:
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            if state.max_buy_lamports(mint) < PROBE_SIZE:
                continue
            stats = tape_stats(tape)
            if stats is None or stats["sell_share"] > MAX_SELL_SHARE:
                continue
            activity = (len(tape.rows), stats["net"], stats["buyers"])
            if best is None or activity > best[0] or (
                activity == best[0] and mint < best[1]
            ):
                best = (activity, mint)
        if best is not None and send_buy(best[1], PROBE_SIZE):
            DESK.last_probe_slot = slot
            DESK.entered.add(best[1])
            DESK.meta[best[1]] = {
                "opened_slot": slot, "peak": 0.0, "tranches": 1,
                "spent": PROBE_SIZE, "probe": True,
            }

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
