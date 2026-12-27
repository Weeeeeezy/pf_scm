"""Fresh, independent exchange positions. No inferred fills or order placement."""
from concurrent.futures import ThreadPoolExecutor
import logging
from threading import Lock
from time import monotonic

from . import database
from .events import ZERO, account_snapshot, event_id, number

log = logging.getLogger("uvicorn.error")
MAX_AGE = 12
MAX_SKEW_MS = 5000


def _hedge_liquidation(hedge):
    # Both prices must be from the same Hyper snapshot, even if a source tick is newer.
    mark = number(hedge["mark"])
    price = hedge.get("liquidationPx")
    distance = None
    if price is not None:
        gap = mark - number(price) if number(hedge["size"]) > 0 else number(price) - mark
        distance = max(ZERO, gap) * 100 / mark
    return dict(mark=mark, price=price, distancePct=distance, time=hedge["time"])


def compare(cfg, snapshots, fresh, *, hedge_fresh=False):
    """Compare signed lots by coin, including orphan hedges. No offset across coins."""
    stamps = [s[0] for s in snapshots.values()]
    complete = all(w.name in snapshots for w in cfg.wallets)
    valid = bool(fresh and complete and max(stamps) - min(stamps) <= MAX_SKEW_MS)
    coins = sorted({coin for _, positions in snapshots.values() for coin in positions})
    rows = []
    margins = {False: ZERO, True: ZERO}
    for coin in coins:
        legs = []
        for w in cfg.wallets:
            t, positions = snapshots.get(w.name, (None, {}))
            if coin not in positions:
                continue
            p = positions[coin]
            margin = p.get("marginUsed")
            if margin is None:
                margins[w.hedge] = None
            elif margins[w.hedge] is not None:
                margins[w.hedge] += number(margin)
            legs.append(dict(wallet=w.name, hedge=w.hedge, time=t, **p))
        sources = [p for p in legs if not p["hedge"]]
        hedge = next((p for p in legs if p["hedge"]), None)
        a = sum((number(p["size"]) for p in sources), ZERO)
        b = number(hedge["size"]) if hedge else ZERO
        delta = a + b
        mark = number(max(legs, key=lambda x: x["time"])["mark"])
        offset = sum((abs(number(p["size"])) for p in sources), ZERO) > abs(a)
        if not valid:
            status = "STALE"
        elif not delta:
            status = "OFFSET" if offset else "BALANCED"
        elif not a:
            status = "EXTRA"
        elif not b:
            status = "MISSING"
        elif a * b > 0:
            status = "SAME_SIDE"
        else:
            status = "SHORTFALL" if abs(a) > abs(b) else "EXCESS"
        rows.append(dict(coin=coin, sourceSize=a, hedgeSize=b, target=-a, status=status,
            delta=delta if valid else None, exposure=abs(delta)*mark if valid else None,
            hedgeLiquidation=_hedge_liquidation(hedge) if hedge and (valid or hedge_fresh) else None,
            mark=mark, offset=offset, legs=legs))
    return dict(asof=min(stamps, default=None), fresh=valid, complete=complete, rows=rows,
                pumpMargin=margins[False] if complete else None,
                hedgeMargin=margins[True] if complete else None)


def settings(positions):
    return {c: (p["size"], p.get("leverage"), p.get("mode")) for c, p in positions.items()}


def _margin_changed(position, before):
    fields = ("size", "mark", "marginUsed", "leverage", "mode")
    return any(position.get(key) != before.get(key) for key in fields)


