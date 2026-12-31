"""Attribute each follower increase to its assigned leader, independently of hedge matching."""
from bisect import bisect_right
from collections import defaultdict
from decimal import Decimal as D

from ..events import ZERO
from ..margins import entry_margin
from .accounting import portfolio
from .history import during


def leader_windows(book, leader):
    """Use sourceEnd, never a delayed or missing hedge close. All windows are [start, end)."""
    windows = defaultdict(list)
    for cycle in book["cycles"]:
        if cycle["source"] != leader or cycle["status"] == "UNASSIGNED":
            continue
        first = next(leg for leg in cycle["legs"] if leg["wallet"] == leader)
        if D(first["start"]) != 0:
            continue  # The journal began mid-position. Opening direction/time are unknown.
        key = (cycle["coin"], D(first["qty"]) > 0)
        windows[key].append((cycle["start"], cycle["sourceEnd"], cycle["id"]))
    for entries in windows.values():
        entries.sort(key=lambda x: (x[0], x[2]))
    return windows


def totals(rows):
    actual = [r for r in rows if r["basis"] == "actual"]
    estimates = [r for r in rows if r["basis"] == "estimated"]
    missing = len(rows) - len(actual) - len(estimates)
    observed = sum((r["margin"] for r in actual), ZERO)
    calculated = sum((r["margin"] for r in estimates), ZERO)
    return dict(positions=len({r["position"] for r in rows}), fills=len(rows),
                signals=len({r["signal"] for r in rows}),
                actual=observed, estimated=calculated, actualCount=len(actual),
                estimatedCount=len(estimates), missing=missing,
                margin=None if missing else observed + calculated)


def matched_entries(cycles, leader, windows, accounts, coin, since, until, joined=None):
    rows = []
    for cycle in cycles:
        name = cycle["source"]
        if (name not in accounts or cycle.get("status") == "UNASSIGNED"
                or (coin and cycle["coin"] != coin)):
            continue
        for leg in cycle["legs"]:
            t = leg["time"]
            if leg["wallet"] != name or not during(t, since, until):
                continue
            if joined and t < joined.get(name, 0):
                continue
            qty, start = D(leg["qty"]), D(leg["start"])
            if qty * start < 0:
                continue  # Reversals have already been split into an exit and a fresh entry.
            intervals = windows.get((leg["coin"], qty > 0), ())
            i = bisect_right(intervals, t, key=lambda x: x[0]) - 1
            if i < 0:
                continue
            opened, closed, signal = intervals[i]
            if closed is not None and t >= closed:
                continue
            amount, basis = entry_margin(leg)
            row = dict(id=leg["uid"], position=cycle["id"], source=name, coin=leg["coin"],
                       time=t, qty=qty, price=leg["price"], leverage=leg["leverage"],
                       leader=leader, signal=signal, leaderStart=opened, leaderEnd=closed, addition=bool(start),
                       margin=amount, basis=basis, marginTime=leg.get("marginTime"),
                       historicalEstimate=leg.get("historicalEstimate", False))
            rows.append(row)
    rows.sort(key=lambda r: (r["time"], r["id"]), reverse=True)
    return rows


def by_account(rows, names=()):
    grouped = {name: [] for name in names}
    for r in rows:
        grouped.setdefault(r["source"], []).append(r)
    return [dict(name=name, **totals(items)) for name, items in sorted(grouped.items())]


def compare_tail(book, group, windows, rows, coin, since, until):
    observers = group["observers"]
    outside = matched_entries(book["observerCycles"], group["leader"], windows, observers, coin, since, until)
    combined = rows + outside
    stale = [name for name in observers if name in book["observerStale"]]
    result = dict(rows=outside, wallets=by_account(outside, observers), stale=stale,
                  accountCount=len({r["source"] for r in combined}), **totals(combined))
    if stale:
        result["margin"] = None
    return result


def call_report(book, source=None, coin=None, since=None, until=None):
    if not book.get("callGroups"):
        return None
    groups, rows = [], []
    history = book.get("callHistory", [])
    joined = {name: g["until"] for g in history for name in (g["leader"], *g["followers"])}
    for group in book["callGroups"] + history:
        # Membership changes at the time of each fill, including additions.
        cutoff = group.get("until")
        end = until
        if cutoff is not None:
            if since is not None and since >= cutoff:
                continue
            end = cutoff if until is None else min(until, cutoff)
        leader = group["leader"]
        windows = leader_windows(book, leader)
        followers = [name for name in group["followers"]
                     if cutoff is not None or end is None or joined.get(name, 0) < end]
        names = {name for name in followers if not source or name == source}
        entries = matched_entries(book["cycles"], leader, windows, names, coin, since, end,
                                  joined if cutoff is None else None)
        if cutoff is not None and not entries:
            continue
        comparison = None
        if group["observers"] and not source:
            comparison = compare_tail(book, group, windows, entries, coin, since, until)
        groups.append(dict(group, followers=followers, wallets=by_account(entries, names),
                           comparison=comparison, **totals(entries)))
        rows.extend(entries)
    rows.sort(key=lambda r: (r["time"], r["id"]), reverse=True)
    # Keep the original single-leader API without combining unrelated Tail Vol. comparisons.
    single = groups[0] if len(book["callGroups"]) == 1 else None
    return dict(leader=single["leader"] if single else None, excluded=book["callExcluded"],
                comparison=single["comparison"] if single else None, groups=groups,
                rows=rows, wallets=by_account(rows), **totals(rows))


def call_portfolio(book, calls, by_id):
    """Count each position once even if multiple increases match different windows.

    by_id covers the visible position table. A matching increase may belong to a
    position opened before the date filter, so use the full book for its PnL.
    """
    if not calls:
        return None
    # Rows are newest first. The earliest qualifying fill in the selection owns
    # the whole position's fees and PnL, even if a later addition changed groups.
    leaders = {r["position"]: r["leader"] for r in calls["rows"]}
    for uid, detail in by_id.items():
        detail["called"] = uid in leaders
    positions = []
    grouped = defaultdict(list)
    for cycle in book["cycles"]:
        leader = leaders.get(cycle["id"])
        if leader is not None:
            positions.append(cycle)
            grouped[leader].append(cycle)
    for group in calls["groups"]:
        group["callPositions"] = portfolio(grouped[group["leader"]], book, by_id)
    return portfolio(positions, book, by_id)
