"""Offline replay of a retained hedge, two offsetting exits and one real correction."""
from dataclasses import replace
from decimal import Decimal as D

from analytics import calculator, database, matcher
from analytics.tests.fixtures import BASE, CFG, SyncTestCase


class ReconciliationTests(SyncTestCase):
    def setUp(self):
        super().setUp()
        self.api.now = BASE + 630_000
        fill = self.api.fill
        fill("A", 10, "8.18", 60, ".04")
        fill("B", 20, "-8.18", 60, ".02")
        fill("A1", 50_000, "-8.4", 60, ".04")
        fill("B", 50_100, "8.4", 60, ".02")
        fill("A", 100_000, "-8.18", "59.154", ".05")
        fill("A", 150_000, "8.14", "59.203", ".05")
        fill("B", 151_000, "-8.14", "59.22", ".02")
        fill("A", 270_000, "-8.14", "59.233", ".05")
        self.api.fund("B", 300_000, "-7.92", ".025")
        fill("A", 310_000, ".01", "59.239", ".001")
        fill("A", 311_000, "8.13", "59.239", ".049")
        fill("A1", 360_000, "8.4", "59.175", ".05")
        fill("B", 600_000, "-.22", "59.117", ".005618")
        self.api.fund("B", 620_000, "-8.14", ".018")
        self.pairs = [(("A", 4), ("A", 5)), (("A", 4), ("A", 6)), (("A", 2), ("A1", 2))]
        self.before = self.run_sync()

    def read(self, cfg=CFG):
        with database.connect(self.path) as db:
            return calculator.report(database.load_book(db, cfg))

    def test_explicit_correction_conserves_receipts_and_survives_restart(self):
        self.assertIn("UNASSIGNED", {c["status"] for c in self.before["cycles"]})
        database.reconcile(self.path, CFG, "SOL", 4, self.pairs)
        report = self.read()
        self.assertFalse(report["alerts"])
        self.assertEqual(len(report["cycles"]), 4)
        self.assertTrue(all(c["status"] == "RECONCILED" and D(c["coverage"]) == 1
                            for c in report["cycles"]))
        self.assertEqual(report["mirrored"]["cycles"], 0)
        self.assertEqual(report["all"]["closedBreakdown"]["count"], 3)
        new, previous, short, original = report["cycles"]
        self.assertIsNone(new["end"])
        self.assertEqual([D(x["qty"]) for x in new["offsets"]], [D("-.01"), D("-8.13")])
        self.assertTrue(all(x["carry"] and x["manual"] for x in new["offsets"]))
        self.assertEqual(new["funding"], D(".018"))
        self.assertEqual(previous["end"], BASE + 311_000)
        self.assertEqual(original["end"], BASE + 360_000)
        self.assertEqual(short["end"], BASE + 600_000)
        self.assertFalse(short["offsets"][0]["carry"])
        self.assertEqual(D(short["offsetQty"]), D("8.18"))
        self.assertEqual(D(short["pairs"][-1]["qty"]), D(".22"))
        self.assertTrue(short["pairs"][-1]["reconciliation"])
        for field in ("count", "volume", "positions", "net", "gross", "funding", "fees", "builder"):
            self.assertEqual(self.before["all"][field], report["all"][field], field)
        self.assertEqual(self.before["wallets"], report["wallets"])
        database.initialize(self.path)
        database.reconcile(self.path, CFG, "SOL", 4, self.pairs)
        self.assertEqual(self.read(), report)
        self.assertEqual(self.run_sync(), report)
        self.assertFalse(any(self.added.values()))
        with database.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reconciliation_offsets").fetchone()[0], 3)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_replay_uses_current_names_and_skips_a_missing_participant(self):
        database.reconcile(self.path, CFG, "SOL", 4, self.pairs)
        renamed = replace(CFG, wallets=tuple(replace(w, name="mobile") if w.name == "A" else w
                                             for w in CFG.wallets))
        short = next(c for c in self.read(renamed)["cycles"] if c["source"] == "A1")
        self.assertEqual(short["offsets"][0]["peer"], "mobile")
        subset = replace(CFG, wallets=CFG.wallets[:2])
        with database.connect(self.path) as db:
            self.assertFalse(database.reconciliations(db, subset))

    def test_wrong_links_and_conflicting_replacement_roll_back(self):
        for hedge, pairs in [(3, self.pairs), (4, self.pairs[:-1]), (4, self.pairs[1:]),
                             (4, self.pairs * 2), (4, [(("A", 2), ("B", 2))])]:
            with self.subTest(hedge=hedge, pairs=pairs), self.assertRaises(ValueError):
                database.reconcile(self.path, CFG, "SOL", hedge, pairs)
        self.assertEqual(self.before, self.read())
        with database.connect(self.path) as db:
            self.assertFalse(database.reconciliations(db, CFG))
        database.reconcile(self.path, CFG, "SOL", 4, self.pairs)
        linked = self.read()
        with self.assertRaises(ValueError):
            database.reconcile(self.path, CFG, "SOL", 4, self.pairs[-1:])
        self.assertEqual(linked, self.read())

    def test_changed_evidence_rejects_the_whole_plan(self):
        database.reconcile(self.path, CFG, "SOL", 4, self.pairs)
        with database.connect(self.path) as db:
            journal = database.journal(db, CFG)
        # Replacing a provisional receipt can change the residual after a restart.
        journal["B"]["fills"][-1]["sz"] = ".21"
        journal["B"]["states"][""][1]["SOL"]["size"] = "-8.13"
        report = calculator.report(matcher.build(CFG, journal))
        self.assertTrue(any("ручную сверку" in alert for alert in report["alerts"]))
        self.assertFalse(any(c["reconciled"] or c["offsets"] for c in report["cycles"]))

    def test_future_exit_closes_the_transferred_hedge(self):
        database.reconcile(self.path, CFG, "SOL", 4, self.pairs)
        self.api.now = BASE + 800_000
        self.api.fill("A", 640_000, "-8.14", "59.4")
        self.api.fill("B", 740_000, "8.14", "59.4")
        report = self.run_sync()
        self.assertFalse(report["alerts"])
        self.assertTrue(all(c["end"] is not None for c in report["cycles"]))
        self.assertEqual(report["cycles"][0]["end"], BASE + 740_000)
        self.assertTrue(report["cycles"][0]["pairs"][-1]["late"])
        self.assertEqual(report["all"]["positions"], {})
