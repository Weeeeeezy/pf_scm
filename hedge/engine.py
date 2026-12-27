"""Serial decision loop. Fills wake it up, only confirmed account states drive orders."""

import logging
import secrets
import time
from dataclasses import dataclass
from decimal import Decimal
from queue import Empty

from .hyper import StaleSnapshot, dex_of, fresh, now_ms
from .leverage import MarginSync
from .sources import Sources
from .mirror import Mirror
from .logic import ZERO, Order, Position, Track, Unsafe, adjustment, fmt, number, plan

log = logging.getLogger(__name__)


@dataclass
class Pending:
    cloid: str
    order: Order
    expires: int
    # None means that the request may have arrived but the reply was lost.
    filled: Decimal | None = None

    def parse_reply(self, result):
        if result.get("status") == "err":
            return str(result["response"])[:180]
        if result.get("status") != "ok":
            raise Unsafe("Неизвестный ответ биржи")
        status, = result["response"]["data"]["statuses"]
        if "error" in status:
            return str(status["error"])[:180]
        self.set_fill(number(status["filled"]["totalSz"]))
        return None

    def set_fill(self, quantity):
        if not ZERO <= quantity <= abs(self.order.change):
            raise Unsafe("Недопустимый объём исполнения")
        self.filled = quantity if self.order.change > 0 else -quantity

    def resolve(self, result):
        if result.get("status") != "order":
            raise Unsafe("Биржа не подтвердила статус заявки")
        details = result["order"]
        info = details["order"]
        state = details["status"]
        if (info["coin"] != self.order.coin or info["cloid"] != self.cloid
                or info["side"] != ("B" if self.order.change > 0 else "A")
                or number(info["origSz"]) != abs(self.order.change)):
            raise Unsafe("Идентификаторы заявки не совпадают")
        if state == "filled":
            self.set_fill(abs(self.order.change))
        elif state == "canceled" or state.endswith("Canceled"):
            self.set_fill(abs(self.order.change) - number(info["sz"]))
        elif state == "rejected" or state.endswith("Rejected"):
            self.set_fill(ZERO)
        else:
            raise Unsafe("Нет окончательного статуса IOC")


