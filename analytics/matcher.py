"""Reconstruct source positions and allocate each B fill at most once."""
from bisect import bisect_right
from collections import defaultdict
from decimal import Decimal
from itertools import groupby

from .netting import ZERO, pair_coin, portions

REPORT_VERSION = 5


def number(value):
    d = Decimal(str(value))
    if not d.is_finite():
        raise ValueError("Некорректное число")
    return d


def normalize(wallet, row):
    t, coin, side = row["time"], row["coin"], row["side"]
    qty, price = number(row["sz"]), number(row["px"])
    if side not in ("A", "B") or price <= 0 or qty <= 0:
        raise ValueError(f"{coin}: некорректное исполнение")
    return dict(wallet=wallet, time=t, coin=coin, qty=qty if side == "B" else -qty,
                price=price, start=number(row["startPosition"]), fee=number(row["fee"]),
                builder=number(row.get("builderFee", 0)), oid=str(row["oid"]), tid=str(row["tid"]),
                closed=number(row["closedPnl"]), token=row["feeToken"],
                uid=f"{wallet}/{coin}/{t}/{row['tid']}/{row['oid']}/{side}")


def sequence(rows, gaps):
    """The exchange may deliver partial fills of one order in any order."""
    pos = ZERO
    for _, batch in groupby(sorted(rows, key=lambda x: x["time"]), lambda x: x["time"]):
        rest = sorted(batch, key=lambda f: (int(f["oid"]), int(f["tid"])))
        while rest:
            i = next((i for i, f in enumerate(rest) if f["start"] == pos), None)
            if i is None:
                gaps.add((rest[0]["wallet"], rest[0]["coin"]))
                i = 0
            f = rest.pop(i)
            pos = f["start"] + f["qty"]
            yield f


def split_flip(f):
    pos, qty = f["start"], f["qty"]
    if pos * (pos + qty) >= 0:
        yield f
        return
    # Allocate fees proportionally; keep the exact residual on the new side.
    close = dict(f, qty=-pos, parent=f["uid"], uid=f["uid"] + "/close")
    entry = dict(f, start=ZERO, qty=qty + pos, parent=f["uid"], uid=f["uid"] + "/entry")
    for field in ("fee", "builder"):
        close[field], entry[field] = portions(f[field], [abs(pos), abs(qty + pos)])
    entry["closed"] = ZERO
    yield close
    yield entry


def cycle(source, event):
    return dict(id=event["uid"], source=source, coin=event["coin"], start=event["time"],
                end=None, legs=[], funding=[], matches=[], offsets=[], offsetQty=ZERO, lateQty=ZERO,
                estimated=False, ambiguous=False, incomplete=False)


def source_cycles(rows):
    current = None
    for fill in rows:
        for leg in split_flip(fill):
            if current is None:
                current = cycle(leg["wallet"], leg)
            current["legs"].append(leg)
            if leg["start"] + leg["qty"] == 0:
                current["end"] = leg["time"]
                yield current
                current = None
    if current:
        yield current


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


