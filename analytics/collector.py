"""Public, read-only exchange data. REST supplies history and confirms streamed fills."""
import json
import logging
import ssl
import time
import urllib.error
import urllib.request

import certifi

log = logging.getLogger(__name__)


class PublicAPI:
    def __init__(self, cfg):
        self.url = "https://" + cfg.host + "/info"
        self.tls = ssl.create_default_context(cafile=certifi.where())

    def __call__(self, kind, **params):
        if kind not in {"userFillsByTime", "userFunding", "clearinghouseState", "historicalOrders", "activeAssetData"}:
            raise ValueError("Неизвестный тип запроса")
        data = json.dumps({"type": kind, **params}).encode()
        request = urllib.request.Request(self.url, data, {"Content-Type": "application/json"})
        for attempt in range(3):
            try:
                with urllib.request.urlopen(request, timeout=12, context=self.tls) as response:
                    return json.load(response)
            except urllib.error.HTTPError as exc:
                if exc.code not in (429, 500, 502, 503, 504) or attempt == 2:
                    raise
                time.sleep(5 * (2 ** attempt))
            except (urllib.error.URLError, TimeoutError):
                if attempt == 2:
                    raise
                time.sleep(2 ** attempt)


def event_id(kind, row):
    t = row["time"]
    if type(t) is not int or t <= 0:
        raise ValueError("Нет времени биржи")
    if kind == "userFunding":
        return t, row["delta"]["coin"], row["hash"]
    return t, row["coin"], str(row["tid"]), str(row["oid"]), row["side"]


def history(api, kind, address, start, end):
    """Both ends are inclusive. Never move past a full, unresolved millisecond."""
    events = {}
    while start <= end:
        args = dict(user=address, startTime=start, endTime=end)
        if kind == "userFillsByTime":
            args["aggregateByTime"] = False
        page = api(kind, **args)
        if not isinstance(page, list):
            raise ValueError(f"{kind}: ответ не содержит список")
        for row in page:
            key = event_id(kind, row)
            if not start <= key[0] <= end:
                raise ValueError(f"{kind}: ответ за другой период")
            if key in events and events[key] != row:
                raise ValueError(f"{kind}: конфликт данных исполнения")
            events[key] = row
        if len(page) < 500:
            break
        last = max(x["time"] for x in page)
        if last == start:
            # The page contains a single timestamp. Never skip a saturated page.
            cap = 2000 if kind == "userFillsByTime" else 500
            if len(page) >= cap:
                raise ValueError("Не удалось получить все события одной миллисекунды")
            start = last + 1
        else:
            start = last
    return sorted(events.values(), key=lambda x: x["time"])


def listen(cfg, monitor, stop, status):
    from websockets.sync.client import connect

    delay = 1
    tls = ssl.create_default_context(cafile=certifi.where())
    if len(cfg.wallets) > 10:
        status["stream"] = "REST"
        return
    while not stop.is_set():
        try:
            with connect("wss://" + cfg.host + "/ws", ssl=tls, open_timeout=10,
                         close_timeout=1, max_size=8 << 20) as ws:
                for wallet in cfg.wallets:
                    for kind in ("userFills", "userFundings", "clearinghouseState"):
                        sub = {"type": kind, "user": wallet.address}
                        if kind == "clearinghouseState":
                            sub["dex"] = ""
                        if kind == "userFills":
                            sub["aggregateByTime"] = False
                        ws.send(json.dumps({"method": "subscribe", "subscription": sub}))
                status["stream"] = "WebSocket"
                last_ping = time.monotonic()
                while not stop.is_set():
                    if time.monotonic() - last_ping >= 25:
                        ws.send('{"method":"ping"}')
                        last_ping = time.monotonic()
                    try:
                        message = json.loads(ws.recv(timeout=1))
                    except TimeoutError:
                        continue
                    if message.get("channel") == "error":
                        raise ValueError("Подписка отклонена")
                    delay = 1
                    if message.get("channel") in {"userFills", "userFundings", "clearinghouseState"}:
                        monitor.event(message["channel"], message["data"])
        except Exception as exc:
            status["stream"] = "REST"
            if not stop.is_set():
                log.warning("WebSocket %s. Продолжаю через REST.", type(exc).__name__)
                stop.wait(delay)
                delay = min(delay * 2, 60)
