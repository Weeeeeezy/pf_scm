"""Mirror only reduce-only exits belonging to a managed position in this run."""

import logging
import secrets
import time
from dataclasses import dataclass
from decimal import Decimal

from .hyper import dex_of, fresh, now_ms
from .logic import ZERO, Unsafe, fmt, number

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Trigger:
    kind: str
    price: Decimal
    size: Decimal
    buy: bool

    def __str__(self):
        return f"{self.kind.upper()} {fmt(self.size)} @ {fmt(self.price)}"


@dataclass
class Copy:
    spec: Trigger
    cloid: str
    oid: int | None = None


def desired(rows, coin, source, hedge):
    if source * hedge >= 0:
        return {}
    result = {}
    for row in rows:
        if row["coin"] != coin or not row.get("isTrigger"):
            continue
        if row.get("side") != ("A" if source > 0 else "B"):
            continue
        position = row.get("isPositionTpsl") is True
        if not position and row.get("reduceOnly") is not True:
            continue
        kind = {"Stop Market": "tp", "Stop Limit": "tp",
                "Take Profit Market": "sl", "Take Profit Limit": "sl"}.get(row.get("orderType"))
        if not kind:
            raise Unsafe("Неизвестный тип защитной заявки A")
        oid, price = row["oid"], number(row["triggerPx"])
        size = abs(source) if position else number(row["sz"])
        if type(oid) is not int or oid in result or price <= 0 or size <= 0:
            raise Unsafe("Некорректная защитная заявка A")
        result[oid] = Trigger(kind, price, min(size, abs(hedge), abs(source)), hedge < 0)
    return result


class Rejected(Unsafe):
    pass


def reply_status(result):
    if result.get("status") == "err":
        raise Rejected(str(result.get("response"))[:160])
    if result.get("status") != "ok":
        raise Unsafe("Неизвестный ответ биржи")
    status, = result["response"]["data"]["statuses"]
    if isinstance(status, dict) and "error" in status:
        raise Rejected(str(status["error"])[:160])
    return status


