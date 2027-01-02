"""Attribute each follower increase to its assigned leader, independently of hedge matching."""
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal as D
from operator import attrgetter

from ..events import ZERO
from ..margins import entry_margin
from .accounting import portfolio
from .history import during


@dataclass(frozen=True)
class Window:
    signal: str
    start: int
    end: int | None
    side: str


def leader_windows(book, leader, cutoff=None, coin=None, since=None, until=None):
    """One timeline per market. Direction classifies a fill only after the time match."""
    windows = defaultdict(list)
    for cycle in book["cycles"]:
        if cycle["source"] != leader or cycle["status"] == "UNASSIGNED":
            continue
        market, start, end = cycle["coin"], cycle["start"], cycle["sourceEnd"]
        if coin and market != coin:
            continue
        if cutoff is not None:
            if start >= cutoff:
                continue
            end = min(end, cutoff) if end is not None else cutoff
        # Select overlapping windows, keeping the real opening time for the label.
        if (until is not None and start >= until) or (since is not None and end is not None and end <= since):
            continue
        first = next(leg for leg in cycle["legs"] if leg["wallet"] == leader)
        if D(first["start"]) != 0:
            continue  # The journal began mid-position. Opening direction/time are unknown.
        side = "long" if D(first["qty"]) > 0 else "short"
        windows[market].append(Window(cycle["id"], start, end, side))
    for entries in windows.values():
        # At a same-millisecond reversal only the final position can remain active.
        entries.sort(key=lambda w: (w.start, w.end != w.start, w.signal))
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
            intervals = windows.get(leg["coin"], ())
            i = bisect_right(intervals, t, key=attrgetter("start")) - 1
            if i < 0:
                continue
            window = intervals[i]
            if window.end is not None and t >= window.end:
                continue
            amount, basis = entry_margin(leg)
            row = dict(id=leg["uid"], position=cycle["id"], source=name, coin=leg["coin"],
                       time=t, qty=qty, price=leg["price"], leverage=leg["leverage"],
                       leader=leader, signal=window.signal, leaderStart=window.start, leaderEnd=window.end,
                       leaderSide=window.side, opposite=(qty > 0) != (window.side == "long"), addition=bool(start),
                       margin=amount, basis=basis, marginTime=leg.get("marginTime"),
                       historicalEstimate=leg.get("historicalEstimate", False))
            rows.append(row)
    rows.sort(key=lambda r: (r["time"], r["id"]), reverse=True)
    return rows


def direction_totals(rows):
    return dict(**totals(rows), same=totals([r for r in rows if not r["opposite"]]),
                opposite=totals([r for r in rows if r["opposite"]]))


def by_account(rows, names=(), summarize=totals):
    grouped = {name: [] for name in names}
    for r in rows:
        grouped.setdefault(r["source"], []).append(r)
    return [dict(name=name, **summarize(items)) for name, items in sorted(grouped.items())]


def by_signal(leader, windows, rows, include_empty):
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["signal"]].append(row)
    for coin, intervals in windows.items():
        for w in intervals:
            entries = grouped[w.signal]
            if entries or include_empty:
                yield dict(signal=w.signal, leader=leader, coin=coin, side=w.side, start=w.start, end=w.end,
                           wallets=by_account(entries, summarize=direction_totals), **direction_totals(entries))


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
    groups, rows, signals = [], [], []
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
        windows = leader_windows(book, leader, cutoff, coin, since, end)
        followers = [name for name in group["followers"]
                     if cutoff is not None or end is None or joined.get(name, 0) < end]
        names = {name for name in followers if not source or name == source}
        entries = matched_entries(book["cycles"], leader, windows, names, coin, since, end,
                                  joined if cutoff is None else None)
        if cutoff is not None and not entries and (source or not windows):
            continue
        signals.extend(by_signal(leader, windows, entries, include_empty=not source))
        comparison = None
        if group["observers"] and not source:
            comparison = compare_tail(book, group, windows, entries, coin, since, until)
        groups.append(dict(group, followers=followers, wallets=by_account(entries, names),
                           comparison=comparison, **direction_totals(entries)))
        rows.extend(entries)
    rows.sort(key=lambda r: (r["time"], r["id"]), reverse=True)
    signals.sort(key=lambda r: (r["start"], r["signal"]), reverse=True)
    # Keep the original single-leader API without combining unrelated Tail Vol. comparisons.
    single = groups[0] if len(book["callGroups"]) == 1 else None
    return dict(leader=single["leader"] if single else None, excluded=book["callExcluded"],
                comparison=single["comparison"] if single else None, groups=groups,
                rows=rows, bySignal=signals, wallets=by_account(rows), **direction_totals(rows))


def active_call_margins(calls):
    """Keep the caller's full open window, even after a follower exits."""
    if not calls:
        return None
    leaders = defaultdict(dict)
    for signal in calls["bySignal"]:
        if signal["end"] is None:
            leaders[signal["coin"]][signal["leader"]] = signal["side"]
    if not leaders:
        return None
    entries = [row for row in calls["rows"] if row["leaderEnd"] is None]
    grouped = defaultdict(list)
    for row in entries:
        grouped[row["coin"]].append(row)
    by_coin = {coin: dict(leaders=sides, **totals(grouped[coin])) for coin, sides in leaders.items()}
    return dict(byCoin=by_coin, **totals(entries))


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
