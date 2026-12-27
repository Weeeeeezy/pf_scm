"""Account A is read-only. Live writes target B; paper changes stay in memory."""

import logging
import time

from .logic import Leverage, Unsafe, fmt

log = logging.getLogger(__name__)


class MarginSync:
    def __init__(self, api, live):
        self.api = api
        self.live = live
        self.virtual = {}
        self._display_cache = {}
        self._last_line = {}
        self._requests = {}

    def display_setting(self, user, coin, position):
        # Never use this cache for trading decisions. Open positions carry
        # current settings in clearinghouseState, even without a new fill.
        key = (user, coin)
        if position.size:
            self._display_cache.pop(key, None)
            return position.leverage
        now = time.monotonic()
        expiry, setting = self._display_cache.get(key, (0, None))
        if expiry <= now:
            try:
                setting = self.api.read_leverage(user, coin)
            except Exception as exc:
                log.warning("%s · не удалось прочитать настройки %s (%s)",
                            coin, "A" if user == self.api.config.source else "B", type(exc).__name__)
                setting = None
            self._display_cache[key] = (now + 20, setting)
        return setting

    def display(self, coin, source, hedge, virtual_size):
        if self.live:
            return
        a = ("сумма новых" if self.api.config.additional_sources else
             self.display_setting(self.api.config.source, coin, source))
        b = self.display_setting(self.api.config.hedge, coin, hedge)
        message = (f"A {fmt(source.size)} · {a or 'нет данных'}   |   "
                   f"B факт {fmt(hedge.size)} · {b or 'нет данных'}")
        if virtual_size or hedge.size:
            setting = self.virtual.get(coin, b) if virtual_size else "закрыто"
            message += f"   |   B виртуально {fmt(virtual_size)} · {setting}"
        if self._last_line.get(coin) != message:
            log.info("%s · %s", coin, message)
            self._last_line[coin] = message

    def forget_virtual(self, coin):
        self.virtual.pop(coin, None)

    def cross_target(self, coin, actual):
        if not isinstance(actual, Leverage):
            raise Unsafe("Неизвестно текущее плечо B")
        target = Leverage("cross", actual.value)
        self.check_target(coin, target)
        return target

    def check_target(self, coin, target):
        if target is None:
            raise Unsafe("Неизвестны плечо и режим A")
        self.api.validate_leverage(coin, target)

    def align(self, coin, target: Leverage, actual: Leverage | None):
        """Return true only on a matching read, never on a write acknowledgement."""
        if not self.live:
            self.virtual[coin] = target
            return True

        if actual is None:
            raise Unsafe("Неизвестны плечо и режим B")
        now = time.monotonic()
        previous, deadline = self._requests.get(coin, (None, 0))
        if actual == target and (previous in (None, target) or now >= deadline):
            if self._requests.pop(coin, None):
                log.info("%s · на B подтверждено %s", coin, target)
            return True
        if now < deadline:
            raise Unsafe(f"Ожидание сверки настроек · цель {target} · B {actual}")

        # Retain the guard on timeouts: the write might have reached the venue.
        self._requests[coin] = (target, now + 6)
        log.info("%s · цель %s · B %s → %s · запрос на биржу", coin, target, actual, target)
        try:
            self.api.set_leverage(coin, target)
        except Unsafe:
            self._requests[coin] = (target, time.monotonic() + 15)
            raise
        except Exception as exc:
            raise Unsafe(f"Нет ответа на изменение плеча B ({type(exc).__name__})") from None
        return False
