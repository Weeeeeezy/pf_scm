"""Hyperliquid transport. Only the hedge account gets an Exchange client."""

import json
import logging
import ssl
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from queue import Queue

import certifi
from eth_account import Account
from hyperliquid.api import API
from hyperliquid.exchange import Exchange
from hyperliquid.utils.constants import MAINNET_API_URL, TESTNET_API_URL
from hyperliquid.utils.signing import float_to_wire
from hyperliquid.utils.types import Cloid
from websockets.sync.client import connect

from .config import Config, address
from .logic import Book, Leverage, Order, Position, Snapshot, Unsafe, limit_price, number

log = logging.getLogger(__name__)


def now_ms():
    return time.time_ns() // 1_000_000


def dex_of(coin):
    return coin.partition(":")[0] if ":" in coin else ""


class StaleSnapshot(Unsafe):
    pass


def fresh(stamp: int, now: int, after: int = 0):
    if type(stamp) is not int:
        raise StaleSnapshot("В снимке нет времени биржи")
    if stamp < after:
        raise StaleSnapshot(f"Снимок отстаёт от последнего события на {after - stamp} мс")
    if now - stamp > 5000:
        raise StaleSnapshot(f"Снимок устарел · возраст {now - stamp} мс при лимите 5000 мс")
    if stamp - now > 1000:
        raise StaleSnapshot(f"Снимок опережает часы компьютера на {stamp - now} мс")


def parse_leverage(raw):
    # Malformed metadata must never turn a real position into a flat account
    # or prevent a reduce-only exit. Never guess a mode or multiple.
    if isinstance(raw, dict):
        try:
            return Leverage(raw.get("type"), raw.get("value"))
        except Unsafe:
            pass
    return None


def parse_state(data, dex):
    if (not isinstance(data, dict) or not isinstance(data.get("assetPositions"), list)
            or type(data.get("time")) is not int or not isinstance(data.get("marginSummary"), dict)):
        raise Unsafe("Неполное состояние счёта")
    positions = {}
    for row in data["assetPositions"]:
        p = row["position"]
        coin = p["coin"]
        if row["type"] != "oneWay" or not coin or dex_of(coin) != dex or coin in positions:
            raise Unsafe("Неожиданный контракт или тип позиции")
        size, value = number(p["szi"]), number(p["positionValue"])
        if value < 0 or bool(size) != bool(value):
            raise Unsafe("Несогласованный размер или номинал позиции")
        if size:
            positions[coin] = Position(size, value, parse_leverage(p.get("leverage")))
    return Snapshot(data["time"], positions)


def parse_book(data, coin):
    levels = data.get("levels") if isinstance(data, dict) else None
    if (not isinstance(levels, list) or len(levels) != 2 or data.get("coin") != coin
            or not all(isinstance(side, list) and side for side in levels)):
        raise Unsafe(f"{coin} · нет двустороннего стакана")

    def read_side(rows, descending):
        result = []
        for row in rows:
            if not isinstance(row, dict):
                raise Unsafe(f"{coin} · неверный уровень стакана")
            price, size = number(row.get("px")), number(row.get("sz"))
            if price <= 0 or size <= 0:
                raise Unsafe(f"{coin} · неверная цена или объём стакана")
            if result:
                previous = result[-1][0]
                if (descending and price >= previous) or (not descending and price <= previous):
                    raise Unsafe(f"{coin} · неверный порядок уровней стакана")
            result.append((price, size))
        return tuple(result)

    bids = read_side(levels[0], descending=True)
    asks = read_side(levels[1], descending=False)
    if bids[0][0] >= asks[0][0]:
        raise Unsafe(f"{coin} · пересечённый стакан")
    return Book(data.get("time"), bids[0][0], asks[0][0], bids, asks)


def account_owner(role, user):
    if role["role"] == "user":
        return user
    if role["role"] == "subAccount":
        return address(role["data"]["master"])
    raise Unsafe(f"Проверь адрес счёта {user[:8]}… и сеть. Нужен действующий аккаунт или субаккаунт")