class Engine:
    def __init__(self, gateway, live=False):
        self.api = gateway
        self.cfg = gateway.config
        self.group = None
        self.live = live
        self.tracks = {}
        self.pending = {}
        self.unresolved = set()
        self.margins = MarginSync(gateway, live)
        self.mirror = Mirror(gateway, live)
        # Avoid polling hundreds of quiet markets when no filter is configured.
        self.preview = self.cfg.coins[:3] or ("SOL",)
        self.last = {}
        self.last_report = {}
        self.next_try = {}
        self.failures = {}
        self.due = {}
        self.after = {}
        self.since = {}
        self.values = {}
        self.ready = False

    def report(self, coin, text, warning=False):
        if self.last_report.get(coin) != text:
            (log.warning if warning else log.info)("%s · %s", coin, text)
            self.last_report[coin] = text

    def display_settings(self, dex, source, hedge, just_managed=()):
        if self.live:
            return
        coins = set(self.preview).union(source.positions, hedge.positions, just_managed)
        for coin in sorted(c for c in coins & self.api.markets.keys() if dex_of(c) == dex):
            track = self.tracks.get(coin)
            self.margins.display(coin, source.get(coin), hedge.get(coin), (track.expected if track and track.overlay else hedge.get(coin).size))

    def start(self):
        if self.ready:
            raise Unsafe("Повторная инициализация сессии")
        pairs = self.api.pairs(self.api.dexes)
        if pairs.keys() != set(self.api.dexes):
            raise Unsafe("Неполный список площадок на старте")
        if self.cfg.additional_sources:
            self.group = Sources(self.cfg.sources, self.api.markets)
            pairs = {d: self.group.combine(d, frames, initial=True) for d, frames in pairs.items()}
        stamp = now_ms()
        for source, hedge in pairs.values():
            fresh(source.time, stamp)
            fresh(hedge.time, stamp)
            if abs(source.time - hedge.time) > 2000:
                raise StaleSnapshot("Слишком большая разница во времени между счетами")
        for dex, (source, hedge) in pairs.items():
            self.last[dex] = source.time, hedge.time
            self.since[dex] = source.time
            self.after[dex] = [source.time, hedge.time]
            self.due[dex] = 0
            for coin in sorted(source.positions.keys() & self.api.markets.keys()):
                size = source.get(coin).size
                self.tracks[coin] = Track.at_start(size)
                self.report(coin, f"Стартовая A {fmt(size)} · пропускаю до выхода или разворота")
        self.api.outside_positions = {}
        for dex, (source, hedge) in pairs.items():
            if self.cfg.margin_mode == "cross":
                for coin, pos in hedge.positions.items():
                    if coin in self.api.markets and pos.size and pos.leverage and pos.leverage.mode != "cross":
                        log.warning("%s · на B открыта Isolated · новые входы заблокированы", coin)
            self.display_settings(dex, source, hedge)
        self.ready = True
        log.info("Начальная сверка завершена. Отслеживаются только новые входы.")

    def notification(self, event):
        user, fills, snapshot = event
        if user not in (*self.cfg.sources, self.cfg.hedge):
            return
        side = int(user == self.cfg.hedge)
        for fill in fills:
            coin = fill["coin"]
            if coin not in self.api.markets:
                continue
            dex, stamp = dex_of(coin), fill["time"]
            if type(stamp) is not int or stamp <= self.since[dex] or stamp > now_ms() + 1000:
                continue
            self.after[dex][side] = max(stamp, self.after[dex][side])
            if stamp > self.last[dex][side] or not snapshot:
                self.due[dex] = 0
            # A complete close and same-side re-entry can happen between polls.
            # Only a confirmed post-start opening fill can release this exclusion.
            track = self.tracks.get(coin)
            if not side and self.group:
                self.group.fill(dex, user, coin, stamp, fill)
            if not side and track and track.old_source:
                start = number(fill["startPosition"])
                end = start
                if fill.get("side") in ("A", "B") and "sz" in fill:
                    end += number(fill["sz"]) * (1 if fill["side"] == "B" else -1)
                # A close followed by a same-side re-entry may fit in one poll.
                # Replays only clear the exclusion once. Never add raw fill sizes
                # to the target: the fresh post-fill position already includes them.
                if not start or start * end <= 0:
                    track.old_source = ZERO
                    self.due[dex] = 0

    def drain(self):
        while True:
            try:
                self.notification(self.api.events.get_nowait())
            except Empty:
                break

    def validate(self, dex, source, hedge):
        for i, state in enumerate((source, hedge)):
            fresh(state.time, now_ms(), max(self.after[dex][i], self.last[dex][i]))
        if abs(source.time - hedge.time) > 2000:
            raise StaleSnapshot("Слишком большая разница во времени между счетами")

    def reject(self, order, message):
        coin = order.coin
        count = self.failures.get(coin, 0) + 1
        self.failures[coin] = count
        self.next_try[coin] = (order.change, time.monotonic() + min(2 ** min(count, 5), 30))
        self.report(coin, f"ХЕДЖ НЕПОЛНЫЙ · отказ биржи · {message}", True)

    def confirm(self, coin, hedge, stamp):
        pending = self.pending[coin]
        track = self.tracks[coin]
        if pending.filled is None:
            # A timeout is not a rejection. Never create another order blindly.
            if stamp < pending.expires + 1000:
                return
            try:
                pending.resolve(self.api.status(pending.cloid))
            except (KeyError, ValueError, TypeError, Unsafe):
                self.unresolved.add(coin)
                track.paused = f"Неизвестен результат {pending.cloid}. Проверь счёт вручную"
                self.pending.pop(coin)
                return
        target = track.expected + pending.filled
        if hedge.size == target:
            track.record_fill(pending.filled)
            self.pending.pop(coin)
            if pending.filled == ZERO:
                self.reject(pending.order, "Нет исполнения")
            else:
                self.failures.pop(coin, None)
                self.next_try.pop(coin, None)
                log.info("%s · подтверждено изменение %s · позиция %s",
                         coin, fmt(pending.filled), fmt(target))
        elif stamp > pending.expires + 5000:
            self.unresolved.add(coin)
            track.paused = f"Исполнение {pending.cloid} расходится с позицией. Проверь счёт вручную"
            self.pending.pop(coin)

    def submit(self, order):
        coin = order.coin
        if not self.live:
            self.tracks[coin].record_fill(order.change)
            if not self.tracks[coin].expected:
                self.margins.forget_virtual(coin)
            log.info("СИМУЛЯЦИЯ · %s · B виртуально %s", order, fmt(self.tracks[coin].expected))
            return
        pending = Pending("0x" + secrets.token_hex(16), order, now_ms() + 5000)
        self.pending[coin] = pending
        log.info("ЗАЯВКА · %s · %s", order, pending.cloid)
        try:
            reply = self.api.send(order, pending.cloid, pending.expires)
            rejected = pending.parse_reply(reply)
        except Exception as error:
            log.error("%s · ответ не подтверждён (%s). Проверяю ID, не повторяю заявку",
                      coin, type(error).__name__)
            return
        if rejected is not None:
            self.pending.pop(coin)
            self.reject(order, rejected)

    def prepare_action(self, coin, source, hedge, order=None, book=None):
        """Recheck positions and settings before trading or updating margin alone."""
        s, h = source.get(coin), hedge.get(coin)
        dex = dex_of(coin)
        track = self.tracks[coin]
        outside = track.outside
        # Margin settings apply to the whole contract, including the initial lot.
        cross = self.cfg.margin_mode == "cross"
        sync = (cross or not outside) and (order is None or not order.reduce_only)
        if cross and h.size and getattr(h.leverage, "mode", None) != "cross":
            if (order is None or not order.reduce_only or not track.overlay
                    or order.change * track.overlay >= 0 or abs(order.change) > abs(track.overlay)):
                raise Unsafe("На B уже есть позиция без подтверждённого Cross. Проверь режим B")
        if cross and order is None:
            return None
        if self.unresolved and ((order and not order.reduce_only) or (sync and s.leverage != h.leverage)):
            raise Unsafe("Неясен результат ордера по " + ", ".join(sorted(self.unresolved))
                         + ". До ручной сверки увеличение и смена плеча отключены")
        if outside and order is None:
            return None
        if sync and not cross:
            self.margins.check_target(coin, s.leverage)
        if not self.live:
            if sync:
                target = s.leverage
                if cross:
                    setting = h.leverage if h.size else self.margins.display_setting(self.cfg.hedge, coin, h)
                    target = self.margins.cross_target(coin, setting)
                self.margins.align(coin, target, None)
            return order
        if order is None and s.leverage == h.leverage:
            self.margins.align(coin, s.leverage, h.leverage)
            return None

        # Flat B has no assetPositions entry. Use a fresh reading, never the
        # display cache. Then verify both sizes, source settings and open orders.
        actual = None
        try:
            if sync and not h.size:
                actual = self.api.read_leverage(self.cfg.hedge, coin)
            frames = self.api.recheck(coin)
        except Unsafe:
            raise
        except Exception as exc:
            raise Unsafe(f"Не удалось сверить позиции и настройки B ({type(exc).__name__})") from None
        self.drain()
        if self.group:
            new_s, new_h = self.group.combine(dex, frames, preview=True, after=self.after[dex][0])
        else:
            new_s, new_h = frames
        self.validate(dex, new_s, new_h)
        a, b = new_s.get(coin), new_h.get(coin)
        if b.size != h.size:
            track.paused = "Позиция B изменилась во время отправки. Проверь счёт"
            raise Unsafe(track.paused)
        if (a.size != s.size
                or (cross and b.leverage != h.leverage)
                or (sync and not cross and a.leverage != s.leverage)):
            self.due[dex] = 0
            raise Unsafe("Позиция или плечо изменились перед отправкой. Пересчитываю")
        if order is not None:
            fresh(book.time, now_ms())
            order = plan(coin, self.api.markets[coin], a, b, book, track.overlay)
        if sync:
            if b.size:
                actual = b.leverage
            target = self.margins.cross_target(coin, actual) if cross else a.leverage
            if not self.margins.align(coin, target, actual):
                # The next cycle must confirm the venue state and get a new
                # book. A successful updateLeverage response is not a fill.
                self.due[dex] = 0
                raise Unsafe(f"Запрошено {target} на B. Жду подтверждения")
        return order

    def update(self, dex, source, hedge):
        if not self.ready:
            raise Unsafe("Сначала нужна начальная сверка")
        self.validate(dex, source, hedge)
        self.last[dex] = source.time, hedge.time
        just_managed = tuple(self.margins.virtual)
        coins = (source.positions.keys() | self.tracks.keys()) & self.api.markets.keys()
        for coin in sorted(c for c in coins if dex_of(c) == dex):
            track = self.tracks.setdefault(coin, Track.at_start(ZERO))
            s, h = source.get(coin), hedge.get(coin)
            if coin in self.pending:
                self.confirm(coin, h, hedge.time)
                if coin in self.pending:
                    continue
            if not self.live:
                if h.size:
                    self.margins.virtual[coin] = h.leverage
                mark = s.mark or h.mark or self.values.get(coin, ZERO)
                virtual = h.size + track.overlay
                h = Position(virtual, abs(virtual) * mark, self.margins.virtual.get(coin, h.leverage))
            self.mirror.reconcile_fill(coin, track, h.size)
            if not track.observe(s.size, h.size):
                if track.paused:
                    self.report(coin, "ПАУЗА · " + track.paused, True)
                continue
            outside = track.outside
            if outside:
                self.api.outside_positions[coin] = (outside, hedge.time)
            else:
                self.api.outside_positions.pop(coin, None)
            if s.size or h.size:
                self.values[coin] = s.mark or h.mark
            else:
                self.values.pop(coin, None)
            if self.mirror.blocked(coin, s.size, track.overlay):
                self.report(coin, "Сработал TP/SL на B · жду закрытия на A, добор отключён", True)
                continue
            if outside and any(k[0] == coin for k in self.mirror.orders) and (
                    not track.mirror_size or s.size * track.overlay >= 0 or abs(s.size) < abs(track.overlay)):
                try:
                    self.mirror.sync(coin, ZERO, ZERO, [])
                except Exception as exc:
                    self.report(coin, f"Проверь TP/SL · не подтверждена отмена ({type(exc).__name__})", True)
                    continue
            if not h.size and s.size and any(k[0] == coin for k in self.mirror.orders):
                self.report(coin, "Жду отмены предыдущих TP/SL на B", True)
                continue
            delta = s.size + track.overlay
            if not delta:
                self.next_try.pop(coin, None)
                self.failures.pop(coin, None)
                if s.size:
                    try:
                        self.prepare_action(coin, source, hedge)
                    except Unsafe as error:
                        self.report(coin, f"дельта 0 · настройки не подтверждены · {error}", True)
                        continue
                    label = "B" if self.live else "B виртуально"
                    if outside:
                        self.report(coin, f"A {fmt(s.size)} · {label} {fmt(h.size)} · вне бота {fmt(outside)} · "
                                    f"хедж {fmt(track.overlay)} · дельта новых сделок 0")
                    else:
                        self.report(coin, f"A {fmt(s.size)} · {label} {fmt(h.size)} · "
                                    f"{h.leverage or self.margins.virtual.get(coin)} · дельта 0")
                else:
                    self.report(coin, f"A закрыта · хедж бота 0 · B {fmt(h.size)}")
                continue
            if coin in self.next_try:
                previous, until = self.next_try[coin]
                change = adjustment(s.size, h.size, track.overlay)
                if previous == change and time.monotonic() < until:
                    continue
                if previous != change:
                    self.failures.pop(coin, None)
            status = f"Pump {fmt(s.size)} · хедж {fmt(h.size)} · дельта {fmt(delta)}"
            if outside:
                status = (f"A {fmt(s.size)} · B {fmt(h.size)} · хедж бота {fmt(track.overlay)} · "
                          f"изменение {fmt(-delta)} · дельта {fmt(delta)}")
            increasing = adjustment(s.size, h.size, track.overlay) * h.size >= 0
            if increasing and self.pending:
                self.report(coin, status + " · жду подтверждения предыдущей заявки", True)
                continue
            try:
                book = self.api.quote(coin)
                self.drain()
                self.validate(dex, source, hedge)
                fresh(book.time, now_ms())
                order = plan(coin, self.api.markets[coin], s, h, book, track.overlay)
                order = self.prepare_action(coin, source, hedge, order, book)
            except Unsafe as error:
                self.report(coin, f"{status} · ХЕДЖ НЕПОЛНЫЙ · {error}", True)
                continue
            self.report(coin, status)
            self.submit(order)
            self.due[dex] = 0

        # Print the result of this cycle alongside the two actual accounts.
        self.display_settings(dex, source, hedge, just_managed)

    def poll(self, due):
        pairs = self.api.pairs(due)
        self.drain()
        delayed = []
        checked = {}
        for dex, frames in pairs.items():
            try:
                if self.group:
                    if not frames:
                        raise StaleSnapshot("Нет снимков счетов")
                    fresh(frames[-1].time, now_ms(), max(self.after[dex][1], self.last[dex][1]))
                    source, hedge = self.group.combine(dex, frames, after=self.after[dex][0])
                else:
                    source, hedge = frames
                self.update(dex, source, hedge)
                checked[dex] = source, hedge
            except StaleSnapshot as exc:
                # A fill can precede its next account frame. Retry only this DEX.
                self.due[dex] = 0
                delayed.append((dex or "core", str(exc)))
        if not self.group:
            self.mirror.poll(self, checked)
        if delayed:
            log.warning("Жду свежие данные · площадок %d · %s · %s",
                        len(delayed), *delayed[0])

    def run(self):
        self.api.listen()
        self.start()
        last_ok = time.monotonic()
        last_poll = {}
        while True:
            try:
                self.drain()
                now = time.monotonic()
                due = [d for d in self.due if self.due[d] <= now and now - last_poll.get(d, -1) >= 0.5]
                if not self.group:
                    self.mirror.include_due(self, due, now, last_poll)
                if not due:
                    try:
                        self.notification(self.api.events.get(timeout=0.2))
                    except Empty:
                        pass
                    continue
                for dex in due:
                    active = any(dex_of(c) == dex and (t.overlay or c in self.pending)
                                 for c, t in self.tracks.items())
                    self.due[dex] = now + (2 if active or not dex else 8)
                    last_poll[dex] = now
                self.poll(due)
                if now - last_ok >= 60:
                    log.info("Сверка работает · на паузе %s · ожидают подтверждения %s",
                             sum(bool(t.paused) for t in self.tracks.values()), len(self.pending))
                    last_ok = now
            except Exception as error:
                detail = str(error) if isinstance(error, Unsafe) else type(error).__name__
                log.warning("Сверка прервана · %s · повтор через 2 с. Проверь открытые позиции", detail)
                time.sleep(2)
                for dex in self.due:
                    self.due[dex] = 0
