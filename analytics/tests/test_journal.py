from decimal import Decimal
import unittest

from analytics.matcher.journal import apply_leverage, prepare
from analytics.tests.fixtures import BASE, Exchange


class JournalTests(unittest.TestCase):
    def test_leverage_grace_period_only_applies_to_a_new_entry(self):
        samples = [(BASE, 3), (BASE + 10_000, 5)]
        for start, time, expected, proxy in (
            (0, BASE - 5_001, 3, True),
            (0, BASE - 5_000, 3, False),
            (0, BASE + 5_000, 5, False),
            (1, BASE + 5_000, 3, False),
        ):
            with self.subTest(start=start, time=time):
                fill = dict(start=Decimal(start), time=time)
                apply_leverage(fill, samples)
                self.assertEqual((fill["leverage"], fill["historicalEstimate"]), (expected, proxy))

    def test_fee_currency_excludes_the_whole_contract_only(self):
        api = Exchange()
        source = api.fill("A", 10, 2)
        source["feeToken"] = "OTHER"
        hedge = api.fill("B", 15, -2)
        other = api.fill("A", 20, 1, coin="BTC")
        spot = api.fill("A", 21, 1, coin="@1")
        api.fund("B", 30, -2, "0.001")
        common = dict(through=api.now, alerts=[], states={}, orders=[])
        data = prepare({
            "A": dict(common, fills=[source, other, spot], funding=[]),
            "B": dict(common, fills=[hedge], funding=api.data["B"]["userFunding"]),
        })
        self.assertEqual(list(data.fills), [("A", "BTC")])
        self.assertEqual(data.payments, {})
        self.assertEqual(data.gaps, {("A", "BTC")})
        self.assertTrue(any("SOL" in msg and "USDC" in msg for msg in data.alerts))
