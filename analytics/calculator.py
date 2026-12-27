"""Cash-flow accounting, with one common price per contract for open lots."""
from collections import defaultdict
from decimal import Decimal as D

from .matcher import ZERO


def total(legs, funding, marks, incomplete=False, offsets=()):
    qty = defaultdict(D)
    flow = volume = fee = builder = ZERO
    for leg in legs:
        change = D(leg["qty"])
        amount = change * D(leg["price"])
        qty[leg["coin"]] += change
        flow -= amount
        volume += abs(amount)
        fee += D(leg["fee"])
        builder += D(leg["builder"])
    # A transfer only changes the attribution between two sources. Its other
    # side cancels exactly in the ticker total. No volume, fee or execution.
    for offset in offsets:
        qty[offset["coin"]] += D(offset["qty"])
        flow -= D(offset["qty"]) * D(offset["price"])
    count = len({leg.get("parent", leg["uid"]) for leg in legs})
    payments = sum((D(x["amount"]) for x in funding), ZERO)
    missing = any(q and coin not in marks for coin, q in qty.items())
    valuation = sum((q * D(marks.get(coin, 0)) for coin, q in qty.items()), ZERO)
    gross = None if incomplete or missing else flow + valuation
    return dict(count=count, volume=volume, gross=gross, fees=fee, builder=builder,
                funding=payments, net=None if gross is None else gross-fee+payments,
                positions={k: q for k, q in qty.items() if q})


def margin(legs):
    """Execution-price equivalent of initial margin, never a balance or realized PnL."""
    entries = turnover = ZERO
    proxy, missing = set(), set()
    for i, f in enumerate(legs):
        receipt = f.get("parent", f.get("uid", i))
        qty, start = D(f["qty"]), D(f["start"])
        if not f.get("leverage"):
            missing.add(receipt)
            continue
        if f.get("historicalEstimate"):
            proxy.add(receipt)
        opening = abs(qty) if qty * start >= 0 else max(ZERO, abs(qty) - abs(start))
        entries += opening * D(f["price"]) / f["leverage"]
        turnover += abs(qty) * D(f["price"]) / f["leverage"]
    return dict(entry=None if missing else entries, turnover=None if missing else turnover,
                missing=len(missing), historical=len(proxy))


def cycle_total(cycles, book, incomplete=False):
    """Use one attribution rule for ticker rows, summary cards and details."""
    legs = [f for c in cycles for f in c["legs"]]
    fund = [p for c in cycles for p in c["funding"]]
    offsets = [x for c in cycles for x in c["offsets"]]
    bad = incomplete or any(c["incomplete"] for c in cycles)
    return dict(**total(legs, fund, book["marks"], bad, offsets),
                cycles=len(cycles), offset=bool(offsets), estimated=any(c["estimated"] for c in cycles))


def summary(cycles, book, incomplete=False):
    result = cycle_total(cycles, book, incomplete)
    pump = [f for c in cycles for f in c["legs"] if f["wallet"] != book["hedge"]]
    pump_volume = sum((abs(D(f["qty"]) * D(f["price"])) for f in pump), ZERO)
    result["pumpVolume"] = pump_volume
    result["pumpMargin"] = margin(pump)
    result["pumpFees"] = sum((D(f["fee"]) for f in pump), ZERO)
    result["hedgeFees"] = result["fees"] - result["pumpFees"]
    result["costPer1000"] = (-result["net"] * 1000 / pump_volume
                             if pump_volume and result["net"] is not None else None)
    return result


def detail(c, book):
    legs = c["legs"]
    source = [x for x in legs if x["wallet"] == c["source"]]
    opening = [x for x in source if D(x["qty"])*D(x["start"]) >= 0]
    by_id = {x["uid"]: x for x in legs}
    pairs = []
    for m in c["matches"]:
        a, b = by_id[m["a"]], by_id[m["b"]]
        pairs.append(dict(time=a["time"], hedgeTime=b["time"], qty=m["qty"], lag=m["lag"],
                          shared=b.get("shared", False), originalQty=b.get("originalQty", b["qty"]),
                          late=m["late"],
                          sourcePx=a["price"], hedgePx=b["price"], side="buy" if D(a["qty"]) > 0 else "sell"))
    return dict(**{k: c[k] for k in ("id", "source", "coin", "start", "end", "coverage", "status", "incomplete")},
                size=sum((abs(D(f["qty"])) for f in opening), ZERO),
                side="long" if opening and D(opening[0]["qty"]) > 0 else "short",
                sourceEnd=c["sourceEnd"], pairs=pairs, legs=legs, offsets=c["offsets"],
                offsetQty=c["offsetQty"], lateQty=c["lateQty"], shared=any(p["shared"] for p in pairs),
                **summary([c], book))


def contracts(cycles, book):
    """Same scope as the position table. One row per contract across all sources."""
    grouped = defaultdict(list)
    for c in cycles:
        grouped[c["coin"]].append(c)
    result = []
    for coin, rows in sorted(grouped.items()):
        item = dict(coin=coin)
        for section in ("overview", "mirrors", "other"):
            selected = [c for c in rows if section == "overview"
                        or (c["status"] == "MATCHED") == (section == "mirrors")]
            item[section] = {}
            for mode in ("all", "open", "closed"):
                group = [c for c in selected if mode == "all" or
                         (c["status"] != "UNASSIGNED" and (c["end"] is None) == (mode == "open"))]
                if not group:
                    continue
                sources = {c["source"] for c in group if c["status"] != "UNASSIGNED"}
                item[section][mode] = dict(**cycle_total(group, book), sources=len(sources))
        result.append(item)
    return sorted(result, key=lambda x: -D(x["overview"]["all"]["volume"]))


