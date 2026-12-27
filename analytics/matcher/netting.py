"""Match one contract at a time. Only allocation.py splits an exchange receipt."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from decimal import Decimal
from itertools import combinations, groupby

from ..events import ZERO
from .allocation import allocate


def exact_group(candidates, remaining, amount):
    """Several simultaneous exits may have just one exact subset by wallet."""
    sizes = defaultdict(Decimal)
    for a, _ in candidates:
        sizes[a["wallet"]] += remaining[a["uid"]]
    if len(sizes) > 9:
        return []  # Bound subset search to the number of sources supported by the bot.
    found = None
    for n in range(1, len(sizes)):
        for selected in combinations(sizes, n):
            if sum(sizes[w] for w in selected) == amount:
                if found is not None:
                    return []
                found = selected
    return [(a, c) for a, c in candidates if found and a["wallet"] in found]


def balanced_prefix(pending, remaining, *, before_reversal):
    """Allow an early split only when a source changes direction after a flat prefix."""
    balance = ZERO
    signs = {}
    boundary = 0
    for i, (leg, _) in enumerate(pending):
        size = remaining[leg["uid"]]
        if not size:
            continue
        sign = leg["qty"] > 0
        if signs.setdefault(leg["wallet"], sign) != sign:
            return boundary if before_reversal else 0
        balance += size if sign else -size
        if not balance:
            boundary = i + 1
    return boundary if not before_reversal and not balance else 0


class ContractMatcher:
    """Track only unallocated source size. The source timeline stays fixed as hedges are added."""

    def __init__(self, cycles, hedge, window):
        self.legs = sorted(((leg, c) for c in cycles for leg in c["legs"]), key=lambda p: p[0]["time"])
        self.times = [a["time"] for a, _ in self.legs]
        self.remaining = {a["uid"]: abs(a["qty"]) for a, _ in self.legs}
        self.disputed = set()
        self.hedge = hedge
        self.window = window

    def available(self, start, end):
        left = bisect_left(self.times, start)
        right = bisect_right(self.times, end)
        return [(a, c) for a, c in self.legs[left:right]
                if self.remaining[a["uid"]] and a["uid"] not in self.disputed]

    def offset_sources(self, legs):
        """Offset distinct wallets at the later fill's price. Neither transfer is a trade."""
        times = [a["time"] for a, _ in legs]
        for i, (a, cycle) in enumerate(legs):
            if not self.remaining[a["uid"]] or a["uid"] in self.disputed:
                continue
            for j in range(bisect_left(times, a["time"] - self.window), i):
                other, peer = legs[j]
                if (other["wallet"] == a["wallet"] or other["qty"] * a["qty"] >= 0
                        or other["uid"] in self.disputed or not self.remaining[other["uid"]]):
                    continue
                q = min(self.remaining[a["uid"]], self.remaining[other["uid"]])
                for leg, owner, opposite in ((a, cycle, other), (other, peer, a)):
                    owner["offsets"].append(dict(
                        a=leg["uid"], counterLeg=opposite["uid"], peer=opposite["wallet"],
                        qty=q.copy_sign(-leg["qty"]), time=a["time"], price=a["price"], coin=a["coin"],
                    ))
                    owner["estimated"] = True
                    self.remaining[leg["uid"]] -= q
                if not self.remaining[a["uid"]]:
                    break

    def pending(self, time):
        rows = self.available(time - self.window, time)
        while len(rows) > 2:
            boundary = balanced_prefix(rows, self.remaining, before_reversal=True)
            if not boundary:
                break
            self.offset_sources(rows[:boundary])
            rows = [(a, c) for a, c in rows if self.remaining[a["uid"]]]
        return rows

    def protective_exit(self, receipt):
        """An early protective close can only belong to one already open cycle."""
        t = receipt["time"]
        exits = [(a, c) for a, c in self.available(t + 1, t + self.window)
                 if c["start"] <= t and a["start"] * a["qty"] < 0 and a["qty"] * receipt["qty"] < 0]
        return exits if len({c["id"] for _, c in exits}) == 1 else []

    def receipt_block(self, index, deadline, demand, net):
        """Include split fills and retries until the next source change or direction change."""
        first = self.hedge[index]
        total = abs(first["qty"])
        cursor = bisect_right(self.times, first["time"])
        for i in range(index + 1, len(self.hedge)):
            if total == net or total >= demand:
                break
            following = self.hedge[i]
            if (following["time"] > deadline or following["qty"] * first["qty"] <= 0
                    or bisect_right(self.times, following["time"]) > cursor):
                break
            total += abs(following["qty"])
        return total

    def resolve(self, index, pending, candidates):
        """Return the uniquely supported group or none. Never guess between overlapping entries."""
        size = abs(self.hedge[index]["qty"])
        demand = sum((self.remaining[a["uid"]] for a, _ in candidates), ZERO)
        if size > demand:
            return []
        # The close and new entry of the same reversal have a known order.
        if (size == demand or len({c["id"] for _, c in candidates}) == 1
                or len({a.get("parent", a["uid"]) for a, _ in candidates}) == 1):
            return candidates
        owners = {a["wallet"] for a, _ in candidates}
        opposite = sum((self.remaining[a["uid"]] for a, _ in pending
                        if a["wallet"] not in owners and a["qty"] * self.hedge[index]["qty"] > 0), ZERO)
        deadline = min(a["time"] for a, _ in candidates) + self.window
        block = self.receipt_block(index, deadline, demand, demand - opposite)
        if block in (demand, demand - opposite):
            return candidates
        return [] if opposite else exact_group(candidates, self.remaining, block)

    def match(self, index):
        receipt = self.hedge[index]
        pending = self.pending(receipt["time"])
        candidates = [(a, c) for a, c in pending if a["qty"] * receipt["qty"] < 0]
        if not candidates and receipt["start"] * receipt["qty"] < 0:
            candidates = self.protective_exit(receipt)
        selected = self.resolve(index, pending, candidates)
        if not selected:
            for leg, cycle in candidates:
                cycle["ambiguous"] = True
                self.disputed.add(leg["uid"])
            return False
        allocate(receipt, selected, self.remaining)
        if len(pending) > 1 and balanced_prefix(pending, self.remaining, before_reversal=False):
            self.offset_sources(pending)
        return True


