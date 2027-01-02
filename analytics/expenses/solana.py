"""Finalized wallet and USDC token-account transactions. The payer is key zero."""
from decimal import Decimal as D
import http.client
import json
import time

from . import storage

USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
PUMP = "Dsug6JqUcLJaTJCx7ufPREeHjnMakmVEAYSi5oaAEnzK"
VAULT = "5Zs2Gi9kKvMzzRxmXc5TPEhGBhon2TdMMRAqRx26B4aC"


class RPC:
    def __init__(self, tls, stop):
        self.connection = http.client.HTTPSConnection("api.mainnet-beta.solana.com", context=tls, timeout=9)
        self.stop = stop
        self.next_call = 0

    def __call__(self, method, params):
        body = json.dumps(dict(jsonrpc="2.0", id=1, method=method, params=params))
        for attempt in range(3):
            if self.stop.wait(max(0, self.next_call - time.monotonic())):
                raise InterruptedError
            self.next_call = time.monotonic() + 0.35
            try:
                self.connection.request("POST", "/", body, {"Content-Type": "application/json"})
                response = self.connection.getresponse()
                data = response.read()
                if response.status == 429:
                    self.next_call = time.monotonic() + max(10, int(response.getheader("Retry-After") or 10))
                    continue
                if response.status != 200:
                    raise ValueError(f"Solana HTTP {response.status}")
                result = json.loads(data).get("result")
                if result is None:
                    raise ValueError(f"Solana {method} без результата")
                return result
            except (OSError, http.client.HTTPException):
                self.connection.close()
                if attempt == 2:
                    raise
        raise ValueError("Лимит запросов Solana")

    def close(self):
        self.connection.close()


def signatures(rpc, owner, start):
    # Payouts often reference only the recipient's USDC token account.
    tokens = rpc("getTokenAccountsByOwner", [owner, {"mint": USDC},
                  {"encoding": "jsonParsed", "commitment": "finalized"}])
    found = {}
    for key in [owner, *(t["pubkey"] for t in tokens["value"])]:
        opts = dict(commitment="finalized", limit=500)
        while True:
            page = rpc("getSignaturesForAddress", [key, opts])
            if not isinstance(page, list):
                raise ValueError("Нет истории Solana")
            for entry in page:
                if type(entry["blockTime"]) is not int:
                    raise ValueError("Нет времени Solana")
                stamp = entry["blockTime"] * 1000
                if stamp >= start:
                    found[entry["signature"]] = stamp
            if len(page) < opts["limit"] or page[-1]["blockTime"] * 1000 < start:
                break
            if opts.get("before") == page[-1]["signature"]:
                raise ValueError("Повтор страницы Solana")
            opts["before"] = page[-1]["signature"]
    return found


def transaction(rpc, signature):
    result = rpc("getTransaction", [signature, dict(encoding="jsonParsed", commitment="finalized",
                                                    maxSupportedTransactionVersion=1)])
    if result["transaction"]["signatures"][0] != signature or not result.get("meta"):
        raise ValueError("Нет подтверждения транзакции Solana")
    return result


def _usdc(balances, owner):
    return sum(int(b["uiTokenAmount"]["amount"]) for b in balances
               if b["mint"] == USDC and b["owner"] == owner)


def _destination(instruction):
    # DepositForSwap contains a length-prefixed destination string.
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    value = 0
    for ch in instruction.get("data", ""):
        value = value * 58 + alphabet.index(ch)
    data = value.to_bytes((value.bit_length() + 7) // 8, "big")
    if data[:8].hex() == "574876e1f9e14978" and int.from_bytes(data[40:44], "little") == 42:
        return data[44:86].decode("ascii").lower()


def receipt(tx, owner):
    msg, meta = tx["transaction"]["message"], tx["meta"]
    payer = msg["accountKeys"][0]["pubkey"]
    fee = D(meta["fee"]) / 10**9
    result = dict(gas=fee if payer == owner else D(0), sponsor=payer != owner, usdc=D(0))
    if meta["err"] is not None:
        return result  # Failed transactions still charge their payer.
    instructions = [i for i in msg["instructions"] if i["programId"] == PUMP]
    if not instructions:
        return result
    before, after = meta["preTokenBalances"], meta["postTokenBalances"]
    delta = _usdc(after, owner) - _usdc(before, owner)
    vault_delta = _usdc(after, VAULT) - _usdc(before, VAULT)
    if delta * vault_delta < 0:
        result["usdc"] = D(delta) / 10**6
        result["vault"] = D(vault_delta) / 10**6
        result["destination"] = _destination(instructions[0]) if delta < 0 else None
        result["primary"] = delta < 0 or any(
            b["owner"] == owner and b["mint"] == USDC and
            msg["accountKeys"][b["accountIndex"]]["pubkey"] in instructions[0].get("accounts", [])
            for b in after)
    return result


def collect(db, cfg, rpc, owner, end):
    key = cfg.network, "solana", owner
    start = storage.cursor(db, *key, cfg.expenses_from)
    found = signatures(rpc, owner, start)
    known = {r["tx"] for r in storage.receipts(db, *key, start)}
    for sig, stamp in sorted(found.items(), key=lambda item: item[1]):
        if sig in known or stamp > end:
            continue
        tx = transaction(rpc, sig)
        if tx.get("blockTime") is None or tx["blockTime"] * 1000 != stamp:
            raise ValueError("Разное время транзакции Solana")
        storage.put(db, *key, sig, stamp, receipt(tx, owner))
    storage.check(db, *key, cfg.expenses_from, end)
