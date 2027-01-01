"""Short-lived hedge snapshots. Never write these to the trading journal."""
from concurrent.futures import ThreadPoolExecutor
import logging
from threading import Lock
from time import monotonic

from . import risk
from .balance import MAX_SKEW_MS

log = logging.getLogger("uvicorn.error")
METADATA_TTL = 600
REST_INTERVAL = 6


class RiskFeed:
    def __init__(self, address, max_age):
        self.address, self.max_age = address, max_age
        self.lock = Lock()
        self.market = None
        self.expires = 0
        self.states, self.balance = None, None
        self.seen = self.spot_seen = float("-inf")

    def perps(self, data):
        try:
            if data["user"].lower() != self.address:
                return
            pairs = data["clearinghouseStates"]
            states = dict(pairs)
            if "" not in states or len(states) != len(pairs):
                raise ValueError("Не все рынки распознаны")
            self._update(states, monotonic())
        except (KeyError, AttributeError, TypeError, ValueError) as error:
            log.warning("Пропущен снимок риска Hyper: %s", error)

    def _update(self, states, seen, spot=None):
        stamp = states[""]["time"]
        if type(stamp) is not int or stamp <= 0:
            raise ValueError("Нет времени снимка")
        with self.lock:
            # A slow REST batch can fill a missing spot tick without replacing
            # newer perp prices. Replaying a block must not renew its age.
            if spot is not None and seen >= self.spot_seen:
                self.balance, self.spot_seen = spot, seen
            if self.states and (stamp <= self.states[""]["time"] or seen < self.seen):
                return
            self.states, self.seen = states, seen

    def spot(self, state):
        with self.lock:
            self.balance, self.spot_seen = state, monotonic()

    def current(self, mode, now):
        with self.lock:
            if not mode or not self.market or not self.states:
                return dict(status="pending")
            market, states, spot = self.market, self.states, self.balance
            if now >= self.expires or now - self.seen > self.max_age:
                return dict(status="stale")
            if mode == "unifiedAccount":
                if spot is None or now - self.spot_seen > self.max_age:
                    return dict(status="stale")
                if abs(self.spot_seen - self.seen) * 1000 > MAX_SKEW_MS:
                    return dict(status="mismatch")
        try:
            return risk.evaluate(mode, market, states, spot)
        except (ArithmeticError, KeyError, AttributeError, TypeError, ValueError):
            return dict(status="incomplete")

    def _refresh(self, api, pool):
        if monotonic() >= self.expires - 60:
            market = risk.markets(*api.risk_metadata())
            with self.lock:
                self.market, self.expires = market, monotonic() + METADATA_TTL
        now = monotonic()
        with self.lock:
            if now - min(self.seen, self.spot_seen) < REST_INTERVAL:
                return
            dexes = self.market.usdc
        jobs = {dex: pool.submit(api.risk_state, self.address, dex) for dex in (*dexes, None)}
        spot = jobs.pop(None)
        self._update({dex: job.result() for dex, job in jobs.items()}, now, spot.result())

    def poll(self, api, stop):
        with ThreadPoolExecutor(max_workers=8) as pool:
            while not stop.is_set():
                try:
                    self._refresh(api, pool)
                except Exception as error:
                    log.warning("Сверка риска Hyper: %s", error)
                stop.wait(REST_INTERVAL if self.market else 30)
