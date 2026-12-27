"""Divide real receipts and funding without changing journal totals."""
from collections import defaultdict
from decimal import Decimal, ROUND_DOWN

from ..events import ZERO
from ..margins import set_margin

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
        # The full account snapshot belongs to the original receipt in history.
        set_margin(fragment, "shared")
        fragment.update({key: values[i] for key, values in parts.items()})
        cycle["legs"].append(fragment)
        cycle["estimated"] = True
        start += qty


def distribute_funding(cycles, payments, unallocated, alerts, hedge):
    """Split an actual payment only if the lot sizes reconcile to the account."""
    changes = defaultdict(list)
    for c in cycles:
        for f in c["legs"]:
            changes[f["wallet"], f["coin"]].append((f["time"], c["id"], f["qty"]))
        for x in c["offsets"]:
            changes[hedge, x["coin"]].append((x["time"], c["id"], x["qty"]))
    by_id = {c["id"]: c for c in cycles}
    for key, items in payments.items():
        events = sorted(changes[key])
        live = defaultdict(Decimal)
        i = 0
        for p in sorted(items, key=lambda x: x["time"]):
            while i < len(events) and events[i][0] <= p["time"]:
                _, cid, change = events[i]
                live[cid] += change
                if not live[cid]:
                    del live[cid]
                i += 1
            base = p["size"]
            if not base or sum(live.values(), ZERO) != base:
                unallocated(p)["funding"].append(p)
                alerts.add(f"{key[0]} · {key[1]}: есть фандинг без однозначной позиции")
                continue
            # Only the net side bears the exchange payment. The other side
            # reduces the size charged, never creates a second funding receipt.
            active = sorted(cid for cid in live if live[cid] * base > 0)
            amounts = portions(p["amount"], [abs(live[cid]) for cid in active])
            for cid, part in zip(active, amounts):
                if len(live) > 1:
                    by_id[cid]["estimated"] = True
                by_id[cid]["funding"].append(dict(p, amount=part))


def check_allocations(fills, payments, cycles):
    """Abort publication if attribution would change the exchange journal."""
    outstanding = {f["uid"]: [f["qty"], f["fee"], f["builder"]] for f in fills}
    funding = defaultdict(Decimal)
    offsets = defaultdict(Decimal)
    for p in payments:
        funding[p["wallet"], p["coin"], p["time"]] += p["amount"]
    for c in cycles:
        for f in c["legs"]:
            rest = outstanding[f.get("parent", f["uid"])]
            rest[0] -= f["qty"]
            rest[1] -= f["fee"]
            rest[2] -= f["builder"]
        for p in c["funding"]:
            funding[p["wallet"], p["coin"], p["time"]] -= p["amount"]
        for x in c["offsets"]:
            offsets[x["coin"], x["time"], x["price"]] += x["qty"]
    if any(any(rest) for rest in outstanding.values()) or any(funding.values()) or any(offsets.values()):
        raise ValueError("Распределение объёмов, комиссий или фандинга не сошлось с журналом")
