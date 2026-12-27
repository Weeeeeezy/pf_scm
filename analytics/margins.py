"""Exchange-reported whole-position margin and per-fill estimates are separate quantities."""
from bisect import bisect_left
from decimal import Decimal

from .events import ZERO, number

SNAPSHOT_WINDOW_MS = 5_000


def set_margin(fill, kind, value=None, snapshot=None):
    fill.update(marginKind=kind, marginAfter=value,
                marginTime=snapshot["time"] if snapshot else None,
                marginMark=snapshot["mark"] if snapshot else None,
                marginMode=snapshot["mode"] if snapshot else None)


def attach_margins(fills, samples):
    """Match by signed balance after a fill, up to but excluding the next fill.

    A batch of receipts in the same millisecond can explain only one final
    snapshot. Replaying a late receipt rebuilds the links from scratch.
    """
    times = [s["time"] for s in samples]
    for i, fill in enumerate(fills):
        after = fill["start"] + fill["qty"]
        if not after:
            set_margin(fill, "flat", ZERO)
            continue
        start = fill["time"]
        end = start + SNAPSHOT_WINDOW_MS + 1
        if i + 1 < len(fills):
            end = min(end, fills[i + 1]["time"])
        for j in range(bisect_left(times, start), bisect_left(times, end)):
            sample = samples[j]
            if number(sample["size"]) != after or sample["marginUsed"] is None:
                continue
            set_margin(fill, "actual", number(sample["marginUsed"]), sample)
            if sample["leverage"]:
                fill.update(leverage=sample["leverage"], leverageTime=sample["time"],
                            historicalEstimate=False, leverageFromAction=False)
            break
        else:
            if fill["leverage"]:
                set_margin(fill, "estimated", abs(after) * fill["price"] / fill["leverage"])
            else:
                set_margin(fill, "unknown")


def entry_margin(leg):
    """Only for source entry legs, after reversal splitting. Never sum cumulative snapshots."""
    if not Decimal(leg["start"]) and leg.get("marginKind") == "actual":
        return Decimal(leg["marginAfter"]), "actual"
    if leg["leverage"]:
        amount = abs(Decimal(leg["qty"])) * Decimal(leg["price"]) / leg["leverage"]
        return amount, "estimated"
    return None, "unknown"
