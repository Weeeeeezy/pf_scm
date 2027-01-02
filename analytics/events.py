"""Hyperliquid wire format. Keep event identity identical across REST, WS and SQLite."""
from decimal import Decimal, InvalidOperation

ZERO = Decimal(0)


def number(value):
    d = Decimal(str(value))
    if not d.is_finite():
        raise ValueError("Некорректное число")
    return d


def event_id(kind, row):
    t = row["time"]
    if type(t) is not int or t <= 0:
        raise ValueError("Нет времени биржи")
    if kind == "userFunding":
        return t, row["delta"]["coin"], row["hash"]
    return t, row["coin"], str(row["tid"]), str(row["oid"]), row["side"]


def is_contract(coin):
    return not coin.startswith(("@", "#")) and "/" not in coin


def is_perp_fill(row):
    return is_contract(row["coin"]) and row.get("dir") not in ("Buy", "Sell")


def fill_uid(wallet, time, coin, tid, oid, side):
    return f"{wallet}/{coin}/{time}/{tid}/{oid}/{side}"


def fill(wallet, row):
    t, coin, side = row["time"], row["coin"], row["side"]
    qty, price = number(row["sz"]), number(row["px"])
    if side not in ("A", "B") or price <= 0 or qty <= 0:
        raise ValueError(f"{coin}: некорректное исполнение")
    return dict(wallet=wallet, time=t, coin=coin, qty=qty if side == "B" else -qty,
                price=price, start=number(row["startPosition"]), fee=number(row["fee"]),
                builder=number(row.get("builderFee", 0)), oid=str(row["oid"]), tid=str(row["tid"]),
                closed=number(row["closedPnl"]), token=row["feeToken"],
                uid=fill_uid(wallet, t, coin, row["tid"], row["oid"], side))


def funding(wallet, row):
    delta = row["delta"]
    if delta["type"] != "funding":
        raise ValueError("Неизвестный вид выплаты")
    return dict(wallet=wallet, coin=delta["coin"], time=row["time"],
                size=number(delta["szi"]), amount=number(delta["usdc"]))


def order_status(wallet, row):
    order = row["order"]
    return dict(wallet=wallet, coin=order["coin"], time=row["statusTimestamp"],
                oid=str(order["oid"]), status=row["status"], side=order["side"],
                size=order["origSz"], price=order["limitPx"], kind=order["orderType"])


def _liquidation_price(raw):
    # A missing estimate must not discard the position or imply a zero threshold.
    if raw is None:
        return None
    try:
        price = number(raw)
    except (InvalidOperation, ValueError):
        return None
    return str(price) if price > 0 else None


def spot_usdc(state):
    """Total includes held collateral. An empty spot wallet is a confirmed zero."""
    balances = state["balances"]
    if not isinstance(balances, list):
        raise ValueError("Нет списка балансов")
    usdc = [number(row["total"]) for row in balances if row["coin"] == "USDC"]
    if len(usdc) > 1:
        raise ValueError("Повторная строка USDC")
    return usdc[0] if usdc else ZERO


def account_snapshot(state):
    if type(state.get("time")) is not int or state["time"] <= 0 or not isinstance(state.get("assetPositions"), list):
        raise ValueError("Неполный снимок счёта")
    result = {}
    for entry in state["assetPositions"]:
        p = entry["position"]
        qty = number(p["szi"])
        if not qty:
            continue
        value = number(p["positionValue"])
        if value <= 0 or p["coin"] in result:
            raise ValueError("Некорректная позиция")
        lev = p.get("leverage") or {}
        factor = lev.get("value")
        margin = p.get("marginUsed")
        result[p["coin"]] = dict(size=str(qty), mark=str(value / abs(qty)),
            liquidationPx=_liquidation_price(p.get("liquidationPx")),
            leverage=factor if type(factor) is int and factor > 0 else None,
            mode=lev.get("type"), marginUsed=str(number(margin)) if margin is not None else None)
    return state["time"], result