class Monitor:
    def __init__(self, path, cfg, wake):
        self.path, self.cfg, self.wake = path, cfg, wake
        self.wallets = {w.name: w for w in cfg.wallets}
        self.lock = Lock()
        self.margin_revision = 0
        self.seen, self.pending = {}, set()
        self.receipts = {w.name: {} for w in cfg.wallets}
        self.retries = {}
        self.names = {w.address: w.name for w in cfg.wallets}
        # Persisted values are never presented as live, even if the PC clock is skewed.
        with database.connect(path) as db:
            self.snapshots = database.saved_snapshots(db, cfg)

    def event(self, channel, data):
        name = self.names.get(data.get("user", "").lower())
        if not name:
            return
        if channel == "clearinghouseState":
            if data.get("dex", "") == "":
                self.update(name, account_snapshot(data["clearinghouseState"]))
        elif channel in ("userFills", "userFundings"):
            with self.lock:
                # The fill index used by REST can lag behind the position feed.
                # Keep actual, unaggregated receipts until the index catches up.
                if channel == "userFills":
                    recent = self.receipts[name]
                    for row in data.get("fills", []):
                        if not all(k in row for k in ("time", "coin", "tid", "oid", "side", "px", "sz",
                                                     "startPosition", "fee", "feeToken", "closedPnl")):
                            continue
                        recent[event_id(channel, row)] = row
                    while len(recent) > 2000:
                        del recent[min(recent)]
                if data.get("isSnapshot"):
                    return
                self.pending.add((name, "fills" if channel == "userFills" else "funding"))
                self.wake.set()

    def receipts_through(self, name, start, end):
        with self.lock:
            return [r for key, r in self.receipts[name].items() if start <= key[0] <= end]

    def recheck(self, book):
        # A fill can arrive before its position, or a REST snapshot before
        # either copy of the receipt. Retry only lagging wallets, never trades.
        with self.lock:
            lagging = set(book["recheck"])
            lagging.update(name for name, rows in self.receipts.items()
                           if any(key[0] > book["asof"] for key in rows))
            for name in self.receipts:
                if name not in lagging:
                    self.retries.pop(name, None)
                elif self.retries.get(name, 0) < 2:
                    self.retries[name] = self.retries.get(name, 0) + 1
                    self.pending.add((name, "retry"))
                    self.wake.set()

    def update(self, name, snapshot, notify=True, *, sampled_at=None):
        with self.lock:
            prev = self.snapshots.get(name)
            if prev and snapshot[0] <= prev[0]:
                return
            self.snapshots[name] = snapshot
            self.seen[name] = monotonic() if sampled_at is None else sampled_at
            before = prev[1] if prev else {}
            changed = {coin: p for coin, p in snapshot[1].items()
                       if p.get("marginUsed") is not None and _margin_changed(p, before.get(coin, {}))}
            first_margin = any(before.get(c, {}).get("marginUsed") is None for c in changed)
            if notify and prev and (settings(before) != settings(snapshot[1]) or first_margin):
                # Changes can arrive before userFills. Also recover if only REST is available.
                old = {c: p["size"] for c, p in prev[1].items()}
                new = {c: p["size"] for c, p in snapshot[1].items()}
                self.pending.add((name, "fills" if new != old else "settings"))
                self.wake.set()
        # Never hold the monitor lock while waiting for the SQLite writer. A
        # published REST batch has already persisted the exact same observation.
        if notify and changed:
            database.record_live_margins(self.path, self.cfg, self.wallets[name], snapshot[0], changed)
            # Notify the history tab only after the independent write commits.
            with self.lock:
                self.margin_revision += 1

    def current(self):
        with self.lock:
            cutoff = monotonic() - MAX_AGE
            recent = {name for name, seen in self.seen.items() if seen >= cutoff}
            snapshots = self.snapshots.copy()
            revision = self.margin_revision
        result = compare(self.cfg, snapshots, self.wallets.keys() <= recent,
                         hedge_fresh=self.cfg.hedge in recent)
        return dict(result, marginRevision=revision)

    def drain(self):
        with self.lock:
            batch, self.pending = self.pending, set()
            self.wake.clear()
            return batch

    def backup(self, api, stop):
        # Only poll missing or delayed streams. Mainnet history has a separate rate budget.
        with ThreadPoolExecutor(max_workers=5) as pool:
            while not stop.wait(5):
                with self.lock:
                    late = [w for w in self.cfg.wallets if monotonic() - self.seen.get(w.name, -1e20) >= 5]
                jobs = {w: pool.submit(api, "clearinghouseState", user=w.address, dex="") for w in late}
                for w, job in jobs.items():
                    try:
                        self.update(w.name, account_snapshot(job.result()))
                    except Exception as error:
                        log.warning("Сверка позиции %s: %s", w.name, error)
