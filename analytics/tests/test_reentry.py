"""Reduced PUMP re-entry, 31 December. Only the difference traded on Hyper."""
from decimal import Decimal as D

from analytics import calculator, database, matcher
from analytics.tests.fixtures import BASE, CFG, SyncTestCase


class ReducedReentryTests(SyncTestCase):
    def setUp(self):
        super().setUp()
        fill = self.api.fill
        fill("A1", 1, 1489921, ".0035", coin="PUMP")
        fill("B", 2, -1489921, ".0035", coin="PUMP")
        fill("A", 50000, -688083, ".003508", "2.293104", "PUMP")
        fill("B", 51000, 688083, ".003509", "1.043055", "PUMP")
        for size, px in [(92800, 3695), (108254, 3695), (400000, 3696), (81168, 3696), (5861, 3696)]:
            fill("A", 100000, size, D(px) / 10**6, ".1", "PUMP", oid=2)
        for size, px in [(175831, 3707), (2969, 3706), (13743, 3706), (143652, 3706),
                         (110000, 3705), (167263, 3705)]:
            fill("A", 153787, -size, D(px) / 10**6, ".2", "PUMP", oid=3)
        fill("B", 1994152, -74625, ".003742", ".120634", "PUMP")
        # All close fills share one timestamp. Match the last ones first so the
        # single real correction covers one residual on the first close fill.
        self.pairs = [(("A", a), ("A", b)) for a, b in (
            (6, 7), (5, 7), (4, 7), (4, 8), (4, 9), (4, 10), (4, 11), (4, 12), (3, 12), (2, 12))]
        self.before = self.run_sync()

    def reconcile(self):
        database.reconcile(self.path, CFG, "PUMP", 3, self.pairs)
        with database.connect(self.path) as db:
            return calculator.report(database.load_book(db, CFG))

    def test_only_the_residual_is_a_real_hedge_fill(self):
        report = self.reconcile()
        current, previous, _ = report["cycles"]
        self.assertFalse(report["alerts"])
        self.assertEqual(previous["sourceEnd"], BASE + 100000)
        self.assertEqual(previous["end"], BASE + 1994152)
        self.assertIsNone(current["end"])
        self.assertFalse(current["pairs"])
        self.assertEqual(D(current["previousCorrection"]["qty"]), -74625)
        self.assertEqual(current["previousCorrection"]["time"], previous["end"])
        self.assertIsNone(previous["previousCorrection"])
        self.assertEqual(current["hedgeFees"], 0)
        self.assertEqual(previous["hedgeFees"], D("1.163689"))
        for c in (current, previous):
            self.assertEqual(c["status"], "RECONCILED")
            self.assertEqual(D(c["coverage"]), 1)
            self.assertEqual(D(c["offsetQty"]), 613458)
            self.assertFalse(c["positions"])
        correction, = [p for p in previous["pairs"] if p["reconciliation"]]
        self.assertEqual((D(correction["qty"]), correction["lag"]), (74625, 1894152))
        for field in ("count", "volume", "positions", "net", "gross", "funding", "fees", "builder"):
            self.assertEqual(report["all"][field], self.before["all"][field], field)
        self.assertEqual(report["wallets"], self.before["wallets"])
        database.initialize(self.path)
        self.assertEqual(self.reconcile(), report)
        self.assertEqual(self.run_sync(), report)
        self.assertFalse(any(self.added.values()))

    def test_incomplete_or_changed_orders_do_not_consume_the_correction(self):
        for pairs in (self.pairs[1:], self.pairs[:-1], self.pairs[:3] + self.pairs[4:]):
            with self.assertRaises(ValueError):
                database.reconcile(self.path, CFG, "PUMP", 3, pairs)
        self.reconcile()
        with database.connect(self.path) as db:
            journal = database.journal(db, CFG)
        journal["B"]["fills"][-1]["sz"] = "74624"
        journal["B"]["states"][""][1]["PUMP"]["size"] = "-876462"
        book = matcher.build(CFG, journal)
        self.assertTrue(any("ручную сверку" in warning for warning in book["alerts"]))
        self.assertFalse(any(c["offsets"] for c in book["cycles"]))