def signing_route(user, role, agent_role):
    owner = account_owner(role, user)
    if agent_role.get("role") != "agent" or address(agent_role["data"]["user"]) != owner:
        raise Unsafe("Нужен API-кошелёк, одобренный владельцем второго счёта")
    return owner, user if role["role"] == "subAccount" else None


def read_markets(metas, allowed):
    result = {}
    for meta in metas:
        for coin in meta["universe"]:
            name = coin["name"]
            if coin.get("isDelisted") or (allowed and name not in allowed):
                continue
            decimals = coin["szDecimals"]
            if type(decimals) is not int or not 0 <= decimals <= 6 or name in result:
                raise Unsafe(f"Проверь спецификацию рынка {name}")
            result[name] = decimals
    missing = set(allowed) - result.keys()
    if missing or not result:
        raise Unsafe("Не найден активный рынок Hyperliquid. Проверь список " + " ".join(sorted(missing)))
    return result


def as_sdk_float(value: Decimal):
    result = float(value)
    if Decimal(float_to_wire(result)) != value:
        raise Unsafe("Потеря точности при передаче в SDK")
    return result


class AccountStreams:
    """Collect complete account frames from one connection."""

    def __init__(self, config, dexes):
        self.users = (*config.sources, config.hedge)
        self.dexes = tuple(dexes)
        self.frames = {}
        self.changed = threading.Condition()

    def clear(self):
        with self.changed:
            self.frames.clear()
            self.changed.notify_all()

    def receive(self, data):
        user = address(data["user"])
        if user not in self.users:
            raise Unsafe("Поток вернул неизвестный адрес")
        rows = data["clearinghouseStates"]
        states = dict(rows)
        if len(states) != len(rows) or not states.keys() >= set(self.dexes):
            raise Unsafe("Неполный или дублированный список площадок в потоке")
        # Never turn a missing, stale or invalid entry into a zero position.
        frame = {dex: parse_state(states[dex], dex) for dex in self.dexes}
        now = now_ms()
        for state in frame.values():
            fresh(state.time, now)
        with self.changed:
            previous = self.frames.get(user)
            if previous and any(frame[d].time < previous[d].time for d in self.dexes):
                raise StaleSnapshot("Поток вернул более ранний снимок")
            self.frames[user] = frame
            self.changed.notify_all()

    def latest(self, dex):
        # Do not wait for the next frame on the direct path.
        with self.changed:
            if len(self.frames) != len(self.users):
                raise StaleSnapshot("Неполные снимки счетов")
            return tuple(self.frames[user][dex] for user in self.users)

    def pairs(self, dexes, timeout=12):
        deadline = time.monotonic() + timeout
        reason = "нет полных снимков всех счетов"
        with self.changed:
            while True:
                if len(self.frames) == len(self.users):
                    frames = [self.frames[u] for u in self.users]
                    now = now_ms()
                    try:
                        for d in dexes:
                            stamps = [frame[d].time for frame in frames]
                            for stamp in stamps:
                                fresh(stamp, now)
                            if max(stamps) - min(stamps) > 2000:
                                raise StaleSnapshot("Разница времени снимков A и B больше 2 секунд")
                    except StaleSnapshot as exc:
                        reason = str(exc)
                    else:
                        return {d: tuple(frame[d] for frame in frames) for d in dexes}
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise StaleSnapshot(f"Нет свежих данных WebSocket · {reason}. Проверь подключение")
                self.changed.wait(remaining)


