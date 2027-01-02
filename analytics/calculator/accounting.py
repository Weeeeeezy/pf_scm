"""Cash-flow accounting, with one common price per contract for open lots."""
from collections import defaultdict
from decimal import Decimal as D

from ..events import ZERO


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
    net = None if gross is None else gross - fee + payments
    return dict(count=count, volume=volume, gross=gross, fees=fee, builder=builder,
                funding=payments, net=net, netLoss=None if net is None else max(ZERO, -net),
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


def portfolio(cycles, book, by_id, incomplete=False):
    """Split closed position results only after fees, funding and hedge allocation."""
    result = summary(cycles, book, incomplete)
    closed = []
    for c in cycles:
        if c["end"] is None or c["status"] == "UNASSIGNED":
            continue
        # A call can select an addition to a position opened before the date filter.
        item = by_id.get(c["id"])
        closed.append(item["net"] if item else cycle_total([c], book)["net"])
    complete = not incomplete and None not in closed
    losses = [-net for net in closed if net is not None and net < 0]
    gains = [net for net in closed if net is not None and net > 0]
    result["closedBreakdown"] = dict(
        count=len(closed), losses=sum(losses, ZERO) if complete else None,
        gains=sum(gains, ZERO) if complete else None,
        losingCount=len(losses) if complete else None, winningCount=len(gains) if complete else None,
    )
    return result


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
