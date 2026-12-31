"""Manual USD payouts belong to a caller's opening, never to individual fills."""
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal as D

from ..events import ZERO
from .calls import leader_windows
from .history import during


def reward_report(book, net, alerts, source=None, coin=None, since=None, until=None):
    selected = [r for r in book.get("callRewards", ())
                if (not source or r["leader"] == source) and (not coin or r["coin"] == coin)
                and during(r["start"], since, until)]
    # A caller can reopen the same contract in the same millisecond, even on
    # the opposite side. A timestamp alone cannot resolve such a collision.
    openings = Counter()
    for leader in {r["leader"] for r in selected}:
        for (market, _), windows in leader_windows(book, leader).items():
            openings.update((leader, market, start) for start, _, _ in windows)

    rows = []
    for reward in sorted(selected, key=lambda r: r["start"], reverse=True):
        leader, market, start = reward["leader"], reward["coin"], reward["start"]
        count = openings[leader, market, start]
        if count != 1:
            when = datetime.fromtimestamp(start / 1000, timezone.utc).isoformat(timespec="milliseconds")
            reason = "нет подтверждённого входа" if not count else "несколько подходящих позиций"
            alerts.append(f"{leader} · {market} · {when} — награда не учтена, {reason}.")
            continue
        amounts = [D(x) for x in reward["amountsUsd"]]
        rows.append(dict(leader=leader, coin=market, start=start, amountsUsd=amounts,
                         totalUsd=sum(amounts, ZERO)))
    total = sum((row["totalUsd"] for row in rows), ZERO)
    return dict(rows=rows, totalUsd=total, netWithRewardsUsd=None if net is None else net + total)