def build(cfg, journal):
    groups, payments = defaultdict(list), defaultdict(list)
    marks, orders, fills, funding = {}, [], [], []
    gaps, alerts, excluded = set(), set(), set()
    asof = min(d["through"] for d in journal.values())
    for name, data in journal.items():
        alerts.update(f"{name} · {s}" for s in data["alerts"])
        for row in data["fills"]:
            coin = row["coin"]
            if coin.startswith(("@", "#")) or "/" in coin or row.get("dir") in ("Buy", "Sell"):
                continue
            if row["feeToken"] != "USDC":
                excluded.add(coin)
                continue
            fill = dict(normalize(name, row), leverage=None, leverageTime=None, historicalEstimate=False)
            samples = data.get("leverage", {}).get(coin, [])
            if samples:
                # First snapshot after setup is a proxy for earlier history only.
                idx = bisect_right(samples, fill["time"], key=lambda item: item[0]) - 1
                # With no position before entry, a leverage change can first
                # become visible on the snapshot just after the new order.
                if (fill["start"] == 0 and idx + 1 < len(samples)
                        and samples[idx + 1][0] - fill["time"] <= 5000):
                    idx += 1
                stamp, factor = samples[max(0, idx)]
                fill.update(leverage=factor, leverageTime=stamp, historicalEstimate=idx < 0)
            groups[name, coin].append(fill)
        for row in data["funding"]:
            delta = row["delta"]
            if delta["type"] != "funding":
                raise ValueError("Неизвестный вид выплаты")
            payments[name, delta["coin"]].append(dict(wallet=name, coin=delta["coin"], time=row["time"],
                size=number(delta["szi"]), amount=number(delta["usdc"])))
        for row in data["orders"]:
            o = row["order"]
            orders.append(dict(wallet=name, coin=o["coin"], time=row["statusTimestamp"],
                oid=str(o["oid"]), status=row["status"], side=o["side"], size=o["origSz"],
                price=o["limitPx"], kind=o["orderType"]))
    for coin in excluded:
        alerts.add(f"{coin}: другая валюта комиссии, исключён из отчёта USDC")
    groups = {k: list(sequence(v, gaps)) for k, v in groups.items() if k[1] not in excluded}
    payments = {k: rows for k, rows in payments.items() if k[1] not in excluded}
    recheck = set()
    for name, data in journal.items():
        actual = {}
        for stamp, positions in data["states"].values():
            for coin, p in positions.items():
                if coin in excluded:
                    continue
                actual[coin] = number(p["size"])
                if coin not in marks or stamp > marks[coin][0]:
                    marks[coin] = (stamp, number(p["mark"]))
        for coin in set(actual) | {k[1] for k in groups if k[0] == name}:
            expected = sum((f["qty"] for f in groups.get((name, coin), [])), ZERO)
            if actual.get(coin, ZERO) != expected:
                gaps.add((name, coin))
                recheck.add(name)
    incomplete = {coin for _, coin in gaps}
    for name, coin in gaps:
        alerts.add(f"{name} · {coin}: история не совпала с позицией, PnL неполный")
    sources = defaultdict(list)
    for (name, coin), rows in groups.items():
        fills.extend(rows)
        if name != cfg.hedge:
            sources[coin].extend(source_cycles(rows))
    cycles, extras = [], {}

    def unallocated(event):
        key = event["wallet"], event["coin"]
        if key not in extras:
            c = cycle(key[0], dict(event, uid="extra/" + "/".join(key)))
            c.update(status="UNASSIGNED", coverage=ZERO)
            extras[key] = c
        return extras[key]

    for coin in sorted({k[1] for k in groups}):
        rest = pair_coin(sources[coin], groups.get((cfg.hedge, coin), []), cfg.match_seconds * 1000)
        cycles.extend(sources[coin])
        for b in rest:
            unallocated(b)["legs"].append(b)
    distribute_funding(cycles + list(extras.values()), payments, unallocated, alerts, cfg.hedge)
    cycles.extend(extras.values())
    for c in cycles:
        c["legs"].sort(key=lambda f: f["time"])
        # A missing receipt may have no leg in any cycle. All attributions for
        # its contract depend on the missing size, including a reported exit.
        c["incomplete"] = c["coin"] in incomplete
        c["sourceEnd"] = c["end"]
        if c["status"] == "UNASSIGNED":
            alerts.add(f"{c['source']} · {c['coin']}: не все события удалось сопоставить")
        if c["end"] is not None and sum(f["qty"] for f in c["legs"] + c["offsets"]) != ZERO:
            # A is flat but part of its hedge is still open.
            c["end"] = None
        elif c["end"] is not None:
            c["end"] = max(x["time"] for x in c["legs"] + c["offsets"])
    for rows in payments.values():
        funding.extend(rows)
    check_allocations(fills, funding, cycles)
    return dict(version=REPORT_VERSION, asof=asof, hedge=cfg.hedge, network=cfg.network, window=cfg.match_seconds,
                gaps=sorted(gaps), recheck=sorted(recheck),
                wallets=cfg.accounts,
                cycles=cycles, alerts=sorted(alerts), marks={k: x[1] for k, x in marks.items()},
                fills=fills, orders=orders, funding=funding)
