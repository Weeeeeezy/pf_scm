"""Replay explicit transfers against unused source fills and one real hedge receipt."""
from collections import defaultdict

from ..events import ZERO
from .allocation import allocate


def _hedged_exit(exit_ids, cycle, remaining):
    """All parts of one closing order must release a previously covered hedge share."""
    if cycle["ambiguous"] or cycle["end"] is None:
        return False
    inventory = closed = ZERO
    oid = None
    for event in cycle["legs"] + cycle["offsets"]:
        if event["time"] > cycle["end"]:
            return False
        if event.get("wallet") != cycle["source"]:
            inventory += event["qty"]
        elif event["uid"] in exit_ids:
            if (event["time"] != cycle["end"] or event["start"] * event["qty"] >= 0
                    or (oid is not None and event["oid"] != oid)):
                return False
            oid = event["oid"]
            closed += event["qty"]
        elif remaining[event["uid"]] or oid is not None:
            return False
    # A matched fragment of the closing order cannot be reused as a manual transfer.
    return closed != ZERO and inventory == closed and all(
        leg["uid"] in exit_ids for leg in cycle["legs"]
        if leg["wallet"] == cycle["source"] and leg["oid"] == oid)


def _reentry(matcher, origin, cycle, entries, through, carried):
    """Carry the hedge to the next position, allowing a split opening across orders."""
    first = next((c for leg, c in matcher.legs
                  if leg["wallet"] == origin["source"] and leg["time"] > origin["end"]), None)
    if first is not cycle or any(x["time"] <= through for x in cycle["offsets"]):
        return False
    if cycle["ambiguous"] and not any(leg["time"] > through and leg["uid"] in matcher.disputed
                                      for leg in cycle["legs"]):
        return False
    # A later addition, close, or hedge must not invalidate an earlier correction.
    size = ZERO
    for leg in cycle["legs"]:
        if leg["time"] > through:
            continue
        if leg["wallet"] != cycle["source"] or leg["uid"] not in entries or leg["start"] != size:
            return False
        size += leg["qty"]
    return size == carried


def _plan(matcher, sources, receipt, pairs):
    """Stage both sides. One unused exit remainder must match the actual correction."""
    if not isinstance(pairs, (list, tuple)):
        return None
    available = {}
    transfers = []
    reentries = defaultdict(lambda: (set(), set()))
    exits = set()
    for pair in pairs:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            return None
        for uid in pair:
            if not isinstance(uid, str) or uid not in sources or uid in matcher.disputed:
                return None
            leg, cycle = sources[uid]
            if (cycle["coin"] != receipt["coin"] or leg["coin"] != receipt["coin"]
                    or leg["wallet"] != cycle["source"]
                    or leg["wallet"] == receipt["wallet"] or matcher.remaining[uid] != abs(leg["qty"])):
                return None
            available.setdefault(uid, abs(leg["qty"]))

        earlier, later = pair
        a, origin = sources[earlier]
        b, target = sources[later]
        if not (a["time"] < b["time"] <= receipt["time"]) or a["qty"] * b["qty"] >= 0:
            return None
        carry = a["wallet"] == b["wallet"]
        if carry:
            closing, opening = reentries[origin["id"]]
            closing.add(earlier)
            opening.add(later)
        elif (_hedged_exit({earlier}, origin, matcher.remaining)
              and _hedged_exit({later}, target, matcher.remaining)):
            exits.add(later)
        else:
            return None

        qty = min(available[earlier], available[later])
        if not qty:
            return None
        available[earlier] -= qty
        available[later] -= qty
        for leg, peer in ((a, b), (b, a)):
            transfers.append(dict(a=leg["uid"], counterLeg=peer["uid"], peer=peer["wallet"],
                                  qty=qty.copy_sign(-leg["qty"]), time=b["time"], price=b["price"],
                                  coin=b["coin"], manual=True, carry=carry))

    for closing, entries in reentries.values():
        origin = sources[next(iter(closing))][1]
        if not _hedged_exit(closing, origin, matcher.remaining):
            return None
        target = sources[next(iter(entries))][1]
        if any(sources[e][1] is not target or available[e] for e in entries):
            return None
        carried = -sum(sources[i][0]["qty"] for i in closing)
        # A smaller re-entry leaves the old cycle responsible for the correction.
        if len(reentries) == 1 and not exits:
            carried -= receipt["qty"]
            exits.update(closing)
        if not _reentry(matcher, origin, target, entries, receipt["time"], carried):
            return None

    residuals = [uid for uid, qty in available.items() if qty]
    if len(residuals) != 1 or residuals[0] not in exits:
        return None
    uid = residuals[0]
    leg, cycle = sources[uid]
    # This trade may increase the net Hyper position while closing one source's share.
    if available[uid].copy_sign(leg["qty"]) != -receipt["qty"]:
        return None
    return transfers, available, (leg, cycle)


def apply_reconciliations(matcher, unassigned, plans):
    """Apply each valid plan atomically in exchange order. Leave invalid receipts free."""
    free = {receipt["uid"] for receipt in unassigned}
    by_hedge = defaultdict(list)
    for plan in plans:
        if plan["hedge"] in free:
            by_hedge[plan["hedge"]].append(plan["offsets"])
    if not by_hedge:
        return unassigned
    hedges = {leg["uid"]: leg for leg in matcher.hedge if leg["uid"] in by_hedge}
    sources = {leg["uid"]: (leg, cycle) for leg, cycle in matcher.legs}
    cycles = {cycle["id"]: cycle for _, cycle in matcher.legs}
    for cycle in cycles.values():
        for match in cycle["matches"]:
            hedges.pop(match["b"], None)
    rest = []
    for receipt in unassigned:
        uid = receipt["uid"]
        if hedges.pop(uid, None) != receipt or len(by_hedge[uid]) != 1:
            rest.append(receipt)
            continue
        staged = _plan(matcher, sources, receipt, by_hedge[uid][0])
        if staged is None:
            rest.append(receipt)
            continue
        transfers, available, residual = staged
        allocate(receipt, [residual], available, late=True)
        residual[1]["matches"][-1].update(manual=True, reconciliation=True)
        matcher.remaining.update(available)
        for offset in transfers:
            owner = sources[offset["a"]][1]
            owner["offsets"].append(offset)
            owner.update(reconciled=True, estimated=True)
            if offset["carry"] and sources[offset["counterLeg"]][1] is residual[1]:
                # Context for the receiving position, never another leg or fee.
                owner["previousCorrection"] = {k: receipt[k] for k in ("time", "qty", "price")}
    return rest
