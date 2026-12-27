"""Build the dashboard from one book. Filters select whole positions by entry time."""
from collections import defaultdict
from decimal import Decimal as D

from ..events import ZERO
from .accounting import compare_closed, cycle_total, margin, portfolio, summary, total
from .calls import call_report
from .history import KINDS, during, ledger

__all__ = ["report", "ledger", "margin", "total"]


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
                          late=m["late"], manual=m.get("manual", False),
                          sourcePx=a["price"], hedgePx=b["price"], side="buy" if D(a["qty"]) > 0 else "sell"))
    return dict(**{k: c[k] for k in ("id", "source", "coin", "start", "end", "coverage", "status", "incomplete")},
                size=sum((abs(D(f["qty"])) for f in opening), ZERO),
                side="long" if opening and D(opening[0]["qty"]) > 0 else "short",
                lastIncrease=opening[-1]["uid"] if opening and c["status"] != "UNASSIGNED" else None,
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


def wallet_totals(book, cycles, source, missing):
    """Offsets transfer value between sources but never enter actual account balances."""
    fills, payments = defaultdict(list), defaultdict(list)
    for cycle in cycles:
        for leg in cycle["legs"]:
            fills[leg["wallet"]].append(leg)
        for payment in cycle["funding"]:
            payments[payment["wallet"]].append(payment)
    wallets = []
    for wallet in book["wallets"]:
        name = wallet["name"]
        if source and name != source and not wallet["hedge"]:
            continue
        sums = total(fills[name], payments[name], book["marks"], name in missing)
        wallets.append(dict(**wallet, **sums))
    return wallets


def report_alerts(book, details):
    alerts = list(book["alerts"])
    if any(c["status"] == "AMBIGUOUS" for c in details):
        alerts.append("Часть исполнений хеджа нельзя однозначно связать с позициями источников.")
    if any(c["net"] is None for c in details):
        alerts.append("Для части позиций нет полной истории или цены. Недоступные суммы отмечены прочерком.")
    return alerts


def report(book, source=None, coin=None, since=None, until=None):
    """Filter whole cycles by entry UTC. Never truncate the earlier leg of a close."""
    cycles = sorted((c for c in book["cycles"] if (not source or c["source"] == source)
                     and (not coin or c["coin"] == coin) and during(c["start"], since, until)),
                    key=lambda c: (c["start"], c["id"]))
    matched = [c for c in cycles if c["status"] == "MATCHED"]
    closed = [c for c in matched if c["end"] is not None]
    opened = [c for c in matched if c["end"] is None]
    other = [c for c in cycles if c["status"] != "MATCHED"]
    source_count = sum(c["status"] != "UNASSIGNED" for c in cycles)
    # A missing receipt may be the first event for a contract. Keep that
    # warning in the unfiltered total but don't invalidate unrelated filters.
    selected = {c["coin"] for c in cycles}
    narrowed = bool(source) or since is not None or until is not None
    missing = {name for name, market in book["gaps"]
               if (not coin or market == coin) and (not narrowed or market in selected)}
    details = [detail(c, book) for c in cycles]
    by_id = {c["id"]: c for c in details}
    calls = call_report(book, source, coin, since, until)
    call_positions = None
    if calls:
        called = {r["position"]: r["leader"] for r in calls["rows"]}
        for cycle in details:
            cycle["called"] = cycle["id"] in called
        # A position is counted once even across multiple additions or leader windows.
        positions = [c for c in book["cycles"] if c["id"] in called]
        call_positions = portfolio(positions, book, by_id)
        for group in calls["groups"]:
            selected = [c for c in positions if called[c["id"]] == group["leader"]]
            group["callPositions"] = portfolio(selected, book, by_id)
    ended = sorted((c for c in details if c["end"] is not None), key=lambda x: x["end"])
    return dict(
        asof=book["asof"], network=book["network"], window=book["window"],
        alerts=report_alerts(book, details), contracts=contracts(cycles, book),
        comparison=[] if narrowed else compare_closed(book, coin),
        addresses={w["name"]: w["address"] for w in book["wallets"]} | book.get("observerAddresses", {}),
        sources=[w["name"] for w in book["wallets"] if not w["hedge"]],
        coins=sorted({e["coin"] for kind in KINDS for e in book[kind]}),
        hedge=book["hedge"], marks=book["marks"], calls=calls, callPositions=call_positions,
        wallets=wallet_totals(book, cycles, source, missing), cycles=details[::-1],
        curve=pnl_curve(ended), mirrorCurve=pnl_curve(c for c in ended if c["status"] == "MATCHED"),
        all=portfolio(cycles, book, by_id, bool(missing)), mirrored=portfolio(matched, book, by_id),
        closed=summary(closed, book), opened=summary(opened, book), other=portfolio(other, book, by_id),
        coverage=100 * D(len(matched)) / source_count if source_count else None,
        latency=average_lag(matched),
    )
