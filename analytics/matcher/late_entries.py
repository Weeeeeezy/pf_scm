"""Pair a delayed opening only when two consecutive orders explain the entire market."""
from collections import Counter, defaultdict

from .allocation import allocate


def _opening(fills, counts):
    """One wallet and order, starting flat, with no reversal or reduction."""
    first = fills[0]
    return first["start"] == 0 and counts[first["wallet"], first["oid"]] == len(fills) and all(
        leg["wallet"] == first["wallet"] and leg["oid"] == first["oid"]
        and leg["qty"] * first["qty"] > 0 and "parent" not in leg
        for leg in fills)


def settle_late_entries(matcher, unassigned, reserved):
    """Each simultaneous batch must be exactly one opening order. Never pick a subset."""
    free = {b["uid"] for b in unassigned} - reserved
    if not free:
        return unassigned

    sources, hedges = defaultdict(list), defaultdict(list)
    counts = Counter()
    for leg, cycle in matcher.legs:
        sources[leg["time"]].append((leg, cycle))
        counts[leg["wallet"], leg["oid"]] += 1
    for receipt in matcher.hedge:
        hedges[receipt["time"]].append(receipt)
        counts[receipt["wallet"], receipt["oid"]] += 1

    active = set()
    candidate = None
    linked = set()
    for time in sorted(sources.keys() | hedges.keys()):
        rows, order = sources.get(time, ()), hedges.get(time, ())
        if (candidate and not rows and time - candidate[0][0]["time"] > matcher.window
                and _opening(order, counts) and all(b["uid"] in free for b in order)
                and sum(a["qty"] for a, _ in candidate) == -sum(b["qty"] for b in order)):
            for receipt in order:
                allocate(receipt, candidate, matcher.remaining, late=True)
                linked.add(receipt["uid"])

        # Any intervening trade invalidates the previous candidate. Track actual
        # wallet positions, since opposing open wallets can also have zero net size.
        candidate = None
        legs = [leg for leg, _ in rows]
        if (not active and not order and _opening(legs, counts)
                and all(a["uid"] not in matcher.disputed
                        and matcher.remaining[a["uid"]] == abs(a["qty"]) for a in legs)):
            candidate = rows
        for leg in [*legs, *order]:
            if leg["start"] + leg["qty"]:
                active.add(leg["wallet"])
            else:
                active.discard(leg["wallet"])
    return [b for b in unassigned if b["uid"] not in linked]
