"""Receive live events, track freshness, buffer receipts and wake the journal worker."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import logging
from threading import Lock
from time import monotonic, time

from . import database
from .balance import compare, position_margin
from .collector import WS_USER_LIMIT
from .events import account_snapshot, event_id, spot_usdc
from .risk_feed import RiskFeed
from .solana_balances import SolanaBalances

log = logging.getLogger("uvicorn.error")
MAX_AGE = 12
BALANCE_INTERVAL = 20
MAX_BALANCE_AGE = 45
MODE_TTL = 300


@dataclass(frozen=True)
class Balance:
    # spotState has no exchange timestamp. Track receipt and expiration separately.
    mode: str
    value: Decimal
    streamed: bool = False
    received: int = field(default_factory=lambda: int(time() * 1000))
    seen: float = field(default_factory=lambda: monotonic())


def settings(positions):
    return {c: (p["size"], p.get("leverage"), p.get("mode")) for c, p in positions.items()}


def _margin_changed(position, before):
    fields = ("size", "mark", "marginUsed", "leverage", "mode")
    return any(position.get(key) != before.get(key) for key in fields)


def _account(wallet, snapshot, recent, balance, now):
    stamp, positions = snapshot or (None, {})
    margin = position_margin(positions) if recent else None
    value = balance.value if balance and now - balance.seen <= MAX_BALANCE_AGE else None
    return dict(name=wallet.name, hedge=wallet.hedge, mode=balance.mode if balance else None,
                balance=value, balanceTime=balance.received if balance else None, balanceFresh=value is not None,
                positionsFresh=recent, marginUsed=margin, marginTime=stamp, marginFresh=margin is not None)


class Monitor:
    def __init__(self, path, cfg, wake):
        self.path, self.cfg, self.wake = path, cfg, wake
        self.wallets = {w.name: w for w in cfg.wallets}
        self.lock = Lock()
        self.margin_revision = 0
        self.seen, self.pending = {}, set()
        self.balances = {}
        self.modes = {}
        self.risk = RiskFeed(cfg.wallets[0].address, MAX_AGE)
        self.solana = SolanaBalances(cfg)
        self.receipts = {w.name: {} for w in cfg.wallets}
        self.retries = {}
        self.names = {w.address: w.name for w in cfg.wallets}
        # Persisted values are never presented as live, even if the PC clock is skewed.
        with database.connect(path) as db:
            self.snapshots = database.saved_snapshots(db, cfg)

    def event(self, channel, data):
        if channel == "allDexsClearinghouseState":
            self.risk.perps(data)
            return
        if channel == "spotState":
            self._spot_state(data)
            return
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

    def _spot_state(self, data):
        # A bad optional balance message must never disconnect the fill and position feed.
        try:
            name = self.names.get(data["user"].lower())
            if not name:
                return
            value = spot_usdc(data["spotState"])
        except (KeyError, AttributeError, TypeError, ValueError, InvalidOperation) as error:
            log.warning("Пропущен снимок spotState: %s", error)
            return
        if name == self.cfg.hedge:
            self.risk.spot(data["spotState"])
        with self.lock:
            mode, expires = self.modes.get(name, (None, 0))
            if mode == "unifiedAccount" and expires > monotonic():
                self.balances[name] = Balance(mode, value, streamed=True)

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
            now = monotonic()
            cutoff = now - MAX_AGE
            recent = {name for name, seen in self.seen.items() if seen >= cutoff}
            snapshots = self.snapshots.copy()
            balances = self.balances.copy()
            revision = self.margin_revision
            mode, expires = self.modes.get(self.cfg.hedge, (None, 0))
        result = compare(self.cfg, snapshots, self.wallets.keys() <= recent,
                         hedge_fresh=self.cfg.hedge in recent)
        accounts = []
        for w in self.cfg.wallets:
            row = _account(w, snapshots.get(w.name), w.name in recent, balances.get(w.name), now)
            row.update(self.solana.current(w.solana, now))
            accounts.append(row)
        return dict(result, marginRevision=revision, accounts=accounts,
                    hedgeRisk=self.risk.current(mode if expires > now else None, now))

    def poll_balances(self, api, stop):
        # Confirm the account mode on startup and periodically. Active unified
        # streams need no other requests, all other balances use the REST fallback.
        with ThreadPoolExecutor(max_workers=5) as pool:
            while not stop.is_set():
                now = monotonic()
                jobs = {}
                with self.lock:
                    balances = self.balances.copy()
                for wallet in self.cfg.wallets:
                    name = wallet.name
                    mode, expires = self.modes.get(name, (None, 0))
                    previous = balances.get(name)
                    if expires <= now:
                        mode = None
                    elif previous and previous.streamed and now - previous.seen <= MAX_AGE:
                        continue
                    jobs[pool.submit(api.usdc_balance, wallet.address, mode)] = name
                batch = {}
                for job in as_completed(jobs):
                    name = jobs[job]
                    try:
                        mode, value = job.result()
                        batch[name] = Balance(mode, value)
                    except Exception as error:
                        log.warning("Баланс USDC %s: %s", name, error)
                with self.lock:
                    for name in jobs.values():
                        result = batch.get(name)
                        if result and self.modes.get(name, (None, 0))[1] <= now:
                            self.modes[name] = result.mode, now + MODE_TTL
                        # A WS tick during this poll is newer than its REST request.
                        current = self.balances.get(name)
                        if current and current.streamed and current.seen >= now:
                            continue
                        if result is None:
                            self.balances.pop(name, None)
                        else:
                            self.balances[name] = result
                stop.wait(BALANCE_INTERVAL)

    def drain(self):
        with self.lock:
            batch, self.pending = self.pending, set()
            self.wake.clear()
            return batch

    def backup(self, api, stop):
        # Keep accounts outside the WS limit within the five-second comparison window.
        rest_only = self.cfg.wallets[WS_USER_LIMIT:]
        with ThreadPoolExecutor(max_workers=5) as pool:
            while not stop.wait(3 if rest_only else 5):
                with self.lock:
                    cutoff = monotonic() - 5
                    late = [w for w in self.cfg.wallets[:WS_USER_LIMIT] if self.seen.get(w.name, -1e20) <= cutoff]
                jobs = {w: pool.submit(api, "clearinghouseState", user=w.address, dex="") for w in (*rest_only, *late)}
                for w, job in jobs.items():
                    try:
                        self.update(w.name, account_snapshot(job.result()))
                    except Exception as error:
                        log.warning("Сверка позиции %s: %s", w.name, error)
