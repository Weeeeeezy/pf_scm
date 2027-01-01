"""Compare current signed positions per contract without using the trade journal."""
from collections import defaultdict

from .events import ZERO, number

MAX_SKEW_MS = 5000


def _sum_margins(values):
    total = ZERO
    for value in values:
        if value is None:
            return None
        total += number(value)
    return total


def position_margin(positions):
    """Only collateral for open positions, excluding holds for pending orders."""
    return _sum_margins(p.get("marginUsed") for p in positions.values())


def _hedge_liquidation(hedge):
    # Both prices must be from the same Hyper snapshot, even if a source tick is newer.
    mark = number(hedge["mark"])
    price = hedge.get("liquidationPx")
    distance = None
    if price is not None:
        gap = mark - number(price) if number(hedge["size"]) > 0 else number(price) - mark
        distance = max(ZERO, gap) * 100 / mark
    return dict(mark=mark, price=price, distancePct=distance, time=hedge["time"])


def _status(source, hedge, offset):
    if source + hedge == 0:
        return "OFFSET" if offset else "BALANCED"
    if not source:
        return "EXTRA"
    if not hedge:
        return "MISSING"
    if source * hedge > 0:
        return "SAME_SIDE"
    return "SHORTFALL" if abs(source) > abs(hedge) else "EXCESS"


def _contract(coin, legs, valid, hedge_fresh):
    lots = [number(p["size"]) for p in legs if not p["hedge"]]
    hedge = next((p for p in legs if p["hedge"]), None)
    source_size = sum(lots, ZERO)
    hedge_size = number(hedge["size"]) if hedge else ZERO
    delta = source_size + hedge_size
    offset = sum(map(abs, lots), ZERO) > abs(source_size)
    # Exposure uses the newest mark across accounts. Liquidation uses Hyper alone.
    mark = number(max(legs, key=lambda p: p["time"])["mark"])
    return dict(coin=coin, sourceSize=source_size, hedgeSize=hedge_size, target=-source_size,
                status=_status(source_size, hedge_size, offset) if valid else "STALE",
                delta=delta if valid else None, exposure=abs(delta)*mark if valid else None,
                hedgeLiquidation=_hedge_liquidation(hedge) if hedge and hedge_fresh else None,
                mark=mark, offset=offset, legs=legs)


def compare(cfg, snapshots, fresh, *, hedge_fresh=False):
    """Report partial snapshots but never confirm a balance with missing or stale data."""
    stamps = []
    contracts = defaultdict(list)
    margins = {False: ZERO, True: ZERO}
    for wallet in cfg.wallets:
        if wallet.name not in snapshots:
            continue
        stamp, positions = snapshots[wallet.name]
        stamps.append(stamp)
        used = position_margin(positions)
        if used is None:
            margins[wallet.hedge] = None
        elif margins[wallet.hedge] is not None:
            margins[wallet.hedge] += used
        for coin, position in positions.items():
            notional = abs(number(position["size"])) * number(position["mark"])
            contracts[coin].append(dict(wallet=wallet.name, hedge=wallet.hedge, time=stamp,
                                        notionalUsd=notional, **position))

    complete = len(stamps) == len(cfg.wallets)
    valid = bool(fresh and complete and max(stamps) - min(stamps) <= MAX_SKEW_MS)
    rows = [_contract(coin, legs, valid, valid or hedge_fresh) for coin, legs in sorted(contracts.items())]
    return dict(asof=min(stamps, default=None), fresh=valid, complete=complete, rows=rows,
                totalMargin=_sum_margins(margins.values()) if valid else None,
                pumpMargin=margins[False] if complete else None,
                hedgeMargin=margins[True] if complete else None)
