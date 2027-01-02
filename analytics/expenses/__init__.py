"""Read-only network accounting. Slow RPCs never hold up position or fill updates."""
import logging
from decimal import Decimal
from threading import Event

from .. import database, network_prices
from . import core, evm, solana, storage
from .report import attach

log = logging.getLogger("uvicorn.error")


def enabled(cfg):
    return cfg.network == "mainnet" and cfg.expenses_from is not None


def _rates(db, cfg, key, api, stop):
    symbol = "SOL" if key[1] == "solana" else "HYPE"
    for row in list(storage.receipts(db, *key, cfg.expenses_from)):
        if stop.is_set():
            return
        if not row.get("price") and row.get("gas") and Decimal(row["gas"]) > 0:
            price = network_prices.price(symbol, row["time"], api.tls)
            if price:
                tx = row.pop("tx")
                row.pop("time")
                with db:
                    db.execute("UPDATE expense_receipts SET data=? WHERE network=? AND chain=? AND address=? AND tx=?",
                               (database.encode(dict(row, price=price)), *key, tx))


def refresh(path, cfg, api, end, stop=None):
    if not enabled(cfg) or end < cfg.expenses_from:
        return
    stop = stop or Event()
    rpc = solana.RPC(api.tls, stop)
    try:
        with database.connect(path) as db:
            for chain, reader, client in (("core", core, api), ("evm", evm, api), ("solana", solana, rpc)):
                for w in cfg.wallets:
                    if stop.is_set():
                        return
                    address = w.solana if chain == "solana" else w.address
                    if not w.network_expenses or not address:
                        continue
                    key = cfg.network, chain, address
                    try:
                        reader.collect(db, cfg, client, address, end)
                        if chain != "core":
                            _rates(db, cfg, key, api, stop)
                    except Exception as error:
                        if stop.is_set():
                            return
                        log.warning("Сетевые расходы %s · %s: %s", w.name, chain, error)
                        storage.check(db, *key, cfg.expenses_from, end, "не удалось обновить")
    finally:
        rpc.close()


def poll(path, cfg, api, stop, status):
    from .. import deposits

    while not stop.is_set():
        try:
            with database.connect(path) as db:
                end = database.report_time(db, cfg)
            if end:
                refresh(path, cfg, api, end, stop)
                deposits.refresh(path, cfg, api, end, stop)
                status["expenseRevision"] = status.get("expenseRevision", 0) + 1
        except Exception as error:
            log.warning("Не удалось обновить журнал сетевых расходов: %s", error)
        stop.wait(120 if status.get("expenseRevision") else 5)
