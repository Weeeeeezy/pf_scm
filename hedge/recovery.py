"""Reconstruct hidden reductions of startup lots across a userFills disconnect."""
from collections import Counter, defaultdict
from concurrent.futures import Future
from dataclasses import dataclass, field
import logging
import time

from .hyper import dex_of
from .logic import ZERO, Snapshot, Unsafe
from .sources import fill_signature

log = logging.getLogger(__name__)
PAGE = 2000
LIMIT = 10000


def history(api, user, start, end, epoch):
    """Inclusive pages overlap at the last millisecond. Never skip a full bucket."""
    seen = {}
    while start <= end:
        if api.epoch != epoch:
            raise Unsafe("Повторный обрыв потока")
        rows = api.history_page(user, start, end)
        if len(rows) > PAGE:
            raise Unsafe("Неожиданный размер страницы истории")
        last = start
        for row in rows:
            stamp = row.get("time")
            if type(stamp) is not int or not start <= stamp <= end:
                raise Unsafe("Время исполнения вне запрошенного интервала")
            last = max(last, stamp)
            key = row["coin"], stamp, row["tid"]
            if key in seen and seen[key] != row:
                raise Unsafe("Конфликт записей истории")
            seen[key] = row
        if len(seen) >= LIMIT or (len(rows) == PAGE and last == start):
            raise Unsafe("Достигнут предел истории, полнота не подтверждена")
        if len(rows) < PAGE:
            break
        start = last
    return seen.values()


def trace(rows, user, coin, decimals, base, target):
    """Check the position chain before returning any change to the trading thread."""
    records = {}
    batches = defaultdict(list)
    for row in rows:
        stamp = row["time"]
        signature = fill_signature(row, decimals)
        records[user, coin, stamp, row["tid"]] = signature
        start, side, qty, _ = signature
        batches[stamp].append((start, start + (qty if side == "B" else -qty)))

    pos = lowest = base.get(coin).size
    for stamp, steps in sorted(batches.items()):
        # The order of partial fills sharing a timestamp isn't guaranteed.
        # Check that the edges form one trail, even for splits or round trips.
        edges = defaultdict(list)
        degree = Counter()
        for before, after in steps:
            edges[before].append(after)
            degree[before] += 1
            degree[after] -= 1
            for size in (before, after):
                if lowest * size <= 0:
                    lowest = ZERO
                elif abs(size) < abs(lowest):
                    lowest = size
        first = pos
        if stamp == base.time:
            # Overlap with the last pre-gap frame. It can fall inside this batch.
            first = next((size for size, d in degree.items() if d == 1), pos)
        end = first + sum(after - before for before, after in steps)
        degree[first] -= 1
        degree[end] += 1
        todo, visited = [first], set()
        while todo:
            size = todo.pop()
            if size not in visited:
                visited.add(size)
                todo.extend(edges.pop(size, ()))
        if edges or pos not in visited or any(degree.values()):
            raise Unsafe("Разрыв цепочки startPosition")
        pos = end
    if pos != target.get(coin).size:
        raise Unsafe("История пока не совпала с размером позиции")
    return lowest, records


def recover(api, user, base, target, markets, started, epoch):
    """Worker only reads public history and immutable snapshots. It cannot place orders."""
    by_coin = defaultdict(list)
    for row in history(api, user, max(base.time, started + 1), target.time, epoch):
        if row["coin"] in markets:
            by_coin[row["coin"]].append(row)
    results = {}
    for coin, decimals in markets.items():
        try:
            results[coin] = trace(by_coin[coin], user, coin, decimals, base, target)
        except (Unsafe, ArithmeticError) as exc:
            results[coin] = exc
    return results


@dataclass
class Window:
    base: Snapshot
    coins: set = field(default_factory=set)
    task: Future | None = None
    retry: float = 0
    failures: int = 0


class Recovery:
    """Only the serial engine changes the ledger and releases affected contracts."""

    def __init__(self, api):
        self.api = api
        self.windows = {}
        self.blocked = set()

    def begin(self, ledger):
        # A flat start has no old lot to distinguish from a re-entry. The
        # ordinary position reconciliation already covers these contracts.
        for window in self.windows.values():
            if window.task:
                window.task.cancel()
                window.task = None
        for user, coin in ledger.excluded:
            dex = dex_of(coin)
            base = ledger.frames[dex][ledger.users.index(user)]
            window = self.windows.setdefault((dex, user), Window(base))
            window.coins.add(coin)
        affected = {coin for w in self.windows.values() for coin in w.coins}
        if affected - self.blocked:
            log.warning("Обрыв WS · проверю историю стартовых позиций · %s",
                        ", ".join(sorted(affected)))
        self.blocked = affected

    def ready(self):
        if not self.windows or not self.api.connected:
            return set()
        now = time.monotonic()
        return {dex for (dex, _), w in self.windows.items()
                if (w.task.done() if w.task else w.retry <= now)}

    def reconcile(self, ledger, dex, frames, epoch, urgent):
        for (venue, user), window in list(self.windows.items()):
            if dex != venue:
                continue
            idx = ledger.users.index(user)
            state = frames[idx]
            # A confirmed flat or reversal unambiguously retires the old lot.
            window.coins = {c for c in window.coins if
                            ledger.remaining((user, c), state.get(c).size, commit=False)}
            if window.coins and urgent and self.api.connected and time.monotonic() >= window.retry:
                try:
                    self.advance(ledger, user, dex, window, state, epoch)
                except Exception as error:
                    window.task = None
                    window.failures += 1
                    delay = min(30, 2 ** min(window.failures - 1, 5))
                    window.retry = time.monotonic() + delay
                    reason = str(error) if isinstance(error, Unsafe) else type(error).__name__
                    log.warning("A%d · %s · история не подтверждена · %s · повтор через %d с",
                                idx + 1, ", ".join(sorted(window.coins)), reason, delay)
            if not window.coins:
                if window.task:
                    window.task.cancel()
                del self.windows[dex, user]
        self.blocked = {coin for w in self.windows.values() for coin in w.coins}

    def advance(self, ledger, user, dex, window, state, epoch):
        if window.task is None:
            if state.time <= window.base.time or state.time < self.api.connected_at:
                window.retry = time.monotonic() + 0.25
                return
            markets = {c: ledger.markets[c] for c in window.coins}
            window.task = self.api.history_pool.submit(
                recover, self.api, user, window.base, state, markets, ledger.started[dex, user], epoch)
        if not window.task.done() or epoch != self.api.epoch:
            return
        results = window.task.result()
        window.task = None
        failure = None
        for coin in sorted(window.coins):
            result = results[coin]
            if isinstance(result, Exception):
                failure = result
                continue
            lowest, records = result
            if any(ledger.seen.get(k, sig) != sig for k, sig in records.items()):
                failure = Unsafe("Исполнения WS и REST расходятся")
                continue
            # Later WS fills may already have reduced this amount further.
            # Never replay a historical order or overwrite a newer position.
            ledger.remaining((user, coin), lowest)
            for key, signature in records.items():
                ledger.remember(key, signature)
            window.coins.remove(coin)
            log.info("A%d · %s · история после обрыва WS проверена · исполнений %d",
                     ledger.users.index(user) + 1, coin, len(records))
        if failure:
            raise failure
