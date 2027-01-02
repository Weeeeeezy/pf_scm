"""Resolve only hedge receipts left over after timely matching and offsets."""
from itertools import groupby

from ..events import ZERO
from .allocation import allocate


def _flattens_hedge(order):
    """The entire order must reduce one position to zero without reversing."""
    start = order[0]["start"]
    last = order[-1]
    return (start != 0 and last["start"] + last["qty"] == 0
            and all(start * fill["qty"] < 0 for fill in order)
            and sum(fill["qty"] for fill in order) == -start)


def _exit_lots(cycle, inventory, remaining, cutoff):
    """Cover exactly the assigned hedge, starting with the most recent source exit."""
    needed = abs(inventory)
    lots = []
    for leg in reversed(cycle["legs"]):
        if leg["wallet"] != cycle["source"] or leg["start"] * leg["qty"] >= 0:
            continue
        available = remaining[leg["uid"]]
        if not available or leg["qty"] * inventory <= 0:
            continue
        if leg["time"] >= cutoff:
            return []  # Still inside the regular matching window.
        share = min(needed, available)
        lots.append((leg, share))
        needed -= share
        if not needed:
            return lots
    return []


def closing_lots(cycles, order, remaining, window):
    """Plan a complete automatic close without consuming any source quantities."""
    if not _flattens_hedge(order):
        return [], {}
    first = order[0]
    candidates, limits = [], {}
    for cycle in cycles:
        if cycle["start"] > first["time"]:
            continue
        # Include offsets in the hedge share, but never an unhedged source addition.
        inventory = sum((x["qty"] for x in cycle["legs"] + cycle["offsets"]
                         if x.get("wallet") != cycle["source"] and x["time"] <= first["time"]), ZERO)
        if not inventory:
            continue
        if cycle["ambiguous"] or cycle["end"] is None or cycle["end"] > first["time"]:
            return [], {}
        if inventory * first["start"] < 0:
            return [], {}
        lots = _exit_lots(cycle, inventory, remaining, first["time"] - window)
        if not lots:
            return [], {}
        for leg, share in lots:
            limits[leg["uid"]] = share
            candidates.append((leg, cycle))
    if sum(limits.values()) != abs(first["start"]):
        return [], {}
    return candidates, limits


def settle_late_closes(cycles, unassigned, remaining, window):
    """Automatically allocate a delayed order only when every lot is explained."""
    rest = []
    for _, receipts in groupby(unassigned, key=lambda b: b["oid"]):
        order = list(receipts)
        candidates, limits = closing_lots(cycles, order, remaining, window)
        if not candidates:
            rest.extend(order)
            continue
        # Reserve once. Each receipt then spends only the order's own budget.
        for uid, qty in limits.items():
            remaining[uid] -= qty
        for receipt in order:
            allocate(receipt, candidates, limits, late=True)
    return rest


def _can_link_exit(leg, cycle, receipt, available, window):
    """A manual pair can reduce the shared hedge, but must close this exact share."""
    if cycle["ambiguous"] or cycle["end"] != leg["time"] or leg["start"] + leg["qty"] != 0:
        return False
    if receipt["time"] - leg["time"] <= window:
        return False

    qty = receipt["qty"]
    if leg["qty"] != -qty or available != abs(qty):
        return False  # The source exit must still be entirely unallocated.
    if receipt["start"] * qty >= 0 or abs(receipt["start"]) < abs(qty):
        return False  # The hedge cannot grow or reverse.

    changes = cycle["legs"] + cycle["offsets"]
    if any(change["time"] > receipt["time"] for change in changes):
        return False
    return sum(change["qty"] for change in changes) == -qty


def settle_manual_closes(matcher, unassigned, links):
    """Revalidate saved pairs on every replay. Invalid links remain unassigned."""
    wanted = set(links.values())
    exits = {leg["uid"]: (leg, cycle) for leg, cycle in matcher.legs if leg["uid"] in wanted}
    rest = []
    for receipt in unassigned:
        uid = links.get(receipt["uid"])
        if uid not in exits:
            rest.append(receipt)
            continue
        leg, cycle = exits[uid]
        if not _can_link_exit(leg, cycle, receipt, matcher.remaining[uid], matcher.window):
            rest.append(receipt)
            continue
        allocate(receipt, [(leg, cycle)], matcher.remaining, late=True)
        cycle["matches"][-1]["manual"] = True
    return rest