class Gateway:
    def __init__(self, config: Config):
        self.config = config
        self.url = MAINNET_API_URL if config.network == "mainnet" else TESTNET_API_URL
        self.local = threading.local()
        self.pool = ThreadPoolExecutor(max_workers=max(8, len(config.sources) + 3))
        # Lazy workers, separate from quotes, order checks and fresh account reads.
        self.history_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="fills")
        self.usage = deque()
        self.usage_lock = threading.Lock()
        self.exchange = None
        self.mirror_ids = set()
        self.outside_positions = {}
        self.stop = threading.Event()
        self.events = Queue()
        self.thread = None
        self.market_thread = None
        self.epoch = 0
        self.connected = False
        self.connected_at = 0
        self.cache_lock = threading.Lock()
        self.cache = {}
        self.hot = ()
        self.streams = None

    def close(self):
        self.stop.set()
        self.history_pool.shutdown(wait=False, cancel_futures=True)
        self.pool.shutdown(wait=True, cancel_futures=True)
        if self.thread:
            self.thread.join(timeout=1.5)
        if self.market_thread:
            self.market_thread.join(timeout=1.5)

    def recent_weight(self, cost=0):
        # Estimate this process's consumption. Other clients on the IP are invisible.
        with self.usage_lock:
            now = time.monotonic()
            while self.usage and self.usage[0][0] <= now - 60:
                self.usage.popleft()
            if cost:
                self.usage.append((now, cost))
            return sum(w for _, w in self.usage)

    def fast_available(self):
        return self.recent_weight() < 1000

    def history_page(self, user, start, end):
        if user not in self.config.sources:
            raise Unsafe("История доступна только для настроенных источников A")
        if self.stop.is_set() or self.recent_weight() >= 850:
            raise Unsafe("Оставляю запас запросов для торговли")
        rows = self.info("userFillsByTime", user=user, startTime=start, endTime=end,
                         aggregateByTime=False)
        if not isinstance(rows, list):
            raise Unsafe("В ответе нет списка исполнений")
        self.recent_weight((len(rows) + 19) // 20)
        return rows

    def info(self, query_type, **kwargs):
        cheap = {"l2Book", "allMids", "clearinghouseState", "orderStatus"}
        self.recent_weight(2 if query_type in cheap else 60 if query_type == "userRole" else 20)
        if not hasattr(self.local, "api"):
            self.local.api = API(self.url, timeout=4)
        return self.local.api.post("/info", {"type": query_type, **kwargs})

    def check_account(self, user, field):
        role = self.info("userRole", user=user)
        prefix = f"{field} · {self.config.network} · {user[:8]}…"
        kind = role.get("role") if isinstance(role, dict) else None
        if kind == "missing":
            raise Unsafe(f"{prefix} · Hyperliquid не нашёл счёт (missing). "
                         "Сверь адрес торгового счёта и сеть, проверь активацию")
        if kind == "agent":
            raise Unsafe(f"{prefix} · указан API-агент. Нужен адрес торгового счёта")
        if kind not in ("user", "subAccount"):
            raise Unsafe(f"{prefix} · не подтверждён пользователь или субаккаунт")
        account_owner(role, user)
        return role

    def prepare(self):
        cfg = self.config
        for i, user in enumerate(cfg.sources, 1):
            self.check_account(user, f"A{i} · SOURCE_ADDRESS" if cfg.additional_sources else "A · SOURCE_ADDRESS")
        self.hedge_role = self.check_account(cfg.hedge, "B · HEDGE_ADDRESS")
        metas = self.info("allPerpMetas")
        self.markets = read_markets(metas, cfg.coins)
        self.dexes = sorted({dex_of(c) for c in self.markets})
        # Keep subscription traffic bounded when COINS selects hundreds of markets.
        selected = cfg.coins or ("BTC", "SOL", "ETH", "PUMP")
        self.hot = tuple(dict.fromkeys(c for c in selected if c in self.markets))[:32]
        self.base_meta = metas[0]
        self.metas = metas
        # Eight workers can read four DEX pairs in a single REST batch.
        if len(self.dexes) > 4 or cfg.additional_sources:
            self.streams = AccountStreams(cfg, self.dexes)
            log.info("Общие снимки A и B по WebSocket · площадок %d", len(self.dexes))
        self.contracts = {m["name"]: m for meta in metas for m in meta["universe"]
                          if m["name"] in self.markets and not m.get("isDelisted")}

    def authorize(self, key):
        try:
            signer = Account.from_key(key)
        except (ValueError, TypeError):
            raise Unsafe("Неверный формат ключа API-кошелька") from None
        cfg = self.config
        if signer.address.lower() in (cfg.hedge, *cfg.sources):
            raise Unsafe("Основные ключи запрещены. Используй отдельный API-кошелёк")
        role = self.info("userRole", user=signer.address)
        owner, vault = signing_route(cfg.hedge, self.hedge_role, role)
        # Avoid one serial meta request per venue on a wide market list.
        exchange = Exchange(signer, self.url, meta=self.base_meta,
                            spot_meta={"tokens": [], "universe": []},
                            account_address=owner, vault_address=vault,
                            perp_dexs=None if self.streams else self.dexes, timeout=5)
        if self.streams:
            self.load_builder_markets(exchange.info)
        for coin, decimals in self.markets.items():
            asset = exchange.info.name_to_asset(coin)
            if exchange.info.asset_to_sz_decimals[asset] != decimals:
                raise Unsafe(f"{coin} · изменилась спецификация контракта")
        self.exchange = exchange

    def load_builder_markets(self, info):
        # Hyperliquid asset IDs use the full perpDexs index, including inactive
        # venues. Keep delisted slots in the original universe for the same reason.
        venues = self.info("perpDexs")
        if (len(venues) != len(self.metas) or venues[0] is not None
                or any(dex_of(m["name"]) for m in self.base_meta["universe"])):
            raise Unsafe("Изменился справочник площадок. Повтори запуск")
        needed = set(self.dexes) - {""}
        for index, entry in enumerate(venues[1:], 1):
            name = entry["name"]
            meta = self.metas[index]
            if (len(meta["universe"]) > 10000
                    or any(dex_of(m["name"]) != name for m in meta["universe"])):
                raise Unsafe("Справочники рынков не совпали. Повтори запуск")
            if name in needed:
                info.set_perp_meta(meta, 100000 + index * 10000)
                needed.remove(name)
        if needed:
            raise Unsafe("В справочнике отсутствует нужная площадка")

    def state(self, user, dex):
        return parse_state(self.info("clearinghouseState", user=user, dex=dex), dex)

    def pairs(self, dexes, *, timeout=12):
        # Allow complete startup frames, but never hold up the event loop later.
        if self.streams and (len(dexes) > 4 or self.config.additional_sources):
            self.listen()  # check mode also needs both complete frames
            return self.streams.pairs(dexes, timeout=timeout)
        return self.rest_pairs(dexes)

    def rest_pairs(self, dexes):
        jobs = {
            dex: tuple(self.pool.submit(self.state, user, dex)
                       for user in (*self.config.sources, self.config.hedge))
            for dex in dexes
        }
        return {dex: tuple(job.result() for job in batch) for dex, batch in jobs.items()}

    def read_leverage(self, user, coin):
        """Also works for a flat account, absent from assetPositions."""
        data = self.info("activeAssetData", user=user, coin=coin)
        if (not isinstance(data, dict) or data.get("coin") != coin
                or address(data.get("user")) != address(user)):
            raise Unsafe(f"{coin} · ответ с настройками относится к другому счёту или рынку")
        result = parse_leverage(data.get("leverage"))
        if result is None:
            raise Unsafe(f"{coin} · биржа не вернула плечо и режим маржи")
        return result

    def validate_leverage(self, coin, target: Leverage):
        meta = self.contracts.get(coin, {})
        maximum = meta.get("maxLeverage")
        if type(maximum) is not int or maximum < 1:
            raise Unsafe(f"{coin} · неизвестно допустимое плечо")
        if target.value > maximum:
            raise Unsafe(f"{coin} · плечо {target.value}× выше максимума {maximum}×")
        if target.mode == "cross" and (meta.get("onlyIsolated")
                                       or meta.get("marginMode") in ("strictIsolated", "noCross")):
            raise Unsafe(f"{coin} · биржа разрешает только Isolated")

    def set_leverage(self, coin, target: Leverage):
        if self.exchange is None:
            raise Unsafe("Изменение плеча отключено")
        self.validate_leverage(coin, target)
        # The SDK keeps expiresAfter from the previous action, even an old IOC.
        self.recent_weight(1)
        self.exchange.set_expires_after(now_ms() + 5000)
        result = self.exchange.update_leverage(target.value, coin, is_cross=target.mode == "cross")
        if isinstance(result, dict) and result.get("status") == "err":
            raise Unsafe(f"Биржа отклонила смену настроек B · {str(result.get('response'))[:180]}")
        if (not isinstance(result, dict) or result.get("status") != "ok"
                or not isinstance(result.get("response"), dict)
                or result["response"].get("type") != "default"):
            raise Unsafe("Биржа не подтвердила запрос на смену плеча B")

    def quote(self, coin):
        return parse_book(self.info("l2Book", coin=coin), coin)

    def outside_exit(self, coin, row):
        if coin not in self.outside_positions:
            return False
        base, stamp = self.outside_positions[coin]
        return (row.get("isTrigger") is True and row.get("reduceOnly") is True
                and row.get("isPositionTpsl") is False
                and row.get("side") == ("B" if base < 0 else "A")
                and row.get("orderType") in ("Take Profit Market", "Take Profit Limit",
                                            "Stop Market", "Stop Limit")
                and type(row.get("timestamp")) is int and 0 < row["timestamp"] <= stamp
                and 0 < number(row.get("sz")) <= abs(base))

    def trade_check(self, coin, read_setting):
        # Overlap the independent flat-account setting read with position and order checks.
        setting = self.pool.submit(self.read_leverage, self.config.hedge, coin) if read_setting else None
        frames = self.recheck(coin)
        return frames, setting.result() if setting else None

    def recheck(self, coin):
        # Re-read both positions and check open orders before any signed action.
        dex = dex_of(coin)
        query = "frontendOpenOrders" if coin in self.outside_positions else "openOrders"
        orders = self.pool.submit(self.info, query, user=self.config.hedge, dex=dex)
        pair = self.rest_pairs([dex])[dex]
        self.check_orders(coin, orders.result())
        return pair

    def check_orders(self, coin, rows):
        if not isinstance(rows, list):
            raise Unsafe("Не получен список заявок B")
        for row in rows:
            if (not isinstance(row, dict) or not isinstance(row.get("coin"), str)
                    or not row["coin"]):
                raise Unsafe("Неполные данные об активных заявках B")
            if (row["coin"] == coin and (coin, row.get("oid")) not in self.mirror_ids
                    and not self.outside_exit(coin, row)):
                raise Unsafe("Проверь активные заявки на втором счёте")

    def source_triggers(self, dex):
        rows = self.info("frontendOpenOrders", user=self.config.source, dex=dex)
        if not isinstance(rows, list) or any(
                not isinstance(row, dict) or not isinstance(row.get("coin"), str)
                or dex_of(row["coin"]) != dex or type(row.get("isTrigger")) is not bool
                or (row["isTrigger"] and (row.get("side") not in ("A", "B")
                    or type(row.get("reduceOnly")) is not bool))
                for row in rows):
            raise Unsafe("Неполный ответ со списком заявок A")
        return rows

    def place_trigger(self, coin, spec, cloid):
        if self.exchange is None:
            raise Unsafe("Отправка триггеров отключена")
        # Separate execution bound for a trigger-market order. Never round
        # or offset the actual trigger price supplied by the source account.
        bound = spec.price * Decimal("1.1" if spec.buy else "0.9")
        px = limit_price(bound, self.markets[coin], spec.buy)
        if px <= 0:
            raise Unsafe("Недопустимая цена исполнения триггера")
        trigger = {"triggerPx": as_sdk_float(spec.price), "isMarket": True, "tpsl": spec.kind}
        self.recent_weight(1)
        self.exchange.set_expires_after(now_ms() + 5000)
        return self.exchange.order(coin, spec.buy, as_sdk_float(spec.size), as_sdk_float(px),
                                   {"trigger": trigger}, reduce_only=True, cloid=Cloid.from_str(cloid))

    def cancel_trigger(self, coin, oid):
        if self.exchange is None or (coin, oid) not in self.mirror_ids:
            raise Unsafe("Нет подтверждённого ID зеркального ордера")
        self.recent_weight(1)
        self.exchange.set_expires_after(now_ms() + 5000)
        return self.exchange.cancel(coin, oid)

    def send(self, order: Order, cloid, expires):
        if not self.exchange:
            raise Unsafe("Отправка ордеров отключена")
        self.recent_weight(1)
        self.exchange.set_expires_after(expires)
        return self.exchange.order(
            order.coin, order.change > 0, as_sdk_float(abs(order.change)),
            as_sdk_float(order.price), {"limit": {"tif": "Ioc"}},
            reduce_only=order.reduce_only, cloid=Cloid.from_str(cloid),
        )

    def status(self, cloid):
        return self.info("orderStatus", user=self.config.hedge, oid=cloid)

    def market_frame(self, channel, data):
        if channel in ("l2Book", "bbo"):
            key = data["coin"]
            if channel == "bbo":
                bid, ask = data["bbo"]
                data = {"coin": key, "time": data["time"], "levels": [[bid], [ask]]}
            value = parse_book(data, key)
        elif channel in ("activeAssetData", "openOrders"):
            if address(data["user"]) != self.config.hedge:
                raise Unsafe("Чужой счёт B в подписке")
            if channel == "activeAssetData":
                key, value = data["coin"], parse_leverage(data["leverage"])
            else:
                key, value = data["dex"], data["orders"]
                if not isinstance(value, list) or any(
                        not isinstance(o, dict) or not o.get("coin") or dex_of(o["coin"]) != key
                        for o in value):
                    raise Unsafe("Неполный список ордеров B")
        else:
            return
        with self.cache_lock:
            self.cache[channel, key] = time.monotonic(), value

    def ws_inputs(self, coin, epoch, flat, change):
        if not self.connected or epoch != self.epoch:
            raise StaleSnapshot("Сессия WebSocket изменилась")
        with self.cache_lock:
            def get(channel, key, ttl):
                received, data = self.cache.get((channel, key), (0, None))
                if data is None or time.monotonic() - received > ttl:
                    raise StaleSnapshot(f"Нет свежих данных {channel}")
                return data
            now = now_ms()
            candidates = []
            for channel in ("l2Book", "bbo"):
                try:
                    view = get(channel, coin, 1.5)
                    fresh(view.time, now, now - 1500)
                    levels = view.asks if change > 0 else view.bids
                    if channel != "bbo" or levels[0][1] >= abs(change):
                        candidates.append(view)
                except StaleSnapshot:
                    continue
            if not candidates:
                raise StaleSnapshot("Нет подходящего свежего стакана")
            book = max(candidates, key=lambda view: view.time)
            self.check_orders(coin, get("openOrders", dex_of(coin), 5))
            setting = get("activeAssetData", coin, 5) if flat else None
            return book, setting

    def _market_feed(self):
        """Optional quote and B-state socket. Its failures never stop userFills."""
        url = self.url.replace("https://", "wss://") + "/ws"
        tls = ssl.create_default_context(cafile=certifi.where())
        user = self.config.hedge
        requests = [{"type": "openOrders", "user": user, "dex": d}
                    for d in sorted({dex_of(c) for c in self.hot})]
        for coin in self.hot:
            requests.extend([{"type": "l2Book", "coin": coin}, {"type": "bbo", "coin": coin},
                             {"type": "activeAssetData", "user": user, "coin": coin}])
        backoff = 2
        while not self.stop.is_set():
            try:
                with connect(url, ssl=tls, open_timeout=5, close_timeout=1,
                             ping_interval=20, ping_timeout=10) as ws:
                    for request in requests:
                        ws.send(json.dumps({"method": "subscribe", "subscription": request}))
                    since = time.monotonic()
                    while not self.stop.is_set():
                        try:
                            message = json.loads(ws.recv(timeout=1))
                        except TimeoutError:
                            continue
                        channel = message.get("channel")
                        if channel == "error":
                            raise Unsafe("Подписка отклонена")
                        try:
                            self.market_frame(channel, message.get("data"))
                        except (Unsafe, KeyError, TypeError, ValueError):
                            with self.cache_lock:
                                for key in list(self.cache):
                                    if key[0] == channel:
                                        del self.cache[key]
                        if time.monotonic() - since > 30:
                            backoff = 2
            except Exception as exc:
                if not self.stop.is_set():
                    log.warning("WS стакана и настроек B недоступен (%s) · запасной путь REST",
                                type(exc).__name__)
            finally:
                with self.cache_lock:
                    self.cache.clear()
            self.stop.wait(backoff)
            backoff = min(60, backoff * 2)

    def listen(self):
        if self.thread is not None and self.thread.is_alive():
            return
        if self.hot and (self.market_thread is None or not self.market_thread.is_alive()):
            self.market_thread = threading.Thread(target=self._market_feed, daemon=True)
            self.market_thread.start()
        self.thread = threading.Thread(target=self._listen, daemon=True)
        self.thread.start()

    def _listen(self):
        url = self.url.replace("https://", "wss://") + "/ws"
        tls = ssl.create_default_context(cafile=certifi.where())
        users = (*self.config.sources, self.config.hedge)
        backoff = 1
        while not self.stop.is_set():
            try:
                with connect(url, ssl=tls, open_timeout=5, close_timeout=1,
                             ping_interval=20, ping_timeout=10, max_size=8 << 20) as ws:
                    topics = ["userFills"]
                    if self.streams:
                        topics.append("allDexsClearinghouseState")
                    for topic in topics:
                        for user in users:
                            ws.send(json.dumps({"method": "subscribe", "subscription": {
                                "type": topic, "user": user}}))
                    last_ping = time.monotonic()
                    last_frame = dict.fromkeys(users, last_ping)
                    subscribed = set()
                    while not self.stop.is_set():
                        if self.streams and time.monotonic() - min(last_frame.values()) > 8:
                            raise Unsafe("Пропали снимки одного из счетов")
                        if time.monotonic() - last_ping >= 25:
                            ws.send('{"method":"ping"}')
                            last_ping = time.monotonic()
                        try:
                            msg = json.loads(ws.recv(timeout=1))
                        except TimeoutError:
                            continue
                        if msg.get("channel") == "subscriptionResponse":
                            topic = msg.get("data", {}).get("subscription", {})
                            if topic.get("type") == "userFills":
                                subscribed.add(topic["user"].lower())
                                if not self.connected and subscribed.issuperset(users):
                                    self.connected_at = now_ms()
                                    if self.epoch:
                                        self.epoch += 1
                                        self.events.put((None, [], True))
                                    self.connected = True
                            continue
                        if msg.get("channel") == "error":
                            raise Unsafe("WebSocket отклонил подписку")
                        if self.streams and msg.get("channel") == "allDexsClearinghouseState":
                            try:
                                self.streams.receive(msg["data"])
                            except StaleSnapshot:
                                # Discard just this frame. The per-user watchdog still
                                # requires a fresh replacement; keep processing fills.
                                continue
                            last_frame[msg["data"]["user"].lower()] = time.monotonic()
                            backoff = 1
                            continue
                        if msg.get("channel") != "userFills":
                            continue
                        data = msg["data"]
                        user = data["user"].lower()
                        if user in users:
                            backoff = 1
                            self.events.put((user, data["fills"], bool(data.get("isSnapshot"))))
            except Exception as error:
                self.connected = False
                self.epoch += 1
                self.events.put((None, [], True))
                if self.streams:
                    self.streams.clear()
                if not self.stop.is_set():
                    detail = str(error) if isinstance(error, Unsafe) else type(error).__name__
                    status = "Жду общие снимки" if self.streams else "Идёт сверка через REST"
                    log.warning("WebSocket · %s. %s, переподключение через %d с",
                                detail, status, backoff)
                    self.stop.wait(backoff)
                    backoff = min(backoff * 2, 30)
