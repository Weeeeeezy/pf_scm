"""Only a complete REST pass can advance a wallet's history cursor."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from decimal import InvalidOperation
import logging
from time import monotonic

from . import database
from .collector import PublicAPI, history
from .events import account_snapshot, fill, is_contract, is_perp_fill
from .matcher import build

log = logging.getLogger("uvicorn.error")
OVERLAP_MS = 5 * 60_000


def history_start(cursors, wallet):
    return max(0, cursors.get(wallet.address, 0) - OVERLAP_MS)


def gather(api, wallet, start, end, events=None):
    """Fetch all event types on full sync, only the notified types on a fast refresh."""
    batch = dict(fills=[], funding=[], orders=[], states={}, alerts=[])
    for kind, method in (("fills", "userFillsByTime"), ("funding", "userFunding")):
        if events is None or (wallet.name, kind) in events:
            batch[kind] = history(api, method, wallet.address, start, end)
    if len(batch["fills"]) >= 10000:
        batch["alerts"].append("достигнут предел 10 000 исполнений, возможен пробел в истории")
    if events is None:
        orders = api("historicalOrders", user=wallet.address)
        if not isinstance(orders, list):
            raise ValueError("Нет истории ордеров")
        if len(orders) >= 2000:
            batch["alerts"].append("получен лимит истории ордеров, старые статусы могут отсутствовать")
        batch["orders"] = [r for r in orders if r["statusTimestamp"] <= end]
    return batch


def observe(api, wallet, start, end):
    """No orders, funding, subscriptions or fast refresh for an external wallet."""
    data = gather(api, wallet, start, end, {(wallet.name, "fills")})
    # Reject malformed external receipts before they can block a trading report.
    for row in data["fills"]:
        if is_perp_fill(row):
            fill(wallet.name, row)
    data["states"][""] = account_snapshot(api("clearinghouseState", user=wallet.address, dex=""))
    return data


def load_changes(cfg, api, pool, batch, end):
    """Optional history. On restart or after a new fill, check recent on-chain changes."""
    if cfg.network != "mainnet":
        return
    latest = {w: max((f["time"] for f in data["fills"]), default=0) for w, data in batch.items()}
    todo = [w for w in batch if latest[w] > api.checked_fills.get(w.address, -1)]
    if not todo:
        return
    try:
        universe = api.universe()
    except (OSError, ValueError, KeyError, TypeError) as error:
        log.warning("Индексы рынков для истории плеча: %s", error)
        return
    jobs = {w: pool.submit(api.leverage_changes, w.address, universe, end) for w in todo}
    for w, job in jobs.items():
        try:
            batch[w]["changes"] = job.result()
            batch[w]["checkedThrough"] = latest[w]
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            log.warning("История плеча %s: %s", w.name, error)


def load_settings(db, cfg, api, pool, batch, cursors):
    # A flat account has no assetPositions entry. Use its selected leverage
    # only as an explicitly labelled estimate, once per historical market.
    missing = {(r["address"], r["coin"]) for r in database.missing_settings(db, cfg)}
    for w in batch:
        if w.address not in cursors:
            missing.update((w.address, r["coin"]) for r in batch[w]["fills"]
                           if r.get("feeToken") == "USDC" and is_perp_fill(r))
    requests = [(w, c) for w in batch for addr, c in sorted(missing)
                if w.address == addr and is_contract(c)
                and not any(c in p for _, p in batch[w]["states"].values())]
    futures = {(w, c): pool.submit(api, "activeAssetData", user=w.address, coin=c)
               for w, c in requests[:3]}
    for (w, c), future in futures.items():
        try:
            lev = future.result().get("leverage")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(lev, dict):
            batch[w].setdefault("settings", {})[c] = lev


def _timed_snapshot(api, wallet, dex):
    # Loading history and committing the batch can outlast the live quote.
    snapshot = account_snapshot(api("clearinghouseState", user=wallet.address, dex=dex))
    return snapshot, monotonic()


def publish(db, cfg, batch, cursors, monitor, *, end=None):
    """Commit receipts and the derived report together. Fast snapshots keep the last full cursor."""
    added = Counter()
    with db:
        db.execute("BEGIN IMMEDIATE")
        latest = database.watermarks(db, cfg)
        if end is not None and any(latest.get(w.address, 0) > end for w in batch):
            raise ValueError("Уже загружены более свежие данные")
        for w, data in batch.items():
            stamp = data["states"][""][0] if end is None else end
            if monitor and w not in cfg.observers:
                data["receipts"] = monitor.receipts_through(w.name, history_start(cursors, w), stamp)
            cursor = latest[w.address] if end is None else end
            counts = database.save_batch(db, cfg, w, data, cursor)
            if w not in cfg.observers:
                added.update(counts)
        book = build(cfg, database.journal(db, cfg))
        if end is None:
            book["asof"] = max(book["asof"], *(b["states"][""][0] for b in batch.values()))
        database.cache(db, cfg, book)
    if monitor:
        for w, data in batch.items():
            if w not in cfg.observers:
                monitor.update(w.name, data["states"][""], notify=False, sampled_at=data["sampled_at"])
        monitor.recheck(book)
    return book, dict(added)


def sync(path, cfg, api=None, monitor=None):
    """Collect at one exchange-time cutoff. Network I/O is outside the write transaction."""
    api = api or PublicAPI(cfg)
    with database.connect(path) as db:
        cursors = database.watermarks(db, cfg)
        dexes = database.known_dexes(db, cfg) | {""}
        end, _ = account_snapshot(api("clearinghouseState", user=cfg.wallets[0].address, dex=""))
        if any(cursors.get(w.address, 0) > end for w in cfg.wallets):
            raise ValueError("Биржа вернула более ранний снимок, повторю запрос позже")
        with ThreadPoolExecutor(max_workers=4) as pool:
            jobs = {w: pool.submit(gather, api, w, history_start(cursors, w), end) for w in cfg.wallets}
            observers = {w: pool.submit(observe, api, w, history_start(cursors, w), end)
                         for w in cfg.observers}
            batch = {w: job.result() for w, job in jobs.items()}
            dexes.update(f["coin"].split(":")[0] for data in batch.values()
                         for f in data["fills"] if ":" in f["coin"])
            states = {(w, dex): pool.submit(_timed_snapshot, api, w, dex)
                      for w in cfg.wallets for dex in dexes}
            for (w, dex), job in states.items():
                snapshot, sampled_at = job.result()
                if not dex:
                    batch[w]["sampled_at"] = sampled_at
                if snapshot[0] < end - 5000:
                    raise ValueError("Устаревший снимок счёта")
                batch[w]["states"][dex] = snapshot
            for w, job in observers.items():
                try:
                    batch[w] = job.result()
                except (OSError, ValueError, KeyError, TypeError, InvalidOperation, AttributeError) as error:
                    log.warning("Сверка коллов %s: %s", w.name, error)
            if isinstance(api, PublicAPI):
                load_changes(cfg, api, pool, batch, end)
                load_settings(db, cfg, api, pool, batch, cursors)
        result = publish(db, cfg, batch, cursors, monitor, end=end)
        if isinstance(api, PublicAPI):
            api.checked_fills.update({w.address: data["checkedThrough"] for w, data in batch.items()
                                      if "checkedThrough" in data})
        return result


def refresh_events(path, cfg, api, events, monitor):
    """Refresh changed accounts without advancing the history cursor."""
    changed = {name for name, _ in events}
    targets = [w for w in cfg.wallets if w.name in changed]
    if not targets:
        return {}
    with database.connect(path) as db:
        cursors = database.watermarks(db, cfg)
        if not all(w.address in cursors for w in cfg.wallets):
            return {}

        def fetch(w):
            snapshot, sampled_at = _timed_snapshot(api, w, "")
            data = gather(api, w, history_start(cursors, w), snapshot[0], events)
            data["sampled_at"] = sampled_at
            data["states"][""] = snapshot
            return w, data

        with ThreadPoolExecutor(max_workers=5) as pool:
            batch = dict(pool.map(fetch, targets))
        _, added = publish(db, cfg, batch, cursors, monitor)
        return added
