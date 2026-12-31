"""Rebuild source positions, match hedges per contract and verify the resulting book."""
from collections import defaultdict

from ..events import ZERO
from ..margins import set_margin
from .allocation import check_allocations, distribute_funding, portions
from .journal import Journal, prepare
from .netting import pair_coin

# Bump only when a cached book could yield a different result after replay.
REPORT_VERSION = 12


def split_flip(f):
    pos, qty = f["start"], f["qty"]
    if pos * (pos + qty) >= 0:
        yield f
        return
    # Allocate fees proportionally; keep the exact residual on the new side.
    close = dict(f, qty=-pos, parent=f["uid"], uid=f["uid"] + "/close")
    set_margin(close, "flat", ZERO)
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


def match_cycles(cfg, journal: Journal, manual, reconciliations):
    sources = defaultdict(list)
    for (name, coin), rows in journal.fills.items():
        if name != cfg.hedge:
            sources[coin].extend(source_cycles(rows))
    cycles, extras = [], {}

    def unallocated(event):
        key = event["wallet"], event["coin"]
        if key not in extras:
            extra = cycle(key[0], dict(event, uid="extra/" + "/".join(key)))
            extra.update(status="UNASSIGNED", coverage=ZERO)
            extras[key] = extra
        return extras[key]

    incomplete = {coin for _, coin in journal.gaps}
    for coin in sorted({coin for _, coin in journal.fills}):
        hedge = journal.fills.get((cfg.hedge, coin), [])
        plans = () if coin in incomplete else reconciliations
        rest = pair_coin(sources[coin], hedge, cfg.match_seconds * 1000, manual, plans,
                         complete=coin not in incomplete)
        cycles.extend(sources[coin])
        for receipt in rest:
            unallocated(receipt)["legs"].append(receipt)

    # Unmatched hedge receipts still participate in actual account funding.
    distribute_funding(cycles + list(extras.values()), journal.payments, unallocated,
                       journal.alerts, cfg.hedge)
    cycles.extend(extras.values())
    return cycles


def finalize(cycles, gaps, alerts):
    incomplete = {coin for _, coin in gaps}
    for c in cycles:
        c["legs"].sort(key=lambda f: f["time"])
        c["incomplete"] = c["coin"] in incomplete
        c["sourceEnd"] = c["end"]
        if c["status"] == "UNASSIGNED":
            alerts.add(f"{c['source']} · {c['coin']}: не все события удалось сопоставить")
        if c["sourceEnd"] is not None:
            # A flat source can leave its share of the hedge open.
            changes = c["legs"] + c["offsets"]
            balance = sum(x["qty"] for x in changes)
            c["end"] = None if balance else max(x["time"] for x in changes)


def observer_data(cfg, journal, asof):
    """External fills can contribute to the comparison only, never to the trading book."""
    cycles, stale = [], []
    for wallet in cfg.observers:
        name = wallet.name
        data = journal.get(name)
        if not data or data["through"] < asof or data["alerts"]:
            stale.append(name)
        if data:
            # Keep each observer independent of the leader, all prices and other observers.
            prepared = prepare({name: data})
            for rows in prepared.fills.values():
                for c in source_cycles(rows):
                    cycles.append(dict(id=c["id"], source=name, coin=c["coin"], legs=c["legs"]))
    return cycles, stale


def book_settings(cfg, manual, reconciliations):
    """These inputs must match before a stored report can be reused."""
    return dict(version=REPORT_VERSION, network=cfg.network, hedge=cfg.hedge, wallets=cfg.accounts,
                window=cfg.match_seconds, manualCloses=manual, reconciliations=reconciliations,
                callGroups=cfg.groups, callHistory=cfg.history, callRewards=cfg.rewards,
                callExcluded=cfg.call_excluded, observerAddresses=cfg.observer_addresses)


def build(cfg, journal):
    """No I/O. Both offline rebuilds and online sync use this exact pipeline."""
    data = prepare({w.name: journal[w.name] for w in cfg.wallets})
    observed, stale = observer_data(cfg, journal, data.asof)
    manual = journal[cfg.hedge].get("manualCloses", {})
    reconciliations = journal[cfg.hedge].get("reconciliations", [])
    cycles = match_cycles(cfg, data, manual, reconciliations)
    if manual or reconciliations:
        links = {m["b"]: m for c in cycles for m in c["matches"] if m.get("manual")}
        for uid, source in manual.items():
            match = links.get(uid, {})
            if match.get("a") != source or match.get("reconciliation"):
                data.alerts.add(f"Не удалось подтвердить ручную привязку закрытия {uid}")
        for plan in reconciliations:
            uid = plan["hedge"]
            if not links.get(uid, {}).get("reconciliation"):
                data.alerts.add(f"Не удалось подтвердить ручную сверку хеджа {uid}")
    finalize(cycles, data.gaps, data.alerts)
    fills = [f for group in data.fills.values() for f in group]
    funding = [p for group in data.payments.values() for p in group]
    check_allocations(fills, funding, cycles)
    return dict(
        **book_settings(cfg, manual, reconciliations), asof=data.asof, observerCycles=observed, observerStale=stale,
        gaps=sorted(data.gaps), recheck=sorted(data.recheck),
        cycles=cycles, alerts=sorted(data.alerts), marks=data.marks,
        fills=fills, orders=data.orders, funding=funding,
    )
