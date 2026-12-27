"""Prepare one consistent, ordered view of the raw exchange journal."""
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from itertools import groupby

from .. import events
from ..events import ZERO, number
from ..margins import SNAPSHOT_WINDOW_MS, attach_margins

AccountMarket = tuple[str, str]


@dataclass
class Journal:
    asof: int
    fills: dict[AccountMarket, list[dict]]
    payments: dict[AccountMarket, list[dict]]
    orders: list[dict]
    marks: dict[str, Decimal]
    gaps: set[AccountMarket]
    recheck: set[str]
    alerts: set[str]


def apply_leverage(fill, samples, changes=()):
    """Estimate unsampled history and allow a first entry to reveal new leverage."""
    fill.update(leverage=None, leverageTime=None, historicalEstimate=False, leverageFromAction=False)
    idx = bisect_right(samples, fill["time"], key=lambda item: item[0]) - 1
    latest = bisect_right(changes, fill["time"], key=lambda item: item[0]) - 1
    # A later change must never be treated as the setting for an earlier fill.
    if latest >= 0 and (idx < 0 or changes[latest][0] >= samples[idx][0]):
        stamp, factor = changes[latest]
        fill.update(leverage=factor, leverageTime=stamp, leverageFromAction=True)
        return
    if not samples:
        return
    if (fill["start"] == 0 and idx + 1 < len(samples)
            and samples[idx + 1][0] - fill["time"] <= SNAPSHOT_WINDOW_MS):
        idx += 1
    stamp, factor = samples[max(0, idx)]
    fill.update(leverage=factor, leverageTime=stamp, historicalEstimate=idx < 0)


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


def reconcile(journal, groups, excluded, gaps):
    """Only snapshot mismatches trigger a retry. Gaps in older receipts still affect PnL."""
    marks, recheck = {}, set()
    for name, data in journal.items():
        actual = {}
        for stamp, positions in data["states"].values():
            for coin, position in positions.items():
                if coin in excluded:
                    continue
                actual[coin] = number(position["size"])
                if coin not in marks or stamp > marks[coin][0]:
                    marks[coin] = (stamp, number(position["mark"]))
        markets = set(actual) | {coin for wallet, coin in groups if wallet == name}
        for coin in markets:
            expected = sum((f["qty"] for f in groups.get((name, coin), ())), ZERO)
            if actual.get(coin, ZERO) != expected:
                gaps.add((name, coin))
                recheck.add(name)
    return {coin: price for coin, (_, price) in marks.items()}, recheck


def prepare(journal) -> Journal:
    fills, payments = defaultdict(list), defaultdict(list)
    orders = []
    gaps, alerts, excluded = set(), set(), set()
    for name, data in journal.items():
        alerts.update(f"{name} · {message}" for message in data["alerts"])
        for row in data["fills"]:
            if not events.is_perp_fill(row):
                continue
            coin = row["coin"]
            if row["feeToken"] != "USDC":
                excluded.add(coin)
                continue
            fill = events.fill(name, row)
            apply_leverage(fill, data.get("leverage", {}).get(coin, []),
                           data.get("changes", {}).get(coin, []))
            fills[name, coin].append(fill)
        for row in data["funding"]:
            payment = events.funding(name, row)
            payments[name, payment["coin"]].append(payment)
        orders.extend(events.order_status(name, row) for row in data["orders"])

    # One incompatible fee token excludes the whole contract across all accounts.
    for coin in excluded:
        alerts.add(f"{coin}: другая валюта комиссии, исключён из отчёта USDC")
    groups = {k: list(sequence(v, gaps)) for k, v in fills.items() if k[1] not in excluded}
    for (name, coin), rows in groups.items():
        attach_margins(rows, journal[name].get("margins", {}).get(coin, []))
    marks, recheck = reconcile(journal, groups, excluded, gaps)
    for name, coin in gaps:
        alerts.add(f"{name} · {coin}: история не совпала с позицией, PnL неполный")
    return Journal(
        asof=min(d["through"] for d in journal.values()),
        fills=groups, payments={k: v for k, v in payments.items() if k[1] not in excluded},
        orders=orders, marks=marks, gaps=gaps, recheck=recheck, alerts=alerts,
    )
