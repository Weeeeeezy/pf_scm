"""External USDC deposits and their allocation between the tracked wallets."""
import json
import logging
from decimal import Decimal
from threading import Event

from .. import database
from ..expenses import core, solana, storage
from .classify import core_deposit, solana_deposit

log = logging.getLogger("uvicorn.error")


def enabled(cfg):
    return cfg.network == "mainnet" and cfg.deposits_from is not None


def _sources(wallet):
    yield "core", wallet.address
    if wallet.solana:
        yield "solana", wallet.solana


def _key(cfg, chain, address):
    # Separate watermarks from network costs. Old fee receipts omit most incoming transfers.
    return cfg.network, "deposit-v1:" + chain, address


def _check(db, key):
    return db.execute("SELECT start, through_ms, warning FROM expense_checks "
                      "WHERE network=? AND chain=? AND address=?", key).fetchone()


def _core(db, key, api, start, end):
    address = key[-1]
    for item in core.ledger(api, address, start, end):
        candidate = core_deposit(item, address)
        if candidate:
            tx = item["hash"] + "/" + str(item["delta"].get("nonce", ""))
            storage.put(db, *key, tx, item["time"], candidate)


def _solana(db, key, rpc, start, end, stop):
    network, _, owner = key
    fees = network, "solana", owner
    check = _check(db, fees)
    if check and check["start"] <= start and check["through_ms"] >= end:
        # The fee collector already enumerated finalized signatures for this owner and its token accounts.
        found = {r["tx"]: r["time"] for r in storage.receipts(db, *fees, start)}
    else:
        found = solana.signatures(rpc, owner, start)
    known = {r["tx"] for r in storage.receipts(db, *key, start)}
    if not found.keys() - known:
        return
    # The same Pump payout can appear on the fee payer and the recipient.
    bridges = {r["tx"] for r in db.execute("SELECT tx,data FROM expense_receipts "
               "WHERE network=? AND chain='solana' AND time>=? AND time<=?", (network, start, end))
               if "vault" in json.loads(r["data"])}
    for sig, stamp in sorted(found.items(), key=lambda item: item[1]):
        if stop.is_set():
            raise InterruptedError
        if sig in known or stamp > end:
            continue
        candidate = None
        if sig not in bridges:
            tx = solana.transaction(rpc, sig)
            if tx["blockTime"] * 1000 != stamp:
                raise ValueError("Разное время транзакции Solana")
            candidate = solana_deposit(tx, owner)
        # Remember checked non-deposits too, so overlapping scans do not fetch them again.
        storage.put(db, *key, sig, stamp, candidate or {})


def refresh(path, cfg, api, end, stop=None):
    if not enabled(cfg) or end < cfg.deposits_from:
        return
    stop = stop or Event()
    rpc = solana.RPC(api.tls, stop)
    try:
        with database.connect(path) as db:
            for wallet in cfg.wallets:
                if wallet.exclude_from_deposits:
                    continue
                for chain, address in _sources(wallet):
                    if stop.is_set():
                        return
                    key = _key(cfg, chain, address)
                    start = storage.cursor(db, *key, cfg.deposits_from)
                    try:
                        if chain == "core":
                            _core(db, key, api, start, end)
                        else:
                            _solana(db, key, rpc, start, end, stop)
                        storage.check(db, *key, cfg.deposits_from, end)
                    except Exception as error:
                        if stop.is_set():
                            return
                        log.warning("Депозиты %s · %s: %s", wallet.name, chain, error)
                        storage.check(db, *key, cfg.deposits_from, end, "не удалось обновить")
    finally:
        rpc.close()


def _account(db, cfg, wallet, asof):
    rows, checks = [], []
    partial = False
    for chain, address in _sources(wallet):
        key = _key(cfg, chain, address)
        check = _check(db, key)
        if not check or check["start"] > cfg.deposits_from or not check["through_ms"]:
            return dict(name=wallet.name, rows=[], through=None, partial=True)
        through = min(check["through_ms"], asof)
        checks.append(through)
        if check["warning"] or asof - through > 900_000:
            partial = True
        for r in storage.receipts(db, *key, cfg.deposits_from):
            if "amount" not in r:
                continue
            rows.append(dict(chain=chain, tx=r["tx"].split("/")[0], time=r["time"],
                             sender=r["sender"], amount=Decimal(r["amount"])))
    rows.sort(key=lambda r: (r["time"], r["tx"]), reverse=True)
    return dict(name=wallet.name, rows=rows, through=min(checks), partial=partial)


def report(db, cfg, asof):
    if not enabled(cfg):
        return None
    owned = {key: w for w in cfg.wallets for key in _sources(w)}
    with db:
        db.execute("BEGIN")
        accounts = [_account(db, cfg, w, asof) for w in cfg.wallets if not w.exclude_from_deposits]
    # Show a single verified snapshot, even during a poll or when just one RPC failed.
    ready = all(a["through"] is not None for a in accounts)
    through = min((a["through"] for a in accounts), default=None) if ready else None
    transfers = []
    deltas = {a["name"]: Decimal(0) for a in accounts}
    for account in accounts:
        if account["through"] is None:
            account.update(amount=None, count=None)
            continue
        cutoff = through if ready else account["through"]
        rows = []
        for r in account["rows"]:
            if r["time"] > cutoff:
                continue
            sender = owned.get((r["chain"], r["sender"]))
            if sender is None:
                rows.append(r)
            elif ready and not sender.exclude_from_deposits and sender.name != account["name"]:
                # The recipient's receipt represents both legs. Fees stay in expenses.
                recipient = account["name"]
                transfers.append(dict(r, sender=sender.name, recipient=recipient))
                deltas[sender.name] -= r["amount"]
                deltas[recipient] += r["amount"]
        account.update(through=cutoff, rows=rows, count=len(rows),
                       amount=sum((r["amount"] for r in rows), Decimal(0)))
    for account in accounts:
        delta = deltas[account["name"]] if ready else None
        account.update(transferDelta=delta, netAmount=account["amount"] + delta if ready else None)
    transfers.sort(key=lambda r: (r["time"], r["tx"]), reverse=True)
    return dict(start=cfg.deposits_from, accounts=accounts, through=through, transfers=transfers,
                partial=any(a["partial"] for a in accounts),
                count=sum(a["count"] for a in accounts) if ready else None,
                amount=sum((a["amount"] for a in accounts), Decimal(0)) if ready else None)
