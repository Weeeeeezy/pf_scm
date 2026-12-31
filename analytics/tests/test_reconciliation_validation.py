from copy import deepcopy
from decimal import Decimal
import unittest

from analytics.events import fill
from analytics.matcher import source_cycles
from analytics.matcher.netting import ContractMatcher
from analytics.matcher.reconciliation import apply_reconciliations
from analytics.tests.fixtures import Exchange


class ReconciliationValidationTests(unittest.TestCase):
    def setUp(self):
        exchange = Exchange()

        def trade(wallet, time, size):
            return fill(wallet, exchange.fill(wallet, time, size))

        long = [trade("A", 10, 2), trade("A", 100, -2)]
        short = [trade("A1", 30, -3), trade("A1", 200, 3)]
        hedge = [trade("B", 11, -2), trade("B", 31, 3), trade("B", 300, -1)]
        cycles = list(source_cycles(long)) + list(source_cycles(short))
        self.matcher = ContractMatcher(cycles, hedge, 5)
        self.assertTrue(self.matcher.match(0))
        self.assertTrue(self.matcher.match(1))
        self.receipt = hedge[-1]
        self.pair = [long[-1]["uid"], short[-1]["uid"]]
        self.plan = dict(hedge=self.receipt["uid"], offsets=[self.pair])

    def reject(self, receipt, plans):
        before = deepcopy(self.matcher.__dict__)
        self.assertEqual(apply_reconciliations(self.matcher, [receipt], plans), [receipt])
        self.assertEqual(self.matcher.__dict__, before)

    def test_bad_last_step_does_not_consume_a_valid_prefix(self):
        for invalid in (self.pair, self.pair[::-1], ["unknown", self.pair[1]]):
            self.reject(self.receipt, [dict(self.plan, offsets=[self.pair, invalid])])
        self.assertEqual(apply_reconciliations(self.matcher, [self.receipt], [self.plan]), [])

    def test_occupied_disputed_or_foreign_receipts_are_rejected(self):
        self.reject(dict(self.receipt, wallet="A2"), [self.plan])
        self.reject(self.receipt, [self.plan, self.plan])
        self.matcher.disputed.add(self.pair[1])
        self.reject(self.receipt, [self.plan])
        self.matcher.disputed.clear()
        self.matcher.remaining[self.pair[0]] -= Decimal("0.1")
        self.reject(self.receipt, [self.plan])
