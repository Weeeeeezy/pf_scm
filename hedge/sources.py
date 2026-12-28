"""Net only post-start positions. Each wallet has its own startup boundary."""
import logging
from collections import OrderedDict

from .hyper import StaleSnapshot, dex_of, fresh, now_ms
from .logic import ZERO, Position, Snapshot, Unsafe, fmt, number

log = logging.getLogger(__name__)


def fill_signature(fill, decimals):
    """Use the same receipt checks for the live stream and historical replay."""
    start = number(fill.get("startPosition"))
    qty = number(fill.get("sz"))
    px = number(fill.get("px"))
    side = fill.get("side")
    tid = fill.get("tid")
    step = 10 ** decimals
    if (qty <= 0 or px <= 0 or type(tid) is not int or tid < 0 or side not in ("B", "A")
            or start * step % 1 or qty * step % 1):
        raise Unsafe("Некорректное исполнение")
    return start, side, qty, px


class Sources:
    def __init__(self, users, markets):
        self.users = users
        self.markets = markets
        self.started = {}
        self.last = {}
        self.excluded = {}
        self.lines = {}
        self.active = {}
        self.frames = {}
        self.seen = OrderedDict()
        self.updates = {}
        self.invalid = set()
        self.pending = set()

    def remaining(self, key, size, commit=True):
        # Reductions consume new lots first. A startup lot can shrink, never grow.
        old = self.excluded.get(key, ZERO)
        left = min((old, size), key=abs) if old * size > 0 else ZERO
        if commit:
            if left:
                self.excluded[key] = left
            else:
                self.excluded.pop(key, None)
        return left

    def invalidate(self, dex):
        self.invalid.add(dex)
        self.pending = {item for item in self.pending if item[0] != dex}

    def remember(self, identity, signature):
        self.seen[identity] = signature
        if len(self.seen) > 8192:
            self.seen.popitem(last=False)

    def fill(self, dex, user, coin, stamp, fill, snapshot=False):
        """Apply a continuous fill once. Replayed history may only shrink the old lot."""
        if stamp <= self.started[dex, user]:
            return False
        key = user, coin
        tid = fill.get("tid")
        identity = user, coin, stamp, tid
        try:
            signature = fill_signature(fill, self.markets[coin])
        except (Unsafe, ArithmeticError):
            # A malformed message must never release the old lot or poison deduplication.
            self.invalidate(dex)
            return True

        start, side, qty, px = signature
        if identity in self.seen:
            if self.seen[identity] == signature:
                return False
            self.invalidate(dex)
            return True
        self.remember(identity, signature)

        # Even delayed history can prove that an initial lot was cut or closed.
        # Taking the minimum signed remainder is idempotent across replays.
        end = start + (qty if side == "B" else -qty)
        self.remaining(key, start)
        self.remaining(key, end)
        base = self.frames[dex][self.users.index(user)]
        last, position = self.updates.get(key, (base.time, base.get(coin)))
        if stamp >= last:
            self.updates[key] = stamp, Position(end, abs(end) * px, position.leverage)
        if snapshot or stamp <= base.time or stamp < last or position.size != start:
            self.invalidate(dex)
            return True
        if dex not in self.invalid:
            self.pending.add((dex, coin))
        return True

    def check_latest(self, dex, coin, latest):
        """A newer account frame must not contradict the event-based projection."""
        base = self.frames[dex]
        for user, state, newer in zip(self.users, base, latest):
            stamp, position = self.updates.get((user, coin), (state.time, state.get(coin)))
            if newer.time >= stamp and newer.get(coin).size != position.size:
                raise StaleSnapshot("Позиция A в потоке изменилась, нужна сверка")
        hedge, newer = base[-1], latest[-1]
        if newer.time >= hedge.time:
            before, after = hedge.get(coin), newer.get(coin)
            if before.size != after.size or before.leverage != after.leverage:
                raise StaleSnapshot("Позиция B в потоке изменилась, нужна сверка")

    def project(self, dex, coin, stamp):
        """Build a one-contract view without changing account snapshot watermarks."""
        if dex in self.invalid:
            raise StaleSnapshot("Нужна сверка после разрыва потока")
        now = now_ms()
        frames = self.frames[dex]
        total = mark = ZERO
        setting = None
        for user, state in zip(self.users, frames):
            fresh(state.time, now)
            key = user, coin
            _, pos = self.updates.get(key, (state.time, state.get(coin)))
            total += pos.size - self.remaining(key, pos.size, commit=False)
            mark = pos.mark or mark
            setting = pos.leverage
        fresh(stamp, now)
        fresh(frames[-1].time, now)
        pos = Position(total, abs(total) * mark, setting if len(self.users) == 1 else None)
        return Snapshot(stamp, {coin: pos}), frames[-1]

    def validate_frames(self, dex, frames, after=0):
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

        # A snapshot and multiple fills can share one millisecond. A conflicting
        # frame at the fill timestamp cannot safely undo the hedge just submitted.
        for (user, coin), (stamp, position) in self.updates.items():
            if dex_of(coin) == dex:
                state = states[self.users.index(user)]
                if state.time == stamp and state.get(coin).size != position.size:
                    raise StaleSnapshot(f"{coin} · снимок и исполнение в одной мс расходятся")

    def combine(self, dex, frames, *, initial=False, preview=False, after=0):
        self.validate_frames(dex, frames, after)
        *states, hedge = frames
        if not preview:
            self.frames[dex] = frames
            self.invalid.discard(dex)
            self.pending = {item for item in self.pending if item[0] != dex}
            self.updates = {k: v for k, v in self.updates.items() if dex_of(k[1]) != dex}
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
                old = self.remaining(key, pos.size, commit=not preview)
                managed = pos.size - old
                if not preview:
                    line = pos.size, pos.leverage, old
                    if self.lines.get(key) != line:
                        log.info("%s · A%d %s · %s · стартовый остаток %s · новые %s",
                                 coin, index, fmt(pos.size),
                                 pos.leverage or ("режим неизвестен" if pos.size else "закрыто"),
                                 fmt(old), fmt(managed))
                        self.lines[key] = line
                if managed:
                    size = result.get(coin, Position()).size + managed
                    result[coin] = Position(size, abs(size) * pos.mark,
                                            pos.leverage if len(states) == 1 else None)
        return Snapshot(min(s.time for s in states), result), hedge
