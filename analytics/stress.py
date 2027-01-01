"""Reprice fixed cross positions. Only marks change, with no fills, funding or transfers."""
from decimal import Decimal as D, InvalidOperation

from .events import ZERO, number

MOVES = (5, 10, 20, 30, 40, 50)


def _schedule(raw):
    try:
        tiers = [(number(bound), leverage) for bound, leverage in raw]
    except (TypeError, InvalidOperation) as exc:
        raise ValueError("Invalid margin tiers") from exc
    if not tiers or tiers[0][0] != ZERO:
        raise ValueError("Missing base margin tier")
    for i, (bound, leverage) in enumerate(tiers):
        if type(leverage) is not int or leverage <= 0:
            raise ValueError("Invalid maximum leverage")
        if i and (bound <= tiers[i - 1][0] or leverage > tiers[i - 1][1]):
            raise ValueError("Invalid margin tier order")
    return tiers


def _maintenance(value, tiers):
    # Each bracket charges its own maintenance rate only on its slice of notional.
    required = ZERO
    for lower, maximum in reversed(tiers):
        if value > lower:
            required += (value - lower) / (2 * maximum)
            value = lower
    return required


def _threshold(buffer, breaks, shock):
    if buffer <= 0:
        return ZERO
    # Equity minus maintenance is linear between consecutive tier crossings.
    start = ZERO
    for end in sorted(breaks):
        remaining = shock(end)["buffer"]
        if remaining <= 0:
            return 100 * (end * buffer - start * remaining) / (buffer - remaining)
        start, buffer = end, remaining
    return None


def _scenario(positions, equity, maintenance, baseline, direction):
    moves = []
    sensitivity = ZERO
    breaks = {D(1)}
    for value, side, tiers in positions:
        change = value * (direction if direction is not None else -side)
        sensitivity += side * change
        moves.append((value, change, tiers))
        for bound, _ in tiers:
            crossing = (bound - value) / change
            if 0 < crossing < 1:
                breaks.add(crossing)

    def shock(fraction):
        pnl = sensitivity * fraction
        modeled = sum((_maintenance(v + dv * fraction, t) for v, dv, t in moves), ZERO)
        required = maintenance + (modeled - baseline)
        return dict(pnl=pnl, maintenance=required, buffer=equity + pnl - required)

    return dict(thresholdPct=_threshold(equity - maintenance, breaks, shock),
                samples=[dict(movePct=pct, **shock(D(pct) / 100)) for pct in MOVES])


def scenarios(legs, equity, maintenance, tiers):
    """First breach in 0–100% and hypothetical samples, anchored to reported maintenance."""
    if not isinstance(tiers, dict):
        raise ValueError("Missing margin tiers")
    equity, maintenance = number(equity), number(maintenance)
    positions = []
    for leg in legs:
        value, size = number(leg["notional"]), number(leg["size"])
        if value <= 0 or not size:
            raise ValueError("Invalid cross position")
        positions.append((value, 1 if size > 0 else -1, _schedule(tiers.get(leg["coin"]))))
    baseline = sum((_maintenance(v, t) for v, _, t in positions), ZERO)
    if maintenance < 0 or abs(baseline - maintenance) > D("0.00001") * len(positions):
        raise ValueError("Margin tiers do not match reported maintenance")
    return {name: _scenario(positions, equity, maintenance, baseline, direction)
            for name, direction in (("adverse", None), ("up", 1), ("down", -1))}
