"""Historical USDC estimates for fees paid in native tokens."""
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from http.client import HTTPException
import json
import urllib.request

from .events import number


_INTERVAL_MS = {"SOL": 60_000, "HYPE": 3_600_000}


def price(symbol: str, time_ms: int, tls) -> Decimal | None:
    """Use the opening price so a still-forming candle gives a stable estimate."""
    if symbol not in _INTERVAL_MS or type(time_ms) is not int or time_ms <= 0:
        return None
    start = time_ms - time_ms % _INTERVAL_MS[symbol]
    try:
        return _opening(symbol, start, tls)
    except (OSError, HTTPException, ValueError, InvalidOperation):
        # A missing conversion leaves the native fee intact. Retry on a later pass.
        return None


@lru_cache(maxsize=512)
def _opening(symbol, start, tls):
    end = start + _INTERVAL_MS[symbol] - 1
    if symbol == "SOL":
        request = urllib.request.Request(
            "https://data-api.binance.vision/api/v3/klines?symbol=SOLUSDC&interval=1m"
            f"&startTime={start}&endTime={end}&limit=1")
    else:
        # Hyperliquid retains 5,000 candles. The hourly HYPE perpetual is a proxy
        # for spot and covers much more history than minute candles.
        body = {"type": "candleSnapshot", "req": {
            "coin": "HYPE", "interval": "1h", "startTime": start, "endTime": end}}
        request = urllib.request.Request("https://api.hyperliquid.xyz/info", json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=4, context=tls) as response:
        rows = json.load(response)
    # Raise on gaps and malformed replies so only good rates enter the cache.
    if not isinstance(rows, list) or len(rows) != 1:
        raise ValueError("Нет свечи за нужный интервал")
    row = rows[0]
    if symbol == "SOL":
        if not isinstance(row, list) or len(row) < 7 or row[0] != start or row[6] != end:
            raise ValueError("Не совпадает время свечи SOL")
        value = number(row[1])
    else:
        if (not isinstance(row, dict) or row.get("s") != symbol or row.get("i") != "1h"
                or row.get("t") != start or row.get("T") != end):
            raise ValueError("Не совпадает инструмент или время свечи HYPE")
        value = number(row.get("o"))
    if value <= 0:
        raise ValueError("Неположительный курс")
    return value
