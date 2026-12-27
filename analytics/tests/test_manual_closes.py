from dataclasses import replace
from decimal import Decimal as D

from analytics import calculator, database, sync
from analytics.tests.fixtures import BASE, CFG, SyncTestCase


class ManualCloseTests(SyncTestCase):
    def setUp(self):
        super().setUp()
        self.api.now = BASE + 930_000
        fill = self.api.fill
        fill("A", 10, "1.64", 60, ".01")
        fill("A1", 11, "2.36", 60, ".02")
        fill("B", 15, -4, 60, ".04")
        fill("A", 40_000, "-1.64", 61, ".03")["tid"] = 41
        self.api.fund("B", 60_000, -4, ".04")
        fill("B", 919_599, "1.64", 62, ".05", builder=".015")["tid"] = 75
        self.api.fund("B", 920_000, "-2.36", ".0236")
        self.before = self.run_sync()

    def offline(self, cfg=CFG):
        with database.connect(self.path) as db:
            return calculator.report(database.load_book(db, cfg))

    def test_partial_hedge_close_remains_late_across_restart_and_rename(self):
        self.assertIn("UNASSIGNED", {c["status"] for c in self.before["cycles"]})
        database.link_close(self.path, CFG, "A", "SOL", "41", "75")
        linked = self.offline()
        cycles = {c["source"]: c for c in linked["cycles"]}
        self.assertEqual(set(cycles), {"A", "A1"})
        self.assertEqual(cycles["A1"]["status"], "MATCHED")
        self.assertIsNone(cycles["A1"]["end"])
        closed = cycles["A"]
        self.assertEqual(closed["status"], "LATE")
        self.assertEqual((closed["sourceEnd"], closed["end"]), (BASE+40_000, BASE+919_599))
        pair = closed["pairs"][-1]
        self.assertTrue(pair["manual"] and pair["late"])
        self.assertEqual((D(pair["qty"]), pair["lag"]), (D("1.64"), 879_599))
        self.assertEqual(closed["funding"], D(".0164"))
        for field in ("count", "volume", "fees", "builder", "funding", "net"):
            self.assertEqual(linked["all"][field], self.before["all"][field], field)

        database.link_close(self.path, CFG, "A", "SOL", "41", "75")
        database.initialize(self.path)
        self.assertEqual(self.offline(), linked)
        self.assertEqual(self.run_sync(), linked)
        self.assertFalse(any(self.added.values()))
        renamed = replace(CFG, wallets=tuple(replace(w, name="new") if w.name == "A" else w
                                             for w in CFG.wallets))
        cycle = next(c for c in self.offline(renamed)["cycles"] if c["source"] == "new")
        # Offline rebuilds use Decimal in memory, cached reports use JSON strings.
        self.assertEqual(database.encode(cycle["pairs"]), database.encode(closed["pairs"]))
        self.assertEqual(cycle["status"], "LATE")

    def test_wrong_fill_or_conflicting_link_leaves_report_untouched(self):
        self.api.fill("B", 925_000, ".40", 60)["tid"] = 76
        before = self.run_sync()
        for args in (("A1", "SOL", "41", "75"), ("A", "BTC", "41", "75"),
                     ("A", "SOL", "1", "75"), ("A", "SOL", "41", "1"),
                     ("A", "SOL", "41", "76")):
            with self.subTest(args=args), self.assertRaises(ValueError):
                database.link_close(self.path, CFG, *args)
        self.assertEqual(self.offline(), before)

        self.api.fill("B", 926_000, "1.64", 60)["tid"] = 77
        self.run_sync()
        database.link_close(self.path, CFG, "A", "SOL", "41", "75")
        linked = self.offline()
        with self.assertRaises(ValueError):
            database.link_close(self.path, CFG, "A", "SOL", "41", "77")
        self.assertEqual(self.offline(), linked)
