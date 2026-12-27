"""Only a complete REST pass can advance a wallet's history cursor."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from . import database
from .collector import PublicAPI, history
from .live import account_snapshot
from .matcher import build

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


def load_settings(db, cfg, api, pool, batch, cursors):
    # A flat account has no assetPositions entry. Use its selected leverage
    # only as an explicitly labelled estimate, once per historical market.
    missing = {(r["address"], r["coin"]) for r in database.missing_settings(db, cfg)}
    for w in cfg.wallets:
        if w.address not in cursors:
            missing.update((w.address, r["coin"]) for r in batch[w]["fills"]
                           if r.get("feeToken") == "USDC" and r.get("dir") not in ("Buy", "Sell"))
    requests = [(w, c) for w in cfg.wallets for addr, c in sorted(missing)
                if w.address == addr and not w.hedge and not c.startswith(("@", "#"))
                and "/" not in c and not any(c in p for _, p in batch[w]["states"].values())]
    futures = {(w, c): pool.submit(api, "activeAssetData", user=w.address, coin=c)
               for w, c in requests[:3]}
    for (w, c), future in futures.items():
        try:
            lev = future.result().get("leverage")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(lev, dict):
            batch[w].setdefault("settings", {})[c] = lev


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
            if monitor:
                data["receipts"] = monitor.receipts_through(w.name, history_start(cursors, w), stamp)
            cursor = latest[w.address] if end is None else end
            added.update(database.save_batch(db, cfg, w, data, cursor))
        book = build(cfg, database.journal(db, cfg))
        if end is None:
            book["asof"] = max(book["asof"], *(b["states"][""][0] for b in batch.values()))
        database.cache(db, cfg, book)
    if monitor:
        for w, data in batch.items():
            monitor.update(w.name, data["states"][""], notify=False)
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
            batch = {w: job.result() for w, job in jobs.items()}
            dexes.update(f["coin"].split(":")[0] for data in batch.values()
                         for f in data["fills"] if ":" in f["coin"])
            states = {(w, dex): pool.submit(api, "clearinghouseState", user=w.address, dex=dex)
                      for w in cfg.wallets for dex in dexes}
            for (w, dex), job in states.items():
                snapshot = account_snapshot(job.result())
                if snapshot[0] < end - 5000:
                    raise ValueError("Устаревший снимок счёта")
                batch[w]["states"][dex] = snapshot
            if isinstance(api, PublicAPI):
                load_settings(db, cfg, api, pool, batch, cursors)
        return publish(db, cfg, batch, cursors, monitor, end=end)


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
            snapshot = account_snapshot(api("clearinghouseState", user=w.address, dex=""))
            data = gather(api, w, history_start(cursors, w), snapshot[0], events)
            data["states"][""] = snapshot
            return w, data

        with ThreadPoolExecutor(max_workers=5) as pool:
            batch = dict(pool.map(fetch, targets))
        _, added = publish(db, cfg, batch, cursors, monitor)
        return added
