from dataclasses import replace
from decimal import Decimal as D

from analytics import calculator, database, sync
from analytics.tests.fixtures import BASE, CFG, SyncTestCase


class LossTests(SyncTestCase):
    def test_closed_losses_are_separate_from_net_and_include_all_costs_once(self):
        fill = self.api.fill
        fill("A", 10, 1, 100, ".10", builder=".04")
        fill("A", 30, -1, 95, ".20")
        self.api.fund("A", 20, 1, ".05")
        fill("A1", 40, 2, 20, coin="BTC")
        fill("A1", 50, -2, 21, coin="BTC")
        fill("A2", 60_000, 1, 20)
        fill("A2", 70_000, -1, 20)
        report = self.run_sync()
        totals = report["all"]
        self.assertEqual(totals["closedBreakdown"], dict(
            count=3, losses=D("5.25"), gains=2, losingCount=1, winningCount=1))
        self.assertEqual(totals["netLoss"], D("3.25"))
        self.assertEqual(totals["net"], -totals["netLoss"])
        self.assertEqual(report["other"]["netLoss"], totals["netLoss"])
        self.assertEqual(report["mirrored"]["netLoss"], 0)
        btc = calculator.report(self.book, coin="BTC")["all"]
        self.assertEqual(btc["netLoss"], 0)
        self.assertEqual(btc["closedBreakdown"]["gains"], 2)
        self.assertEqual(calculator.report(self.book, source="A")["all"]["netLoss"], D("5.25"))
        self.assertEqual(calculator.report(self.book, since=BASE+40)["all"]["netLoss"], 0)
        database.initialize(self.path)
        self.assertEqual(self.run_sync(), report)
        self.assertFalse(any(self.added.values()))

    def test_open_loss_stays_out_of_closed_positions_and_gaps_are_unknown(self):
        self.api.fill("A", 10, 1, 65)
        self.api.fill("A1", 1, 1, 60, coin="BTC")
        self.api.fill("A1", 2, -1, 59, coin="BTC")
        totals = self.run_sync()["all"]
        self.assertEqual(totals["netLoss"], D("5.59"))
        self.assertEqual(totals["closedBreakdown"]["losses"], 1)
        self.book["marks"].clear()
        unpriced = calculator.report(self.book)["all"]
        self.assertIsNone(unpriced["netLoss"])
        self.assertEqual(unpriced["closedBreakdown"]["losses"], 1)
        self.book["gaps"] = [("A1", "BTC")]
        missing = calculator.report(self.book)["all"]
        self.assertIsNone(missing["netLoss"])
        self.assertIsNone(missing["closedBreakdown"]["losses"])
        self.assertIsNone(missing["closedBreakdown"]["losingCount"])

    def test_shared_hedge_is_counted_once_within_its_positions(self):
        fill = self.api.fill
        fill("A", 1, 2, 100, ".04")
        fill("A1", 2, 1, 100, ".02")
        fill("B", 3, -3, 100, ".03")
        fill("A", 10, -2, 110, ".04")
        fill("A1", 11, -1, 110, ".02")
        fill("B", 12, 3, 110, ".03")
        report = self.run_sync()
        for key in ("all", "mirrored"):
            self.assertEqual(report[key]["netLoss"], D(".18"))
            self.assertEqual(report[key]["closedBreakdown"]["losses"], D(".18"))
            self.assertEqual(report[key]["closedBreakdown"]["losingCount"], 2)
        self.assertEqual(report["other"]["closedBreakdown"]["losses"], 0)

    def test_internal_offset_transfers_profit_without_changing_net_loss(self):
        fill = self.api.fill
        fill("A", 10, 1, 60)
        fill("A1", 11, -1, 61)
        fill("A1", 50_000, 1, 66)
        fill("A", 50_001, -1, 64)
        totals = self.run_sync()["all"]
        self.assertTrue(totals["offset"])
        self.assertEqual(totals["netLoss"], 1)
        # At entry the offset is priced at 61, at exit at 64.
        self.assertEqual(totals["closedBreakdown"]["gains"], 1)
        self.assertEqual(totals["closedBreakdown"]["losses"], 2)

    def test_call_additions_select_one_whole_position_even_across_filter_boundary(self):
        cfg = replace(CFG, call_leader="A", wallets=tuple(
            replace(w, exclude_from_calls=w.name == "A2") for w in CFG.wallets))
        fill = self.api.fill
        fill("A1", 10, 1, 60)
        fill("A", 20, 1, 65)
        fill("A2", 25, 1, 68)
        fill("A1", 30, 2, 58)
        fill("A1", 40, 1, 59)
        fill("A", 50_000, -1, 64)
        fill("A2", 60_000, -1, 64)
        fill("A1", 70_000, -4, 58, ".25")
        sync.sync(self.path, cfg, self.api)
        with database.connect(self.path) as db:
            book = database.load_book(db, cfg)
        report = calculator.report(book)
        self.assertEqual(report["all"]["netLoss"], D("8.25"))
        self.assertEqual(report["calls"]["fills"], 2)
        called = report["callPositions"]
        self.assertEqual(called["cycles"], 1)
        self.assertEqual(called["netLoss"], D("3.25"))
        self.assertEqual(called["closedBreakdown"]["losses"], D("3.25"))
        filtered = calculator.report(book, since=BASE+30, until=BASE+35)
        self.assertFalse(filtered["cycles"])
        self.assertEqual(filtered["callPositions"], called)
        self.assertEqual(calculator.report(book, source="A2")["callPositions"]["netLoss"], 0)
