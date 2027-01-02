"""Public, read-only exchange data. REST supplies history and confirms streamed fills."""
import json
import logging
import ssl
import time
import urllib.error
import urllib.request

import certifi

from .events import event_id, number, spot_usdc

log = logging.getLogger(__name__)
WS_USER_LIMIT = 10  # Across all user subscriptions on one IP, including the hedge.


class PublicAPI:
    def __init__(self, cfg):
        self.url = "https://" + cfg.host + "/info"
        self.checked_fills = {}  # Exchange time of the latest fill checked per user.
        self.tls = ssl.create_default_context(cafile=certifi.where())

    def _public(self, url, kind, **params):
        payload = json.dumps(dict(type=kind, **params)).encode()
        request = urllib.request.Request(url, payload, {"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=4, context=self.tls) as response:
            return json.load(response)

    def universe(self):
        return [r["name"] for r in self._public(self.url, "meta")["universe"]]

    def risk_metadata(self):
        return self._public(self.url, "perpDexs"), self._public(self.url, "allPerpMetas")

    def risk_state(self, address, dex):
        if dex is None:
            return self._public(self.url, "spotClearinghouseState", user=address)
        return self._public(self.url, "clearinghouseState", user=address, dex=dex)

    def usdc_balance(self, address, mode=None):
        """Read just one source of collateral. The next poll handles transient errors."""
        if mode is None:
            mode = self._public(self.url, "userAbstraction", user=address)
        if mode in ("unifiedAccount", "portfolioMargin"):
            return mode, spot_usdc(self._public(self.url, "spotClearinghouseState", user=address))
        if mode in ("disabled", "default", "dexAbstraction", "standard"):
            state = self._public(self.url, "clearinghouseState", user=address, dex="")
            return mode, number(state["marginSummary"]["accountValue"])
        raise ValueError("Неизвестный режим счёта")

    def leverage_changes(self, address, universe, end):
        """Only successful account-level leverage changes for the default mainnet market."""
        data = self._public("https://rpc.hyperliquid.xyz/explorer", "userDetails", user=address)
        changes = []
        for tx in data["txs"]:
            action = tx.get("action") or {}
            if (tx.get("error") or tx["user"].lower() != address or tx["time"] > end
                    or action.get("type") != "updateLeverage"):
                continue
            index, factor = action["asset"], action["leverage"]
            if (type(index) is int and 0 <= index < len(universe)
                    and type(factor) is int and factor > 0):
                changes.append((universe[index], tx["time"], factor,
                                "cross" if action["isCross"] else "isolated"))
        return changes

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
    subscribed = cfg.wallets[:WS_USER_LIMIT]
    while not stop.is_set():
        try:
            with connect("wss://" + cfg.host + "/ws", ssl=tls, open_timeout=10,
                         close_timeout=1, max_size=8 << 20) as ws:
                for wallet in subscribed:
                    kinds = ("userFills", "userFundings", "clearinghouseState", "spotState")
                    if wallet.hedge:
                        kinds += ("allDexsClearinghouseState",)
                    for kind in kinds:
                        sub = {"type": kind, "user": wallet.address}
                        if kind == "clearinghouseState":
                            sub["dex"] = ""
                        if kind == "userFills":
                            sub["aggregateByTime"] = False
                        ws.send(json.dumps({"method": "subscribe", "subscription": sub}))
                status["stream"] = "WebSocket + REST" if len(subscribed) < len(cfg.wallets) else "WebSocket"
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
                        if any(kind in str(message).lower() for kind in ("spotstate", "alldexsclearinghousestate")):
                            log.warning("Дополнительная подписка отклонена. Использую REST.")
                            continue
                        raise ValueError("Подписка отклонена")
                    delay = 1
                    if message.get("channel") in {"userFills", "userFundings", "clearinghouseState",
                                                  "spotState", "allDexsClearinghouseState"}:
                        monitor.event(message["channel"], message.get("data"))
        except Exception as exc:
            status["stream"] = "REST"
            if not stop.is_set():
                log.warning("WebSocket %s. Продолжаю через REST.", type(exc).__name__)
                stop.wait(delay)
                delay = min(delay * 2, 60)
