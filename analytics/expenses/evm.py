"""Gas paid by the sender on HyperEVM. HyperCore transfers are handled separately."""
from decimal import Decimal
from http.client import HTTPException
import json
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from . import storage

RPC = "https://rpc.hyperliquid.xyz/evm"
EXPLORER = "https://pt.cloud.blockscout.com/api/v2/addresses"


def _read(request, tls):
    try:
        with urlopen(request, timeout=8, context=tls) as response:
            data = json.load(response)
    except (OSError, HTTPException, ValueError) as exc:
        raise ValueError(f"Не удалось проверить историю HyperEVM ({exc})") from exc
    if not isinstance(data, dict):
        raise ValueError("Неверный ответ HyperEVM")
    return data


def _rpc(tls, method, params):
    body = json.dumps(dict(jsonrpc="2.0", id=1, method=method, params=params)).encode()
    data = _read(Request(RPC, body, {"Content-Type": "application/json"}), tls)
    if data.get("error") or data.get("result") is None:
        raise ValueError(f"HyperEVM {method} без подтверждения")
    return data["result"]


def _quantity(value):
    if not re.fullmatch(r"0x(?:0|[1-9a-fA-F][0-9a-fA-F]*)", str(value)):
        raise ValueError("Неверное число в ответе HyperEVM")
    return int(value, 16)


def _hashes(tls, address):
    # Blockscout is only a discovery index. It can lag, omit transactions or list pending ones.
    seen, pages = set(), set()
    params = {"filter": "from"}
    while True:
        query = urlencode(sorted(params.items()))
        if query in pages:
            raise ValueError("Повтор страницы HyperEVM")
        pages.add(query)
        page = _read(Request(f"{EXPLORER}/{address}/transactions?{query}"), tls)
        if not isinstance(page.get("items"), list):
            raise ValueError("Нет истории Blockscout HyperEVM")
        for item in page["items"]:
            if not isinstance(item, dict) or item.get("block_number") is None:
                continue
            tx = str(item.get("hash")).lower()
            if not re.fullmatch(r"0x[0-9a-f]{64}", tx):
                raise ValueError("Неверный хеш транзакции HyperEVM")
            if tx not in seen:
                seen.add(tx)
                yield tx
        params = page.get("next_page_params")
        if not params:
            return
        if not isinstance(params, dict):
            raise ValueError("Неверная страница HyperEVM")
        # Pending pages can have null block_number and index in their cursor.
        params = {k: v for k, v in params.items() if v is not None}
        params["filter"] = "from"


def _outgoing(tls, address, remaining):
    # A zero nonce proves an empty history. Otherwise require contiguous outgoing
    # nonces down to zero or one confirmed transaction before the cursor.
    if remaining == 0:
        return
    for tx in _hashes(tls, address):
        row = _rpc(tls, "eth_getTransactionByHash", [tx])
        if (not isinstance(row, dict) or row.get("hash") != tx or str(row.get("from")).lower() != address
                or not re.fullmatch(r"0x[0-9a-f]{64}", str(row.get("blockHash")))
                or _quantity(row.get("nonce")) != remaining - 1):
            raise ValueError(f"Не подтверждена исходящая HyperEVM с nonce {remaining - 1}")
        yield tx, row["blockHash"]
        remaining -= 1
        if not remaining:
            return
    raise ValueError(f"Неполная история HyperEVM, отсутствует nonce {remaining - 1}")


def _gas(tls, tx, address, block):
    receipt = _rpc(tls, "eth_getTransactionReceipt", [tx])
    if (not isinstance(receipt, dict) or receipt.get("transactionHash") != tx
            or str(receipt.get("from")).lower() != address or receipt.get("blockHash") != block):
        raise ValueError("Не совпадает квитанция HyperEVM")
    # Reverted transactions also pay for the gas they consumed.
    wei = _quantity(receipt.get("gasUsed")) * _quantity(receipt.get("effectiveGasPrice"))
    return Decimal(wei) / 10**18


def collect(db, cfg, api, address, end):
    if cfg.network != "mainnet":
        raise ValueError("Проверка HyperEVM доступна только в mainnet")
    key = cfg.network, "evm", address
    start = storage.cursor(db, *key, cfg.expenses_from)
    count = _quantity(_rpc(api.tls, "eth_getTransactionCount", [address, "latest"]))
    known = {r["tx"] for r in storage.receipts(db, *key, start)}
    if count < len(known):
        raise ValueError("Nonce HyperEVM меньше числа сохранённых транзакций")
    for tx, block_hash in _outgoing(api.tls, address, count):
        if tx in known:
            continue
        block = _rpc(api.tls, "eth_getBlockByHash", [block_hash, False])
        if not isinstance(block, dict) or block.get("hash") != block_hash:
            raise ValueError("Не подтверждён блок HyperEVM")
        stamp = _quantity(block.get("timestamp")) * 1000
        if not stamp:
            raise ValueError("Нет времени блока HyperEVM")
        if stamp < start:
            break
        if stamp <= end:
            gas = _gas(api.tls, tx, address, block_hash)
            storage.put(db, *key, tx, stamp, dict(gas=gas))
    storage.check(db, *key, cfg.expenses_from, end)
