"""Current mainnet USDC holdings, independent of trading collateral and expense receipts."""
from dataclasses import dataclass, replace
from decimal import Decimal
from itertools import cycle
import logging
import re
from threading import Lock
from time import monotonic, time

from .expenses import solana

log = logging.getLogger("uvicorn.error")
POLL_INTERVAL = 12
MAX_AGE = 30
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"


@dataclass(frozen=True)
class Snapshot:
    slot: int
    amount: Decimal
    received: int
    expires: float


def read_balance(rpc, owner):
    """Validate the entire response before replacing a wallet's previous snapshot."""
    result = rpc("getTokenAccountsByOwner", [
        owner, {"mint": solana.USDC}, {"encoding": "jsonParsed", "commitment": "confirmed"},
    ])
    try:
        slot, rows = result["context"]["slot"], result["value"]
        if type(slot) is not int or slot <= 0 or not isinstance(rows, list):
            raise ValueError("Нет подтверждённого снимка Solana")
        seen = set()
        units = 0
        for row in rows:
            key, account = row["pubkey"], row["account"]
            if not re.fullmatch("[1-9A-HJ-NP-Za-km-z]{32,44}", key) or key in seen:
                raise ValueError("Некорректный или повторный токен-счёт Solana")
            seen.add(key)
            data = account["data"]
            parsed = data["parsed"]
            info = parsed["info"]
            if (account["owner"] != TOKEN_PROGRAM or account["executable"] is not False
                    or data["program"] != "spl-token" or parsed["type"] != "account"
                    or info["owner"] != owner or info["mint"] != solana.USDC
                    or info["state"] not in ("initialized", "frozen")):
                raise ValueError("Не подтверждён токен-счёт USDC владельца")
            token = info["tokenAmount"]
            raw, decimals = token["amount"], token["decimals"]
            if (type(decimals) is not int or decimals != 6 or not re.fullmatch("[0-9]{1,20}", raw)
                    or int(raw) >= 2**64):
                raise ValueError("Некорректное количество USDC Solana")
            units += int(raw)
    except (KeyError, TypeError) as error:
        raise ValueError("Неполный ответ Solana") from error
    return slot, Decimal(units) / 1_000_000


class SolanaBalances:
    def __init__(self, cfg):
        self.owners = tuple(dict.fromkeys(w.solana for w in cfg.wallets
                                          if cfg.network == "mainnet" and w.solana))
        self.lock = Lock()
        self.snapshots = {}

    def current(self, address, now):
        owner = address if address in self.owners else None
        with self.lock:
            snapshot = self.snapshots.get(owner)
        return dict(solanaAddress=owner, solanaBalance=snapshot.amount if snapshot else None,
                    solanaTime=snapshot.received if snapshot else None,
                    solanaFresh=snapshot is not None and now < snapshot.expires)

    def _refresh(self, rpc, owner):
        try:
            slot, amount = read_balance(rpc, owner)
            # RPC context has a slot, not a wall-clock timestamp. Replays cannot renew its age.
            with self.lock:
                previous = self.snapshots.get(owner)
                if previous and slot <= previous.slot:
                    raise ValueError("Слот Solana не обновился")
                self.snapshots[owner] = Snapshot(slot, amount, int(time() * 1000), monotonic() + MAX_AGE)
        except Exception as error:
            with self.lock:
                previous = self.snapshots.get(owner)
                if previous:
                    self.snapshots[owner] = replace(previous, expires=0)
            if not isinstance(error, InterruptedError):
                log.warning("Баланс USDC Solana %s: %s", owner, error)

    def poll(self, api, stop):
        if not self.owners or stop.is_set():
            return
        # Spread a pass across the interval. The shared RPC implementation also
        # enforces backoff on rate limits and checks the stop event before retries.
        spacing = POLL_INTERVAL / len(self.owners)
        rpc = solana.RPC(api.tls, stop)
        try:
            for owner in cycle(self.owners):
                if stop.is_set():
                    break
                deadline = monotonic() + spacing
                self._refresh(rpc, owner)
                if stop.wait(max(0, deadline - monotonic())):
                    break
        finally:
            rpc.close()
