"""Position details, per-contract totals, mirror delays and closed PnL curves."""
from collections import defaultdict
from decimal import Decimal as D

from ..events import ZERO
from .accounting import cycle_total, summary


def _source_sizes(c, source, opening, gaps):
    """Return the remaining and cumulative entry quantities of this source cycle."""
    if not source or c["status"] == "UNASSIGNED":
        return None, None
    if any(name == c["source"] and coin == c["coin"] for name, coin in gaps):
        return (ZERO if c["sourceEnd"] is not None else None), None
    # Source fills are ordered and reversals already split. The hedge can still
    # be open after the source exits, or cover several sources in one trade.
    last = source[-1]
    return abs(D(last["start"]) + D(last["qty"])), sum((abs(D(f["qty"])) for f in opening), ZERO)


def _open_notional(size, mark):
    """Value the remaining source position at the report mark, before leverage."""
    if size == ZERO:
        return ZERO
    if size is None or mark is None:
        return None
    return size * D(mark)


def detail(c, book):
    legs = c["legs"]
    source = [x for x in legs if x["wallet"] == c["source"]]
    opening = [x for x in source if D(x["qty"])*D(x["start"]) >= 0]
    open_size, entry_size = _source_sizes(c, source, opening, book["gaps"])
    by_id = {x["uid"]: x for x in legs}
    pairs = []
    for m in c["matches"]:
        a, b = by_id[m["a"]], by_id[m["b"]]
        pairs.append(dict(time=a["time"], hedgeTime=b["time"], qty=m["qty"], lag=m["lag"],
                          shared=b.get("shared", False), originalQty=b.get("originalQty", b["qty"]),
                          late=m["late"], manual=m.get("manual", False),
                          lateEntry=m["late"] and D(a["start"]) * D(a["qty"]) >= 0,
                          reconciliation=m.get("reconciliation", False),
                          sourcePx=a["price"], hedgePx=b["price"], side="buy" if D(a["qty"]) > 0 else "sell"))
    pairs.sort(key=lambda pair: (pair["time"], pair["hedgeTime"]))
    return dict(**{k: c[k] for k in ("id", "source", "coin", "start", "end", "coverage", "status", "incomplete")},
                openSize=open_size, openNotionalUsd=_open_notional(open_size, book["marks"].get(c["coin"])),
                size=entry_size,
                side="long" if opening and D(opening[0]["qty"]) > 0 else "short",
                lastIncrease=opening[-1]["uid"] if opening and c["status"] != "UNASSIGNED" else None,
                sourceEnd=c["sourceEnd"], pairs=pairs, legs=legs, offsets=c["offsets"],
                reconciled=c.get("reconciled", False),
                previousCorrection=c.get("previousCorrection"),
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
            # The table follows the source. Its allocated hedge can outlive
            # the source position, in which case the pair's end is still null.
            for mode in ("all", "open", "closed"):
                group = [c for c in selected if mode == "all" or
                         (c["status"] != "UNASSIGNED" and (c["sourceEnd"] is None) == (mode == "open"))]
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
