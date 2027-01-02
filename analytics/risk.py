"""USDC cross risk for the hedge only. No journal, order or PnL attribution data."""
from dataclasses import dataclass
from decimal import Decimal as D

from . import stress
from .balance import MAX_SKEW_MS, _hedge_liquidation
from .events import ZERO, account_snapshot, number, spot_usdc

STANDARD = {"default", "standard", "disabled", "dexAbstraction"}


@dataclass(frozen=True)
class Markets:
    dexes: frozenset
    usdc: frozenset
    tiers: dict


def markets(dexes, metas):
    """Resolve the collateral of every DEX by its exchange index, never by list order in WS."""
    names = [dex["name"] if dex else "" for dex in dexes]
    if not names or names[0] or len(names) != len(set(names)) or len(names) != len(metas):
        raise ValueError("Неполный список рынков")
    usdc, tiers = set(), {}
    for dex, meta in zip(names, metas):
        if type(meta["collateralToken"]) is not int:
            raise ValueError("Неизвестный залог")
        if meta["collateralToken"] != 0:
            continue
        usdc.add(dex)
        tables = dict(meta.get("marginTables", []))
        for asset in meta["universe"]:
            coin = asset["name"]
            if coin.rpartition(":")[0] != dex or coin in tiers:
                raise ValueError("Несовпадение рынков")
            index = asset.get("marginTableId")
            if index in tables:
                tiers[coin] = tuple((number(t["lowerBound"]), t["maxLeverage"])
                                    for t in tables[index]["marginTiers"])
            elif type(index) is int and 0 < index < 50:
                tiers[coin] = ((ZERO, index),)
    if "" not in usdc:
        raise ValueError("Нет основного рынка USDC")
    return Markets(frozenset(names), frozenset(usdc), tiers)


def _positions(states, selected):
    legs = []
    isolated = maintenance = ZERO
    for dex in sorted(selected):
        state = states[dex]
        required = number(state["crossMaintenanceMarginUsed"])
        if required < 0:
            raise ValueError("Отрицательная поддерживающая маржа")
        maintenance += required
        stamp, positions = account_snapshot(state)
        for raw in state["assetPositions"]:
            p = raw["position"]
            if not number(p["szi"]):
                continue
            coin = p["coin"]
            pos = positions[coin]
            if coin.rpartition(":")[0] != dex:
                raise ValueError("Контракт с другого рынка")
            if pos["mode"] == "isolated":
                isolated += number(pos["marginUsed"])
                continue
            if pos["mode"] != "cross":
                raise ValueError("Неизвестный режим маржи")
            liquidation = _hedge_liquidation(dict(pos, time=stamp))
            legs.append(dict(coin=coin, size=number(pos["size"]), mark=liquidation["mark"],
                             notional=number(p["positionValue"]), liquidationPx=liquidation["price"],
                             distancePct=liquidation["distancePct"], unrealizedPnl=number(p["unrealizedPnl"])))
    legs.sort(key=lambda leg: -leg["notional"])
    return legs, isolated, maintenance


def evaluate(mode, market, states, spot):
    """Unified collateral already includes cross uPnL. Subtract isolated holds exactly once."""
    if mode != "unifiedAccount" and mode not in STANDARD:
        return dict(status="unsupported", mode=mode)
    unified = mode == "unifiedAccount"
    selected = market.usdc if unified else {""}
    if not selected <= states.keys() or (unified and states.keys() - market.dexes):
        return dict(status="incomplete", mode=mode)
    stamps = [states[dex]["time"] for dex in selected]
    if max(stamps) - min(stamps) > MAX_SKEW_MS:
        return dict(status="mismatch", mode=mode)
    legs, isolated, maintenance = _positions(states, selected)
    if not legs:
        return dict(status="incomplete" if maintenance else "flat", mode=mode, time=min(stamps))
    if unified:
        equity = spot_usdc(spot) - isolated
        # Some feeds also expose the post-maintenance balance. An inconsistent pair
        # of spot/perp updates must not turn into a live account risk estimate.
        available = dict(spot.get("tokenToAvailableAfterMaintenance", [])).get(0)
        if available is not None and abs(number(available) - (equity - maintenance)) > D("0.00001"):
            return dict(status="mismatch", mode=mode)
    else:
        equity = number(states[""]["crossMarginSummary"]["accountValue"])
    if maintenance <= 0:
        return dict(status="incomplete", mode=mode)
    notional = sum((p["notional"] for p in legs), ZERO)
    try:
        scenarios = stress.scenarios(legs, equity, maintenance, market.tiers)
    except (ValueError, ArithmeticError, KeyError, TypeError):
        # Exchange totals remain useful if the tier table is missing or out of date.
        scenarios = None
    return dict(status="ok", mode=mode, time=min(stamps), dexCount=len(selected),
                equity=equity, maintenance=maintenance, buffer=equity - maintenance,
                ratioPct=maintenance * 100 / equity if equity > 0 else None,
                notional=notional, effectiveLeverage=notional / equity if equity > 0 else None,
                unrealizedPnl=sum((p["unrealizedPnl"] for p in legs), ZERO),
                isolatedMargin=isolated, positions=legs, scenarios=scenarios)
