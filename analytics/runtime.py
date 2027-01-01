"""Lifetime and scheduling of the read-only collector, independent of HTTP requests."""
from collections import deque
from contextlib import contextmanager
import logging
import threading
import time

from . import collector, deposits, expenses
from .live import Monitor
from .sync import refresh_events, sync

log = logging.getLogger("uvicorn.error")
MAX_FAST_EVENTS_PER_MINUTE = 15


class Runtime:
    def __init__(self, path, cfg, offline, stream):
        self.path = path
        self.cfg = cfg
        self.offline = offline
        self.stream = stream
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.monitor = Monitor(path, cfg, self.wake)
        self.status = dict(syncing=not offline, error=None, stream="Офлайн" if offline else "REST")
        self.queries = deque()

    @contextmanager
    def running(self):
        if self.offline:
            yield
            return

        api = collector.PublicAPI(self.cfg)
        threads = [
            threading.Thread(target=self.worker, args=(api,), daemon=True),
            threading.Thread(target=self.monitor.backup, args=(api, self.stop), daemon=True),
            threading.Thread(target=self.monitor.poll_balances, args=(api, self.stop), daemon=True),
            threading.Thread(target=self.monitor.risk.poll, args=(api, self.stop), daemon=True),
        ]
        if self.monitor.solana.owners:
            threads.append(threading.Thread(target=self.monitor.solana.poll, args=(api, self.stop), daemon=True))
        if expenses.enabled(self.cfg) or deposits.enabled(self.cfg):
            threads.append(threading.Thread(target=expenses.poll,
                args=(self.path, self.cfg, api, self.stop, self.status), daemon=True))
        if self.stream:
            threads.append(threading.Thread(
                target=collector.listen, args=(self.cfg, self.monitor, self.stop, self.status), daemon=True,
            ))
        try:
            for thread in threads:
                thread.start()
            yield
        finally:
            self.stop.set()
            self.wake.set()
            for thread in threads:
                if thread.is_alive():
                    thread.join(timeout=2)

    def fast_events(self):
        """Coalesce bursts. Events outside the budget are covered by the next full pass."""
        if self.stop.wait(0.35):
            return set()
        events = self.monitor.drain()
        if not events:
            return set()
        if all(kind == "retry" for _, kind in events) and self.stop.wait(1.0):
            return set()
        events = {(name, "fills" if kind == "retry" else kind) for name, kind in events}
        now = time.monotonic()
        while self.queries and now - self.queries[0] >= 60:
            self.queries.popleft()
        if len(self.queries) + len(events) > MAX_FAST_EVENTS_PER_MINUTE:
            return set()
        self.queries.extend([now] * len(events))
        return events

    def worker(self, api):
        next_full = 0
        while not self.stop.is_set():
            self.wake.wait(max(0, next_full - time.monotonic()))
            if self.stop.is_set():
                return
            full = time.monotonic() >= next_full
            if full:
                self.monitor.drain()
            else:
                events = self.fast_events()
                if not events:
                    continue

            self.status["syncing"] = True
            try:
                if full:
                    _, added = sync(self.path, self.cfg, api=api, monitor=self.monitor)
                    self.status["error"] = None
                else:
                    added = refresh_events(self.path, self.cfg, api, events, self.monitor)
                self.status["added"] = added
            except Exception as exc:
                self.status["error"] = f"{type(exc).__name__} · {exc}"[:240]
                log.warning("Сохранён предыдущий отчёт. %s", self.status["error"])
            finally:
                if full:
                    delay = self.cfg.refresh_seconds
                    if self.status["error"]:
                        delay = min(20, delay)
                    next_full = time.monotonic() + delay
                self.status["syncing"] = False
