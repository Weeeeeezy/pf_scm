"""HyperCore fees and USDC funding movements, including both sides of Pump Bridge."""
from ..events import number
from . import storage

PUMP = "0xf9d33da08b05e3a78b878ebbedc50485d6e49374"


def parse(item, address):
    d = item["delta"]
    kind = d["type"]
    # One internal transfer appears on both accounts. Charge only its sender.
    if kind == "send":
        sender, target = d["user"].lower(), d["destination"].lower()
        if address not in {sender, target}:
            raise ValueError("Чужая проводка HyperCore")
        outgoing = sender == address
        route = PUMP in (sender, target) and d["token"] == "USDC"
        fee = number(d.get("fee", 0))
        if number(d.get("nativeTokenFee", 0)):
            raise ValueError("Требуется проверка nativeTokenFee")
        if not route and not (outgoing and fee):
            return None
        return dict(kind="pump" if route else "send", outgoing=outgoing,
                    amount=number(d["amount"]), fee=fee, symbol=d.get("feeToken") or d["token"])
    if kind in {"withdraw", "spotTransfer", "internalTransfer", "subAccountTransfer"}:
        if kind != "withdraw" and d.get("user", "").lower() != address:
            return None
        if number(d.get("fee", 0)):
            return dict(kind=kind, outgoing=True, amount=number(d.get("usdc", d.get("amount", 0))),
                        fee=number(d["fee"]), symbol=d.get("feeToken") or "USDC")
    return None


def ledger(api, address, start, end):
    while start <= end:
        items = api._public(api.url, "userNonFundingLedgerUpdates", user=address, startTime=start, endTime=end)
        if not isinstance(items, list):
            raise ValueError("Нет журнала переводов")
        for item in items:
            if not start <= item["time"] <= end:
                raise ValueError("Неверное время перевода")
            yield item
        if len(items) < 500:
            break
        latest = max(i["time"] for i in items)
        if latest == start:
            raise ValueError("Неполная страница HyperCore")
        start = latest


def collect(db, cfg, api, address, end):
    key = cfg.network, "core", address
    start = storage.cursor(db, *key, cfg.expenses_from)
    for item in ledger(api, address, start, end):
        data = parse(item, address)
        if data:
            tx = item["hash"] + "/" + str(item["delta"].get("nonce", ""))
            storage.put(db, *key, tx, item["time"], data)
    storage.check(db, *key, cfg.expenses_from, end)