class Mirror:
    def __init__(self, api, live):
        self.api = api
        self.live = live
        self.orders = {}  # (coin, source oid) -> this session's copy
        self.fired = set()
        self.credits = {}
        self.hold = {}
        self.last = {}
        self.next_poll = 0

    def _forget(self, key):
        copy = self.orders.pop(key)
        if self.live:
            self.api.mirror_ids.discard((key[0], copy.oid))

    def _confirm(self, key):
        coin, _ = key
        copy = self.orders[key]
        result = self.api.status(copy.cloid)
        if result.get("status") != "order":
            raise Unsafe(f"Не подтверждён статус {copy.cloid}. Проверь B, повтор отключён")
        details = result["order"]
        info, status = details["order"], details["status"]
        oid = info["oid"]
        if (info["coin"] != coin or info.get("cloid") != copy.cloid
                or type(oid) is not int or copy.oid not in (None, oid)):
            raise Unsafe("Идентификаторы зеркала не совпали")
        if status in ("triggered", "filled"):
            self.fired.add(key)
            now = time.monotonic()
            size, until = self.credits.get(coin, (0, 0))
            self.credits[coin] = (copy.spec.size + (size if until > now else 0), now + 8)
            self._forget(key)
            log.warning("%s · сработало зеркало B · %s", coin, copy.spec)
            return True
        if status in ("canceled", "rejected") or status.endswith(("Canceled", "Rejected")):
            self._forget(key)
            return False
        if status != "open" or info.get("reduceOnly") is not True or info.get("isTrigger") is not True:
            raise Unsafe("Не подтверждён активный защитный ордер B")
        copy.oid = oid
        self.api.mirror_ids.add((coin, oid))
        return False

    def reconcile_fill(self, coin, track, hedge):
        # Never adopt unrelated manual changes. If B triggers first, prevent
        # the normal delta loop from immediately reopening the closed size.
        if not self.live or track.paused or not track.mirror_size:
            return
        if abs(hedge) >= abs(track.expected) or hedge * track.expected < 0:
            return
        keys = [k for k in self.orders if k[0] == coin]
        try:
            for key in keys:
                self._confirm(key)
        except Exception:
            log.warning("%s · не удалось проверить исполнение зеркала", coin)
        size, until = self.credits.pop(coin, (0, 0))
        if time.monotonic() <= until and abs(track.expected - hedge) <= min(size, abs(track.mirror_size)):
            self.hold[coin] = track.overlay
            track.record_fill(hedge - track.expected)

    def blocked(self, coin, source, hedge):
        old = self.hold.get(coin)
        if old is None:
            return False
        if source * old < 0 and abs(source) > abs(hedge):
            return True
        self.hold.pop(coin)
        return False

    def _cancel(self, key):
        copy = self.orders[key]
        if self.live:
            if copy.oid is None or reply_status(self.api.cancel_trigger(key[0], copy.oid)) != "success":
                raise Unsafe("Отмена зеркала не подтверждена")
        self._forget(key)
        log.info("%s · %s · снят %s", key[0], "B" if self.live else "B виртуально", copy.spec)

    def _place(self, key, spec):
        coin, source_id = key
        copy = Copy(spec, "0x" + secrets.token_hex(16))
        self.orders[key] = copy  # retain cloid even if the HTTP response is lost
        if self.live:
            result = self.api.place_trigger(coin, spec, copy.cloid)
            try:
                status = reply_status(result)
            except Rejected:
                self._forget(key)
                raise
            if isinstance(status, dict) and "resting" in status:
                oid = status["resting"]["oid"]
                if type(oid) is not int:
                    raise Unsafe("Некорректный ID триггера")
                copy.oid = oid
                self.api.mirror_ids.add((coin, oid))
            else:
                self._confirm(key)
                if key not in self.orders:
                    return
        log.info("%s · A #%s → %s · %s · reduceOnly", coin, source_id,
                 "B" if self.live else "B виртуально", spec)

    def sync(self, coin, source, hedge, rows, outside=ZERO):
        wanted = desired(rows, coin, source, hedge)
        for key in list(self.orders):
            if key[0] != coin:
                continue
            if self.live:
                self._confirm(key)
            if key in self.orders and wanted.get(key[1]) != self.orders[key].spec:
                self._cancel(key)
        self.fired = {k for k in self.fired if k[0] != coin or k[1] in wanted}
        if not hedge:
            self.credits.pop(coin, None)
        for oid, spec in wanted.items():
            key = coin, oid
            if key in self.orders or key in self.fired:
                continue
            if self.live:
                a, b = self.api.recheck(coin)
                fresh(a.time, now_ms())
                fresh(b.time, now_ms())
                if (a.get(coin).size != source or b.get(coin).size != outside + hedge
                        or abs(a.time - b.time) > 2000):
                    raise Unsafe("Размер позиции изменился, повторю сверку")
            try:
                self._place(key, spec)
            except Rejected as error:
                # A venue rejection for one leg must not suppress the other.
                log.warning("%s · B отклонил %s · %s", coin, spec, error)

    def include_due(self, engine, due, now, last_poll):
        # Staggered DEX polls must not starve a less active market of TP/SL checks.
        if now < self.next_poll:
            return
        active = {dex_of(c) for c, t in engine.tracks.items()
                  if t.mirror_size and not t.paused and c not in engine.pending}
        if active:
            dex = min(active, key=lambda d: self.last.get(d, -1))
            if dex not in due and now - last_poll.get(dex, -1) >= 0.5:
                due.append(dex)

    def poll(self, engine, pairs):
        now = time.monotonic()
        closing = {k[0] for k in self.orders if not engine.tracks[k[0]].mirror_size}
        if now < self.next_poll and not closing:
            return
        # One frontendOpenOrders read for all managed contracts on one DEX.
        groups = {}
        tracked = {k[0] for k in self.orders} | {k[0] for k in self.fired}
        for coin, track in engine.tracks.items():
            dex = dex_of(coin)
            if (dex not in pairs or track.paused or track.old_source
                    or coin in engine.pending or not (track.mirror_size or coin in tracked)):
                continue
            groups.setdefault(dex, []).append(coin)
        if not groups:
            return
        dex = min(groups, key=lambda d: (not closing.intersection(groups[d]), self.last.get(d, -1)))
        self.next_poll = now + 3
        self.last[dex] = now
        a, b = pairs[dex]
        try:
            rows = self.api.source_triggers(dex) if any(engine.tracks[c].mirror_size for c in groups[dex]) else []
        except Exception as error:
            log.warning("TP/SL · недоступны заявки A (%s), зеркала сохранены", type(error).__name__)
            return
        for coin in groups[dex]:
            try:
                engine.validate(dex, a, b)
                track = engine.tracks[coin]
                if self.live and track.expected != b.get(coin).size:
                    continue
                self.sync(coin, a.get(coin).size, track.mirror_size, rows, track.outside)
            except Exception as error:
                msg = str(error) if isinstance(error, Unsafe) else type(error).__name__
                log.warning("%s · проверь TP/SL на B · %s", coin, msg)
