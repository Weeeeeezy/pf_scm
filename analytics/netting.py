"""Reconcile signed position changes on a single contract, never between markets."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from decimal import Decimal, ROUND_DOWN
from itertools import combinations, groupby

ZERO = Decimal(0)
PRECISION = Decimal("1e-12")


def portions(amount, weights):
    """Keep the entire residual on the last share, including negative rebates."""
    total = sum(weights, ZERO)
    used = assigned = ZERO
    for weight in weights[:-1]:
        used += weight
        through = (amount * used / total).quantize(PRECISION, rounding=ROUND_DOWN)
        yield through - assigned
        assigned = through
    yield amount - assigned


def allocate(b, candidates, remaining, *, late=False):
    # Split across accounts by outstanding size. Within an account preserve
    # exchange order, in particular the close before the entry in a reversal.
    by_wallet = defaultdict(list)
    for a, cycle in candidates:
        by_wallet[cycle["id"] if late else a["wallet"]].append((a, cycle))
    weights = [sum(remaining[a["uid"]] for a, _ in rows) for rows in by_wallet.values()]
    owners = {}
    sizes = defaultdict(Decimal)
    links = []
    for rows, share in zip(by_wallet.values(), portions(abs(b["qty"]), weights)):
        for a, cycle in rows:
            if not share:
                break
            q = min(share, remaining[a["uid"]])
            if q:
                owners[cycle["id"]] = cycle
                sizes[cycle["id"]] += q
                links.append((a, cycle, q))
                remaining[a["uid"]] -= q
                share -= q
        assert not share
    assert sum(sizes.values()) == abs(b["qty"])
    for a, cycle, q in links:
        cycle["matches"].append(dict(a=a["uid"], b=b["uid"], qty=q, lag=b["time"] - a["time"],
                                     late=late))
        if late:
            cycle["estimated"] = True
    if len(owners) == 1:
        next(iter(owners.values()))["legs"].append(b)
        return
    amounts = list(sizes.values())
    parts = {k: list(portions(b[k], amounts)) for k in ("fee", "builder", "closed")}
    start = b["start"]
    for i, cycle in enumerate(owners.values()):
        qty = amounts[i].copy_sign(b["qty"])
        # The uid always identifies the original execution, including in SQLite.
        fragment = dict(b, qty=qty, start=start, shared=True, originalQty=b["qty"])
        fragment.update({key: values[i] for key, values in parts.items()})
        cycle["legs"].append(fragment)
        cycle["estimated"] = True
        start += qty


def offset_sources(legs, remaining, window, disputed):
    """Only unmatched, opposite changes on distinct wallets can offset.

    Two opposite transfers at the later source's actual execution price close
    the exposure in source-level attribution. Neither transfer is a trade.
    """
    times = [a["time"] for a, _ in legs]
    for i, (a, cycle) in enumerate(legs):
        if not remaining[a["uid"]] or a["uid"] in disputed:
            continue
        for j in range(bisect_left(times, a["time"] - window), i):
            other, peer = legs[j]
            if (other["wallet"] == a["wallet"] or other["qty"] * a["qty"] >= 0
                    or other["uid"] in disputed or not remaining[other["uid"]]):
                continue
            q = min(remaining[a["uid"]], remaining[other["uid"]])
            for leg, owner, opposite in ((a, cycle, other), (other, peer, a)):
                owner["offsets"].append(dict(a=leg["uid"], counterLeg=opposite["uid"],
                    peer=opposite["wallet"], qty=q.copy_sign(-leg["qty"]), time=a["time"],
                    price=a["price"], coin=a["coin"]))
                owner["estimated"] = True
                remaining[leg["uid"]] -= q
            if not remaining[a["uid"]]:
                break


def settle_batch(pending, remaining, window, disputed, *, prefix=False):
    """Commit a balanced group before it competes with the next adjustment.

    With no hedge receipt separating two groups, split a zero-sum prefix only
    on evidence of a source changing direction. An isolated round trip on the
    same wallet must never count as a mirror.
    """
    balance = ZERO
    signs = {}
    boundary = 0
    for i, (leg, _) in enumerate(pending):
        size = remaining[leg["uid"]]
        if not size:
            continue
        sign = leg["qty"] > 0
        if signs.setdefault(leg["wallet"], sign) != sign:
            if prefix and boundary:
                offset_sources(pending[:boundary], remaining, window, disputed)
                return True
            return False
        balance += size if sign else -size
        if not balance:
            boundary = i + 1
    if not prefix and not balance and boundary:
        offset_sources(pending, remaining, window, disputed)
    return False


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


def pair_coin(cycles, hedge, window):
    legs = sorted(((leg, c) for c in cycles for leg in c["legs"]), key=lambda p: p[0]["time"])
    times = [a["time"] for a, _ in legs]
    remaining = {a["uid"]: abs(a["qty"]) for a, _ in legs}
    disputed = set()
    unassigned = []
    for i, b in enumerate(hedge):
        t, size = b["time"], abs(b["qty"])
        pending = [(a, c) for a, c in legs[bisect_left(times, t-window):bisect_right(times, t)]
                   if remaining[a["uid"]] and a["uid"] not in disputed]
        while len(pending) > 2 and settle_batch(pending, remaining, window, disputed, prefix=True):
            pending = [(a, c) for a, c in pending if remaining[a["uid"]]]
        candidates = [(a, c) for a, c in pending if a["qty"] * b["qty"] < 0]
        if not candidates and b["start"] * b["qty"] < 0:
            # Legacy single-source protective exit. Never borrow a future entry.
            candidates = [(a, c) for a, c in legs[bisect_right(times, t):bisect_right(times, t+window)]
                          if c["start"] <= t and a["start"] * a["qty"] < 0 and a["qty"] * b["qty"] < 0
                          and remaining[a["uid"]] and a["uid"] not in disputed]
            if len({c["id"] for _, c in candidates}) != 1:
                candidates = []
        demand = sum((remaining[a["uid"]] for a, _ in candidates), ZERO)
        # Two distinct entries on one wallet can compete for the same fill.
        # The two pieces of one source reversal, however, have a known order.
        multiple = len({c["id"] for _, c in candidates}) > 1
        one_flip = multiple and len({a.get("parent", a["uid"]) for a, _ in candidates}) == 1
        ambiguous = size > demand
        if multiple and not one_flip and size < demand:
            # A common IOC can have several receipts, or a retry on another
            # order. Require a reconciling total before dividing a partial fill.
            owners = {a["wallet"] for a, _ in candidates}
            opposite = sum((remaining[a["uid"]] for a, _ in pending
                            if a["wallet"] not in owners and a["qty"] * b["qty"] > 0), ZERO)
            targets = (demand, demand - opposite)
            block = size
            deadline = min(a["time"] for a, _ in candidates) + window
            k = i + 1
            while block not in targets and block < demand and k < len(hedge):
                nxt = hedge[k]
                if (nxt["time"] > deadline or nxt["qty"] * b["qty"] <= 0 or
                        bisect_right(times, nxt["time"]) > bisect_right(times, t)):
                    break
                block += abs(nxt["qty"])
                k += 1
            ambiguous = block not in targets
            if ambiguous and not opposite:
                unique = exact_group(candidates, remaining, block)
                if unique:
                    candidates, ambiguous = unique, False
        if ambiguous:
            for a, c in candidates:
                c["ambiguous"] = True
                disputed.add(a["uid"])
            unassigned.append(b)
            continue
        allocate(b, candidates, remaining)
        if len(pending) > 1:
            settle_batch(pending, remaining, window, disputed)
    offset_sources(legs, remaining, window, disputed)
    unassigned = settle_late_closes(cycles, unassigned, remaining, window)
    for c in cycles:
        size = sum(abs(x["qty"]) for x in c["legs"] if x["wallet"] == c["source"])
        direct = sum((m["qty"] for m in c["matches"]), ZERO)
        c["lateQty"] = sum((m["qty"] for m in c["matches"] if m["late"]), ZERO)
        c["offsetQty"] = sum((abs(m["qty"]) for m in c["offsets"]), ZERO)
        matched = direct + c["offsetQty"]
        c["coverage"] = matched / size
        c["status"] = ("AMBIGUOUS" if c["ambiguous"] else "LATE" if matched == size and c["lateQty"]
                       else "MATCHED" if matched == size
                       else "PARTIAL" if matched else "UNHEDGED")
    return unassigned
