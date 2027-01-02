from decimal import Decimal
from io import BytesIO
import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from analytics.network_prices import price


START = 1_798_398_000_000  # 27 December 2026, 19:00 UTC
SOL = [START, "61.09000000", "61.09", "61.08", "61.08", "98.696", START + 59_999]
HYPE = dict(t=START, T=START + 3_599_999, s="HYPE", i="1h", o="70.141", c="70.317")


def reply(rows):
    return BytesIO(json.dumps(rows).encode())


class NetworkPriceTests(unittest.TestCase):
    def setUp(self):
        self.tls = object()
        self.open = self.enterContext(patch("analytics.network_prices.urllib.request.urlopen"))

    def test_sol_uses_minute_open_and_reuses_it_until_next_minute(self):
        self.open.side_effect = [reply([SOL]), reply([])]
        for ms in (START, START + 59_999):
            self.assertEqual(price("SOL", ms, self.tls), Decimal("61.09"))
        self.open.assert_called_once()
        call = self.open.call_args
        self.assertIs(call.kwargs["context"], self.tls)
        url = urlsplit(call.args[0].full_url)
        self.assertEqual((url.hostname, url.path), ("data-api.binance.vision", "/api/v3/klines"))
        self.assertEqual(parse_qs(url.query), dict(symbol=["SOLUSDC"], interval=["1m"], limit=["1"],
            startTime=[str(START)], endTime=[str(START + 59_999)]))
        self.assertIsNone(price("SOL", START + 60_000, self.tls))

    def test_hype_uses_hour_open(self):
        self.open.return_value = reply([HYPE])
        self.assertEqual(price("HYPE", START + 3_599_999, self.tls), Decimal("70.141"))
        req = self.open.call_args.args[0]
        self.assertEqual(req.full_url, "https://api.hyperliquid.xyz/info")
        self.assertEqual(json.loads(req.data), dict(type="candleSnapshot", req=dict(
            coin="HYPE", interval="1h", startTime=START, endTime=START + 3_599_999)))

    def test_wrong_market_or_interval_is_not_a_quote(self):
        for override in (dict(t=START-1), dict(T=START+1), dict(s="BTC"), dict(i="1m")):
            self.open.return_value = reply([dict(HYPE, **override)])
            self.assertIsNone(price("HYPE", START, self.tls))
        self.open.return_value = reply([[START - 60_000, *SOL[1:]]])
        self.assertIsNone(price("SOL", START, self.tls))

    def test_unavailable_rates_are_not_zero_or_cached(self):
        failures = [TimeoutError(), reply([]), reply({"code": 429}), BytesIO(b"oops")]
        failures.extend(reply([dict(HYPE, o=x)]) for x in ("0", "-1", "Infinity", "NaN", None))
        self.open.side_effect = [*failures, reply([HYPE])]
        for _ in failures:
            self.assertIsNone(price("HYPE", START, self.tls))
        self.assertEqual(price("HYPE", START, self.tls), Decimal("70.141"))

    def test_unknown_symbol_and_invalid_time_do_not_query(self):
        for symbol, ms in (("USDC", START), ("SOL", None), ("SOL", 0), ("HYPE", True)):
            self.assertIsNone(price(symbol, ms, self.tls))
        self.open.assert_not_called()
