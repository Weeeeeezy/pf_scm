"""Attribute follower increases to a configured leader, independently of hedge matching."""
from bisect import bisect_right
from collections import defaultdict
from decimal import Decimal as D

from ..events import ZERO
from ..margins import entry_margin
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


def matched_entries(cycles, windows, excluded, source, coin, since, until):
    rows = []
    for cycle in cycles:
        name = cycle["source"]
        if (name in excluded or cycle.get("status") == "UNASSIGNED"
                or (source and source != name) or (coin and cycle["coin"] != coin)):
            continue
        for leg in cycle["legs"]:
            t = leg["time"]
            if leg["wallet"] != name or not during(t, since, until):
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
                       signal=signal, leaderStart=opened, leaderEnd=closed, addition=bool(start),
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


def call_report(book, source=None, coin=None, since=None, until=None):
    leader = book.get("callLeader")
    if not leader:
        return None
    # Match against the entire book before applying filters to follower execution times.
    windows = leader_windows(book, leader)
    excluded = book.get("callExcluded", [])
    rows = matched_entries(book["cycles"], windows, (leader, book["hedge"], *excluded),
                           source, coin, since, until)
    comparison = None
    observers = book.get("observerAddresses")
    if observers and not source:
        outside = matched_entries(book["observerCycles"], windows, (), None, coin, since, until)
        combined = rows + outside
        stale = book["observerStale"]
        comparison = dict(rows=outside, wallets=by_account(outside, observers), stale=stale,
                          accountCount=len({r["source"] for r in combined}), **totals(combined))
        if stale:
            comparison["margin"] = None
    return dict(leader=leader, excluded=excluded, rows=rows, wallets=by_account(rows),
                comparison=comparison, **totals(rows))
