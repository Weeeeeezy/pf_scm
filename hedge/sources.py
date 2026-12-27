"""Net only post-start positions. Each wallet has its own startup boundary."""
import logging

from .hyper import StaleSnapshot, fresh, now_ms
from .logic import ZERO, Position, Snapshot, fmt, number

log = logging.getLogger(__name__)


class Sources:
    def __init__(self, users, markets):
        self.users = users
        self.markets = markets
        self.started = {}
        self.last = {}
        self.excluded = {}
        self.lines = {}
        self.active = {}

    def fill(self, dex, user, coin, stamp, fill):
        key = user, coin
        if key not in self.excluded or stamp <= self.started[dex, user]:
            return
        start = number(fill["startPosition"])
        end = start
        if fill.get("side") in ("B", "A") and "sz" in fill:
            end += number(fill["sz"]) * (1 if fill["side"] == "B" else -1)
        if start * end <= 0:
            del self.excluded[key]

    def combine(self, dex, frames, *, initial=False, preview=False, after=0):
        if len(frames) != len(self.users) + 1:
            raise StaleSnapshot("Нужны снимки всех A и B")
        *states, hedge = frames
        now = now_ms()
        stamps = [s.time for s in frames]
        fresh(hedge.time, now)
        if max(stamps) - min(stamps) > 2000:
            raise StaleSnapshot("Разница времени снимков больше 2 секунд")
        for user, state in zip(self.users, states):
            fresh(state.time, now, max(after, self.last.get((dex, user), 0)))

        result = {}
        for index, (user, state) in enumerate(zip(self.users, states), 1):
            if not preview:
                self.last[dex, user] = state.time
            if initial:
                self.started[dex, user] = state.time
            active = state.positions.keys() & self.markets.keys()
            previous = self.active.get((dex, user), set())
            if not preview:
                self.active[dex, user] = active
            for coin in sorted(active | previous):
                key = user, coin
                pos = state.get(coin)
                if initial and pos.size:
                    self.excluded[key] = pos.size
                ignored = self.excluded.get(key, ZERO) * pos.size > 0
                if not preview:
                    if not ignored:
                        self.excluded.pop(key, None)
                    line = pos.size, pos.leverage, ignored
                    if self.lines.get(key) != line:
                        log.info("%s · A%d %s · %s%s", coin, index, fmt(pos.size),
                                 pos.leverage or ("режим неизвестен" if pos.size else "закрыто"), " · стартовая, пропускаю" if ignored else "")
                        self.lines[key] = line
                if pos.size and not ignored:
                    size = result.get(coin, Position()).size + pos.size
                    result[coin] = Position(size, abs(size) * pos.mark)
        return Snapshot(min(s.time for s in states), result), hedge