def during(t, since, until):
    return (since is None or t >= since) and (until is None or t < until)


def compare_closed(book, contract):
    """Compare two valuation methods only for flat accounts and complete histories."""
    grouped = defaultdict(list)
    funding = defaultdict(D)
    for f in book["fills"]:
        if not contract or f["coin"] == contract:
            grouped[f["coin"]].append(f)
    for p in book["funding"]:
        funding[p["coin"]] += D(p["amount"])
    incomplete = {coin for _, coin in book["gaps"]}
    rows = []
    for coin, legs in sorted(grouped.items()):
        by_wallet = defaultdict(D)
        flow = closed = fees = ZERO
        for f in legs:
            by_wallet[f["wallet"]] += D(f["qty"])
            flow -= D(f["qty"]) * D(f["price"])
            fees += D(f["fee"])
            closed += D(f["closed"])
        if coin not in incomplete and not any(by_wallet.values()):
            rows.append(dict(coin=coin, count=len(legs), tradeNet=flow-fees+funding[coin],
                             closedNet=closed-fees+funding[coin], difference=flow-closed))
    return rows


def average_lag(matched):
    """One delay per completed hedge order, even when both sides split."""
    lags = {}
    for c in matched:
        orders = {f["uid"]: f["oid"] for f in c["legs"]}
        for m in c["matches"]:
            oid = orders[m["b"]]
            lags[oid] = max(m["lag"], lags.get(oid, m["lag"]))
    return sum(lags.values()) / len(lags) if lags else None


def pnl_curve(closed):
    running = ZERO
    points = []
    for c in closed:
        if c["net"] is None:
            return []
        running += c["net"]
        points.append([c["end"], running, c["source"], c["coin"], c["net"]])
    return points


def report(book, source=None, coin=None, since=None, until=None):
    """Filter whole cycles by entry UTC. Never truncate the earlier leg of a close."""
    cycles = sorted((c for c in book["cycles"] if (not source or c["source"] == source)
                     and (not coin or c["coin"] == coin) and during(c["start"], since, until)),
                    key=lambda c: (c["start"], c["id"]))
    matched = [c for c in cycles if c["status"] == "MATCHED"]
    closed = [c for c in matched if c["end"] is not None]
    opened = [c for c in matched if c["end"] is None]
    other = [c for c in cycles if c["status"] != "MATCHED"]
    a_count = sum(c["status"] != "UNASSIGNED" for c in cycles)
    # A missing receipt may be the first event for a contract. Keep that
    # warning in the unfiltered total but don't invalidate unrelated filters.
    selected = {c["coin"] for c in cycles}
    narrowed = bool(source) or since is not None or until is not None
    missing = {name for name, market in book["gaps"]
               if (not coin or market == coin) and (not narrowed or market in selected)}
    wallets = []
    for w in book["wallets"]:
        if source and w["name"] != source and not w["hedge"]:
            continue
        legs = [x for c in cycles for x in c["legs"] if x["wallet"] == w["name"]]
        payments = [x for c in cycles for x in c["funding"] if x["wallet"] == w["name"]]
        wallets.append(dict(**w, **total(legs, payments, book["marks"], w["name"] in missing)))
    details = [detail(c, book) for c in cycles]
    ended = sorted((c for c in details if c["end"] is not None), key=lambda x: x["end"])
    alerts = list(book["alerts"])
    if any(c["status"] == "AMBIGUOUS" for c in cycles):
        alerts.append("Часть исполнений хеджа нельзя однозначно связать с позициями источников.")
    if any(c["net"] is None for c in details):
        alerts.append("Для части позиций нет полной истории или цены. Недоступные суммы отмечены прочерком.")
    return dict(asof=book["asof"], network=book["network"], window=book["window"], alerts=alerts,
                contracts=contracts(cycles, book),
                comparison=compare_closed(book, coin) if not source and since is None and until is None else [],
                addresses={w["name"]: w["address"] for w in book["wallets"]},
                sources=[w["name"] for w in book["wallets"] if not w["hedge"]],
                coins=sorted({e["coin"] for kind in ("fills", "funding", "orders") for e in book[kind]}),
                hedge=book["hedge"],
                marks=book["marks"], wallets=wallets, cycles=details[::-1],
                curve=pnl_curve(ended), mirrorCurve=pnl_curve(c for c in ended if c["status"] == "MATCHED"),
                all=summary(cycles, book, bool(missing)), mirrored=summary(matched, book),
                closed=summary(closed, book), opened=summary(opened, book), other=summary(other, book),
                coverage=100*D(len(matched))/a_count if a_count else None,
                latency=average_lag(matched))


def ledger(book, kind="fills", wallet=None, coin=None, since=None, until=None):
    if kind not in ("fills", "funding", "orders"):
        raise ValueError("Неизвестный тип журнала")
    return sorted((r for r in book[kind] if (not wallet or r["wallet"] == wallet)
                   and (not coin or r["coin"] == coin) and during(r["time"], since, until)),
                  key=lambda r: r["time"], reverse=True)