def closing_lots(cycles, order, remaining, window):
    """Find a fully explained, delayed flattening of the dedicated B account.

    Only reduce already assigned hedge lots. A new, unhedged addition on A
    cannot claim a share of the old hedge. Never turn this into a timely match.
    """
    first, last = order[0], order[-1]
    baseline = first["start"]
    if (not baseline or last["start"] + last["qty"] != 0
            or any(baseline * b["qty"] >= 0 for b in order)
            or sum(b["qty"] for b in order) != -baseline):
        return [], {}
    candidates, limits = [], {}
    for c in cycles:
        if c["start"] > first["time"]:
            continue
        inventory = sum((x["qty"] for x in c["legs"] + c["offsets"]
                         if x.get("wallet") != c["source"] and x["time"] <= first["time"]), ZERO)
        if not inventory:
            continue
        if (inventory * baseline < 0 or c["ambiguous"] or c["end"] is None
                or c["end"] > first["time"]):
            return [], {}
        needed = abs(inventory)
        for a in reversed(c["legs"]):
            if (a["wallet"] != c["source"] or a["qty"] * inventory <= 0
                    or a["start"] * a["qty"] >= 0 or not remaining[a["uid"]]):
                continue
            if first["time"] - a["time"] <= window:
                return [], {}
            share = min(needed, remaining[a["uid"]])
            limits[a["uid"]] = share
            candidates.append((a, c))
            needed -= share
            if not needed:
                break
        if needed:
            return [], {}
    if sum(limits.values()) != abs(baseline):
        return [], {}
    return candidates, limits


def settle_late_closes(cycles, unassigned, remaining, window):
    rest = []
    for _, receipts in groupby(unassigned, key=lambda b: b["oid"]):
        order = list(receipts)
        candidates, limits = closing_lots(cycles, order, remaining, window)
        if not candidates:
            rest.extend(order)
            continue
        for uid, q in limits.items():
            remaining[uid] -= q
        for b in order:
            allocate(b, candidates, limits, late=True)
    return rest


def update_coverage(cycle):
    size = sum(abs(x["qty"]) for x in cycle["legs"] if x["wallet"] == cycle["source"])
    direct = sum((m["qty"] for m in cycle["matches"]), ZERO)
    cycle["lateQty"] = sum((m["qty"] for m in cycle["matches"] if m["late"]), ZERO)
    cycle["offsetQty"] = sum((abs(m["qty"]) for m in cycle["offsets"]), ZERO)
    matched = direct + cycle["offsetQty"]
    cycle["coverage"] = matched / size
    if cycle["ambiguous"]:
        cycle["status"] = "AMBIGUOUS"
    elif matched == size:
        cycle["status"] = "LATE" if cycle["lateQty"] else "MATCHED"
    else:
        cycle["status"] = "PARTIAL" if matched else "UNHEDGED"


def manual_exit(matcher, source_uid, receipt):
    """Use a confirmed late reduction only for a completely free, fully hedged source exit."""
    for leg, cycle in matcher.legs:
        if leg["uid"] != source_uid:
            continue
        qty = receipt["qty"]
        if (cycle["ambiguous"] or cycle["end"] != leg["time"]
                or leg["start"] + leg["qty"] != 0 or leg["qty"] != -qty
                or matcher.remaining[source_uid] != abs(qty)
                or receipt["time"] - leg["time"] <= matcher.window
                or receipt["start"] * qty >= 0 or abs(receipt["start"]) < abs(qty)):
            return False
        # The source is flat. Its outstanding hedge must be exactly this receipt.
        changes = cycle["legs"] + cycle["offsets"]
        if any(f["time"] > receipt["time"] for f in changes) or sum(f["qty"] for f in changes) != -qty:
            return False
        allocate(receipt, [(leg, cycle)], matcher.remaining, late=True)
        cycle["matches"][-1]["manual"] = True
        return True
    return False


def pair_coin(cycles, hedge, window, manual=None):
    """Match timely fills, offset remaining sources, then check for late hedge closures."""
    matcher = ContractMatcher(cycles, hedge, window)
    unassigned = []
    for index, receipt in enumerate(hedge):
        if not matcher.match(index):
            unassigned.append(receipt)
    matcher.offset_sources(matcher.legs)
    rest = settle_late_closes(cycles, unassigned, matcher.remaining, window)
    if manual:
        rest = [b for b in rest if b["uid"] not in manual or not manual_exit(matcher, manual[b["uid"]], b)]
    for cycle in cycles:
        update_coverage(cycle)
    return rest
