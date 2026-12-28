"""Serial execution from continuous fills, with account snapshots for reconciliation."""

import logging
import secrets
import time
from dataclasses import dataclass
from decimal import Decimal
from queue import Empty

from .hyper import Gateway, StaleSnapshot, dex_of, fresh, now_ms
from .leverage import MarginSync
from .recovery import Recovery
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
    status_errors: int = 0
    retry_status_at: int = 0

    def parse_reply(self, result):
        if result.get("status") == "err" and isinstance(result.get("response"), str):
            return result["response"][:180]
        if result.get("status") != "ok":
            raise Unsafe("Неизвестный ответ биржи")
        status, = result["response"]["data"]["statuses"]
        if not isinstance(status, dict) or len(status) != 1:
            raise Unsafe("Неоднозначный результат IOC")
        if isinstance(status.get("error"), str):
            return status["error"][:180]
        self.set_fill(number(status["filled"]["totalSz"]))
        return None

    def set_fill(self, quantity):
        if not ZERO <= quantity <= abs(self.order.change):
            raise Unsafe("Недопустимый объём исполнения")
        self.filled = quantity if self.order.change > 0 else -quantity

    def resolve(self, result):
        if not isinstance(result, dict) or result.get("status") != "order":
            raise Unsafe("Биржа не подтвердила статус заявки")
        details = result["order"]
        info = details["order"]
        state = details["status"]
        if not isinstance(state, str):
            raise Unsafe("Нет статуса заявки")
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
        self.resync = set()
        self.recovery = Recovery(gateway)
        self.stream_epoch = {}
        self.live = live
        self.tracks = {}
        self.pending = {}
        self.deferred = set()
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
        self.fast = {}
        self.waiting = {}
        self.stream_wait = None
        self.stream_warned = False
        self.last_fallback = {}
        self.revisions = {}
        self.stale = set()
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
        pairs = dict(self.api.pairs(self.api.dexes))
        if pairs.keys() != set(self.api.dexes):
            raise Unsafe("Неполный список площадок на старте")
        self.ledger = Sources(self.cfg.sources, self.api.markets)
        if self.cfg.additional_sources:
            self.group = self.ledger
        for dex, frames in pairs.items():
            managed = self.ledger.combine(dex, frames, initial=True)
            self.stream_epoch[dex] = getattr(self.api, "epoch", 0)
            if self.group:
                pairs[dex] = managed
        stamp = now_ms()
        for source, hedge in pairs.values():
            fresh(source.time, stamp)
            fresh(hedge.time, stamp)
            if abs(source.time - hedge.time) > 2000:
                raise StaleSnapshot("Слишком большая разница во времени между счетами")
        for dex, (source, hedge) in pairs.items():
            self.revisions[dex] = 0
            self.last[dex] = source.time, hedge.time
            self.since[dex] = source.time
            self.after[dex] = [source.time, hedge.time]
            self.due[dex] = 0
            for coin in sorted(source.positions.keys() & self.api.markets.keys()):
                size = source.get(coin).size
                self.tracks[coin] = Track.at_start(size)
                self.report(coin, f"Стартовая A {fmt(size)} · игнорирую только исходный объём")
        self.api.outside_positions = {}
        for dex, (source, hedge) in pairs.items():
            if self.cfg.margin_mode == "cross":
                for coin, pos in hedge.positions.items():
                    if coin in self.api.markets and pos.size and pos.leverage and pos.leverage.mode != "cross":
                        log.info("%s · сохраняю настройки открытой позиции B · %s", coin, pos.leverage)
            self.display_settings(dex, source, hedge)
        self.ready = True
        log.info("Начальная сверка завершена. Отслеживаются новые входы и доборы.")

    def expedite(self, dex, delay=0):
        # Coalesce a burst of fills on one venue into a single account read.
        when = time.monotonic() + delay
        self.fast[dex] = min(when, self.fast.get(dex, when))

    def notification(self, event):
        user, fills, snapshot = event
        if user is not None and user not in (*self.cfg.sources, self.cfg.hedge):
            return
        if (user is None or not isinstance(fills, list)
                or any(not isinstance(f, dict) or not isinstance(f.get("coin"), str)
                       or not f["coin"] for f in fills)):
            # A broken batch is indistinguishable from a transport gap.
            self.recovery.begin(self.ledger)
            for dex in self.last:
                self.revisions[dex] += 1
                self.ledger.invalidate(dex)
                self.resync.add(dex)
                if any(dex_of(c) == dex for c in self.tracks.keys() | self.recovery.blocked):
                    self.expedite(dex)
            return
        side = int(user == self.cfg.hedge)
        for fill in fills:
            coin = fill["coin"]
            if coin not in self.api.markets:
                continue
            dex, stamp = dex_of(coin), fill.get("time")
            if type(stamp) is not int or stamp > now_ms() + 1000:
                self.revisions[dex] += 1
                self.ledger.invalidate(dex)
                self.due[dex] = 0
                self.expedite(dex)
                continue
            if not side and stamp <= self.since[dex]:
                continue
            if side and snapshot and stamp <= self.after[dex][1]:
                continue
            if not side:
                if not self.ledger.fill(dex, user, coin, stamp, fill, snapshot):
                    continue
            elif stamp > self.last[dex][1] or not snapshot:
                self.ledger.invalidate(dex)
            self.revisions[dex] += 1
            self.after[dex][side] = max(stamp, self.after[dex][side])
            if stamp > self.last[dex][side] or not snapshot or dex in self.ledger.invalid:
                self.due[dex] = 0
                self.expedite(dex)

    def drain(self):
        while True:
            try:
                self.notification(self.api.events.get_nowait())
            except Empty:
                break

    def revision(self, dex):
        return self.revisions[dex], getattr(self.api, "epoch", 0)

    def guard_read(self, dex, before):
        self.drain()
        if before != self.revision(dex):
            self.expedite(dex)
            raise StaleSnapshot("Во время проверки сменился поток или поступило исполнение")

    def validate(self, dex, source, hedge):
        for i, state in enumerate((source, hedge)):
            fresh(state.time, now_ms(), max(self.after[dex][i], self.last[dex][i]))
        if abs(source.time - hedge.time) > 2000:
            raise StaleSnapshot("Слишком большая разница во времени между счетами")

    def reject(self, order, message):
        coin = order.coin
        count = self.failures.get(coin, 0) + 1
        self.failures[coin] = count
        # Only an explicit no-match rejection is eligible for rapid resubmission.
        no_match = message.startswith("Order could not immediately match against any resting orders")
        delay = min(2 ** min(count, 5), 30)
        rapid = no_match and count <= 2
        if rapid:
            delay = (0.15, 0.35)[count - 1]
            self.expedite(dex_of(coin), delay)
        self.next_try[coin] = (order.change, time.monotonic() + delay, rapid)
        self.report(coin, f"ХЕДЖ НЕПОЛНЫЙ · отказ биржи · {message}", True)

    def confirm(self, coin, hedge, stamp):
        pending = self.pending[coin]
        track = self.tracks[coin]
        if pending.filled is None:
            # A timeout is not a rejection. Never create another order blindly.
            if stamp < max(pending.expires + 1000, pending.retry_status_at):
                return
            try:
                response = self.api.status(pending.cloid)
            except Exception as exc:
                pending.status_errors += 1
                if pending.status_errors < 3:
                    pending.retry_status_at = stamp + 1000 * pending.status_errors
                    log.warning("%s · нет ответа на проверку ID (%s), повторю только проверку",
                                coin, type(exc).__name__)
                    return
                response = None
            try:
                pending.resolve(response)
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
        elif pending.filled:
            self.expedite(dex_of(coin), 0.12)

    def priced_order(self, coin, source, hedge, position):
        # Quote last. A fill arriving during the book request invalidates older states.
        dex = dex_of(coin)
        before = self.revision(dex)
        book = self.api.quote(coin)
        self.guard_read(dex, before)
        self.validate(dex, source, hedge)
        now = now_ms()
        fresh(book.time, now)
        if now - book.time > 1500:
            raise StaleSnapshot(f"Стакан {coin} старше 1,5 с")
        return plan(coin, self.api.markets[coin], source.get(coin), position, book,
                    self.tracks[coin].overlay, buffer_bps=self.cfg.ioc_buffer_bps)

    def prepare_action(self, coin, source, hedge, *, trade=False, paper_position=None):
        """Recheck positions and settings before trading or updating margin alone."""
        s, h = source.get(coin), hedge.get(coin)
        if not self.live and paper_position is not None:
            h = paper_position
        dex = dex_of(coin)
        track = self.tracks[coin]
        outside = track.outside
        # Margin settings apply to the whole contract, including the initial lot.
        cross = self.cfg.margin_mode == "cross"
        if cross and not trade:
            return None
        # Cross is an entry rule only. Never update settings on an open B lot.
        reducing = trade and adjustment(s.size, h.size, track.overlay) * h.size < 0
        sync = (not h.size if cross else not outside) and not reducing
        if self.unresolved and ((trade and not reducing) or (sync and s.leverage != h.leverage)):
            raise Unsafe("Неясен результат ордера по " + ", ".join(sorted(self.unresolved))
                         + ". До ручной сверки увеличение и смена плеча отключены")
        if outside and not trade:
            return None
        if sync and not cross:
            self.margins.check_target(coin, s.leverage)
        if not self.live:
            order = self.priced_order(coin, source, hedge, h) if trade else None
            if sync:
                target = s.leverage
                if cross:
                    setting = h.leverage or self.margins.display_setting(self.cfg.hedge, coin, h)
                    target = self.margins.cross_target(coin, setting)
                self.margins.align(coin, target, None)
            return order
        if not trade and s.leverage == h.leverage:
            self.margins.align(coin, s.leverage, h.leverage)
            return None

        # Flat B has no assetPositions entry. Use a fresh reading, never the
        # display cache. Then verify both sizes, source settings and open orders.
        actual = None
        before = self.revision(dex)
        try:
            if hasattr(self.api, "trade_check"):
                frames, actual = self.api.trade_check(coin, sync and not h.size)
            else:
                if sync and not h.size:
                    actual = self.api.read_leverage(self.cfg.hedge, coin)
                frames = self.api.recheck(coin)
        except Unsafe:
            raise
        except Exception as exc:
            raise Unsafe(f"Не удалось сверить позиции и настройки B ({type(exc).__name__})") from None
        self.guard_read(dex, before)
        new_s, new_h = self.ledger.combine(dex, frames, preview=True, after=self.after[dex][0])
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
        order = self.priced_order(coin, new_s, new_h, b) if trade else None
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
        if not self.group:
            source, hedge = self.ledger.combine(dex, (source, hedge), after=self.after[dex][0])
        self.last[dex] = source.time, hedge.time
        # Settle every B response in this frame before computing any new order.
        # Otherwise an earlier ticker can wait for a later one already confirmed.
        for coin in tuple(self.pending):
            if dex_of(coin) == dex:
                self.confirm(coin, hedge.get(coin), hedge.time)
        if not self.pending:
            for blocked in self.deferred - {dex}:
                self.expedite(blocked)
            self.deferred.clear()
        just_managed = tuple(self.margins.virtual)
        coins = (source.positions.keys() | self.tracks.keys()) & self.api.markets.keys()
        for coin in sorted(c for c in coins if dex_of(c) == dex):
            track = self.tracks.setdefault(coin, Track.at_start(ZERO))
            s, h = source.get(coin), hedge.get(coin)
            if not self.group:
                track.old_source = self.ledger.excluded.get((self.cfg.source, coin), ZERO)
            if coin in self.pending:
                continue
            if coin in self.recovery.blocked:
                self.report(coin, "Жду историю A после обрыва WS · расчёт хеджа отложен", True)
                continue
            if not self.live:
                if h.size:
                    self.margins.virtual.setdefault(coin, h.leverage)
                mark = s.mark or h.mark or self.values.get(coin, ZERO)
                virtual = h.size + track.overlay
                h = Position(virtual, abs(virtual) * mark, self.margins.virtual.get(coin, h.leverage))
            self.mirror.reconcile_fill(coin, track, h.size)
            if not track.observe(h.size):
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
                        self.prepare_action(coin, source, hedge, paper_position=h)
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
                previous, until, rapid = self.next_try[coin]
                change = adjustment(s.size, h.size, track.overlay)
                remaining = until - time.monotonic()
                if previous == change and remaining > 0:
                    self.due[dex] = min(self.due[dex], until)
                    if rapid:
                        self.expedite(dex, remaining)
                    continue
                if previous != change:
                    self.failures.pop(coin, None)
            status = f"Pump {fmt(s.size)} · хедж {fmt(h.size)} · дельта {fmt(delta)}"
            if outside:
                status = (f"A {fmt(s.size)} · B {fmt(h.size)} · хедж бота {fmt(track.overlay)} · "
                          f"изменение {fmt(-delta)} · дельта {fmt(delta)}")
            increasing = adjustment(s.size, h.size, track.overlay) * h.size >= 0
            if increasing and self.pending:
                self.deferred.add(dex)
                self.report(coin, status + " · жду подтверждения предыдущей заявки", True)
                continue
            try:
                self.guard_read(dex, self.revision(dex))
                self.validate(dex, source, hedge)
                order = self.prepare_action(coin, source, hedge, trade=True, paper_position=h)
            except StaleSnapshot as error:
                self.wait_for_data(dex, error)
                continue
            except Unsafe as error:
                self.report(coin, f"{status} · ХЕДЖ НЕПОЛНЫЙ · {error}", True)
                continue
            self.report(coin, status)
            self.submit(order)
            self.due[dex] = 0

        # Print the result of this cycle alongside the two actual accounts.
        self.display_settings(dex, source, hedge, just_managed)

    def wait_for_data(self, dex, error):
        if dex not in self.waiting:
            self.waiting[dex] = time.monotonic()
            log.warning("Жду свежие данные · %s · %s", dex or "core", error)
            self.expedite(dex, 0.15)
        self.due[dex] = 0
        self.stale.add(dex)

    def stream_gap(self, due, error):
        now = time.monotonic()
        if self.stream_wait is None:
            self.stream_wait = now
        if not self.stream_warned and now - self.stream_wait >= 5:
            self.stream_warned = True
            log.warning("Жду WebSocket · %s · проверяю доступность REST", error)
        for dex in due:
            self.due[dex] = 0
        self.drain()
        # Only one fallback venue at a time, even with hundreds of builder DEXs.
        if self.fast or not self.api.fast_available() or now - max(self.last_fallback.values(), default=-10) < 1:
            return
        active = {dex_of(c) for c, t in self.tracks.items() if t.overlay or c in self.pending}
        candidates = [d for d in due if now - self.last_fallback.get(d, -10) >=
                      (2 if not d or d in active else 8)]
        if candidates:
            dex = min(candidates, key=lambda d: (d not in active, bool(d), self.last_fallback.get(d, -10)))
            self.last_fallback[dex] = now
            self.expedite(dex)

    def poll(self, due, *, urgent=False):
        epoch = getattr(self.api, "epoch", 0)
        if urgent:
            pairs = self.api.rest_pairs(due)
        elif isinstance(self.api, Gateway) and self.api.streams:
            try:
                pairs = self.api.pairs(due, timeout=0)
            except StaleSnapshot as exc:
                self.stream_gap(due, exc)
                return
            if self.stream_warned:
                log.info("WebSocket восстановлен · ожидание %.2f с", time.monotonic() - self.stream_wait)
            self.stream_wait = None
            self.stream_warned = False
        else:
            pairs = self.api.pairs(due)
        self.drain()
        if epoch != getattr(self.api, "epoch", 0):
            for dex in due:
                self.due[dex] = 0
            return
        self.stale.clear()
        checked = {}
        for dex, frames in pairs.items():
            try:
                if dex in self.resync and not urgent:
                    if any(frame.positions for frame in frames) or any(dex_of(c) == dex for c in self.tracks):
                        if not hasattr(self.api, "fast_available") or self.api.fast_available():
                            self.expedite(dex)
                            continue
                if self.recovery.windows:
                    self.ledger.validate_frames(dex, frames, self.after[dex][0])
                    fresh(frames[-1].time, now_ms(), max(self.after[dex][1], self.last[dex][1]))
                    self.recovery.reconcile(self.ledger, dex, frames, epoch, urgent)
                if self.group:
                    if not frames:
                        raise StaleSnapshot("Нет снимков счетов")
                    fresh(frames[-1].time, now_ms(), max(self.after[dex][1], self.last[dex][1]))
                    source, hedge = self.group.combine(dex, frames, after=self.after[dex][0])
                else:
                    source, hedge = frames
                self.update(dex, source, hedge)
                if urgent and epoch == getattr(self.api, "epoch", 0):
                    self.resync.discard(dex)
                    self.stream_epoch[dex] = epoch
                if dex not in self.stale:
                    checked[dex] = source, hedge
                    began = self.waiting.pop(dex, None)
                    if began is not None:
                        log.info("%s · свежие данные получены · ожидание %.2f с",
                                 dex or "core", time.monotonic() - began)
            except StaleSnapshot as exc:
                self.wait_for_data(dex, exc)
        if not self.group:
            self.mirror.poll(self, checked)

    def dispatch_fills(self):
        """Only the serial engine sends. A REST reconciliation is already queued."""
        pending = sorted(self.ledger.pending)
        self.ledger.pending.clear()
        for dex, coin in pending:
            if (dex in self.resync or dex in self.ledger.invalid or coin in self.recovery.blocked
                    or self.pending or self.unresolved
                    or self.cfg.margin_mode != "cross" or coin in self.next_try
                    or coin in self.margins._requests or not hasattr(self.api, "ws_inputs")
                    or any(k[0] == coin for k in self.mirror.orders)):
                continue
            try:
                self.direct_order(dex, coin)
            except Unsafe as exc:
                log.debug("%s · нужна обычная сверка · %s", coin, exc)

    def direct_order(self, dex, coin):
        source, hedge = self.ledger.project(dex, coin, self.after[dex][0])
        fresh(hedge.time, now_ms(), self.after[dex][1])
        track = self.tracks.setdefault(coin, Track.at_start(ZERO))
        s, h = source.get(coin), hedge.get(coin)
        if track.paused or self.mirror.blocked(coin, s.size, track.overlay):
            return
        if not self.live:
            virtual = h.size + track.overlay
            h = Position(virtual, abs(virtual) * (s.mark or h.mark),
                         self.margins.virtual.get(coin, h.leverage))
        if track.overlay and h.size != track.expected:
            return
        if s.size + track.overlay == ZERO:
            return
        if not track.overlay:
            track.expected = h.size
        if track.outside:
            self.api.outside_positions[coin] = (track.outside, hedge.time)
        else:
            self.api.outside_positions.pop(coin, None)
        epoch = self.stream_epoch[dex]
        change = adjustment(s.size, h.size, track.overlay)
        book, setting = self.api.ws_inputs(coin, epoch, not h.size, change)
        if not h.size:
            target = self.margins.cross_target(coin, setting)
            if self.live and setting != target:
                return  # Only the reconciled path may change margin mode.
        order = plan(coin, self.api.markets[coin], s, h, book, track.overlay,
                     buffer_bps=self.cfg.ioc_buffer_bps)
        if self.api.streams is not None:
            self.ledger.check_latest(dex, coin, self.api.streams.latest(dex))
        if not self.api.events.empty() or self.api.epoch != epoch or not self.api.connected:
            return
        if not self.live and not h.size:
            self.margins.virtual[coin] = target
        log.info("%s · WS · новые A %s · хедж бота %s · изменение %s",
                 coin, fmt(s.size), fmt(track.overlay), fmt(order.change))
        self.submit(order)
        self.ledger.invalidate(dex)

    def fast_due(self, now, last_poll):
        if not self.fast:
            return []
        if hasattr(self.api, "fast_available") and not self.api.fast_available():
            # Keep ordinary polling and all safety checks, drop only extra reads.
            self.fast.clear()
            return []
        dex = min(self.fast, key=lambda d: max(self.fast[d], last_poll.get(d, -1) + 0.1))
        if now < max(self.fast[dex], last_poll.get(dex, -1) + 0.1):
            return []
        del self.fast[dex]
        return [dex]

    def run(self):
        self.api.listen()
        self.start()
        last_ok = time.monotonic()
        last_poll = {}
        while True:
            try:
                self.drain()
                self.dispatch_fills()
                if self.recovery.windows:
                    for dex in self.recovery.ready():
                        self.expedite(dex)
                now = time.monotonic()
                due = self.fast_due(now, last_poll)
                urgent = bool(due)
                if not urgent:
                    due = [d for d in self.due if d not in self.fast and self.due[d] <= now
                           and now - last_poll.get(d, -1) >= 0.5]
                    if not self.group:
                        self.mirror.include_due(self, due, now, last_poll)
                if not due:
                    try:
                        self.notification(self.api.events.get(timeout=0.02 if self.fast else 0.2))
                    except Empty:
                        pass
                    continue
                for dex in due:
                    active = any(dex_of(c) == dex and (t.overlay or c in self.pending)
                                 for c, t in self.tracks.items())
                    self.due[dex] = now + (2 if active or not dex else 8)
                    last_poll[dex] = now
                self.poll(due, urgent=urgent)
                if now - last_ok >= 60 and self.stream_wait is None:
                    log.info("Сверка работает · на паузе %s · ожидают подтверждения %s · ждут историю %s",
                             sum(bool(t.paused) for t in self.tracks.values()), len(self.pending),
                             len(self.recovery.blocked))
                    last_ok = now
            except Exception as error:
                detail = str(error) if isinstance(error, Unsafe) else type(error).__name__
                log.warning("Сверка прервана · %s · повтор через 2 с. Проверь открытые позиции", detail)
                time.sleep(2)
                for dex in self.due:
                    self.due[dex] = 0
