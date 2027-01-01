"""Build the dashboard from one book. Filters select whole positions by entry time."""
from decimal import Decimal as D

from .accounting import compare_closed, margin, portfolio, summary, total, wallet_totals
from .calls import active_call_margins, call_portfolio, call_report
from .history import KINDS, during, ledger
from .positions import average_lag, contracts, detail, pnl_curve
from .rewards import reward_report

__all__ = ["report", "ledger", "margin", "total"]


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
    # The live panel always covers the full set of accounts and markets.
    active_margins = active_call_margins(call_report(book) if narrowed or coin else calls)
    call_positions = call_portfolio(book, calls, by_id)
    overall = portfolio(cycles, book, by_id, bool(missing))
    alerts = report_alerts(book, details)
    rewards = reward_report(book, overall["net"], alerts, source, coin, since, until)
    ended = sorted((c for c in details if c["end"] is not None), key=lambda x: x["end"])
    return dict(
        asof=book["asof"], network=book["network"], window=book["window"],
        alerts=alerts, rewards=rewards, contracts=contracts(cycles, book),
        comparison=[] if narrowed else compare_closed(book, coin),
        addresses={w["name"]: w["address"] for w in book["wallets"]} | book.get("observerAddresses", {}),
        sources=[w["name"] for w in book["wallets"] if not w["hedge"]],
        coins=sorted({e["coin"] for kind in KINDS for e in book[kind]}),
        hedge=book["hedge"], marks=book["marks"], calls=calls, callPositions=call_positions,
        activeCallMargins=active_margins,
        wallets=wallet_totals(book, cycles, source, missing), cycles=details[::-1],
        curve=pnl_curve(ended), mirrorCurve=pnl_curve(c for c in ended if c["status"] == "MATCHED"),
        all=overall, mirrored=portfolio(matched, book, by_id),
        closed=summary(closed, book), opened=summary(opened, book), other=portfolio(other, book, by_id),
        coverage=100 * D(len(matched)) / source_count if source_count else None,
        latency=average_lag(matched),
    )
