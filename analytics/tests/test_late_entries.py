"""Late openings are attributable only when the market was flat and the pair is unique."""
from decimal import Decimal as D

from analytics import database
from analytics.tests.fixtures import BASE, SyncTestCase


class LateEntryTests(SyncTestCase):
    def test_observed_near_and_zec_openings_survive_restart(self):
        fill = self.api.fill
        # A previous flat ZEC cycle must not take the later hedge.
        fill("A1", 1, ".02", "789.18", ".014993", "ZEC")
        fill("A1", 18345, "-.02", "789.02", ".014991", "ZEC")
        # 31 December, milliseconds since 10:00 UTC.
        fill("A", 1251507, "-37.4", "2.6311", ".093482", "NEAR")
        fill("B", 1432989, "37.4", "2.6417", ".042681", "NEAR")
        fill("A", 10200588, ".09", "1054.3", ".090142", "ZEC")
        fill("B", 10307166, "-.09", "1056", ".041057", "ZEC")
        report = self.run_sync()
        self.assertFalse(report["alerts"])
        self.assertEqual(report["mirrored"]["count"], 0)
        self.assertEqual(report["all"]["count"], 6)
        self.assertEqual(report["cycles"][-1]["status"], "UNHEDGED")
        by_coin = {c["coin"]: c for c in report["cycles"] if c["source"] == "A"}
        for coin, lag, fees, net in [("NEAR", 181482, ".136163", "-.532603"),
                                    ("ZEC", 106578, ".131199", ".021801")]:
            c = by_coin[coin]
            self.assertEqual((c["status"], D(c["coverage"]), c["end"]), ("LATE", 1, None))
            self.assertEqual((c["fees"], c["net"]), (D(fees), D(net)))
            pair, = c["pairs"]
            self.assertEqual((pair["lag"], pair["late"], pair["lateEntry"], pair["manual"]),
                             (lag, True, True, False))
        database.initialize(self.path)
        self.assertEqual(self.run_sync(), report)
        self.assertFalse(any(self.added.values()))

    def test_split_opening_with_later_timely_and_delayed_closes(self):
        fill = self.api.fill
        for coin in ("SOL", "BTC"):
            fill("A", 10, 1, 100, ".01", coin, oid=11)
            fill("A", 10, 2, 101, ".02", coin, oid=11)
            fill("B", 40010, -2, 102, ".02", coin, oid=12)
            fill("B", 40010, -1, 103, ".01", coin, oid=12)
            fill("A", 100000, -3, 104, ".03", coin)
            fill("B", 150000 if coin == "SOL" else 100050, 3, 104, ".03", coin)
        report = self.run_sync()
        self.assertFalse(report["alerts"])
        self.assertEqual(len(report["cycles"]), 2)
        for c in report["cycles"]:
            delayed = c["coin"] == "SOL"
            self.assertEqual((c["status"], c["count"], c["net"]), ("LATE", 6, D("4.88")))
            self.assertEqual(c["end"], BASE + (150000 if delayed else 100050))
            opening = [p for p in c["pairs"] if p["lateEntry"]]
            self.assertEqual(sum(D(p["qty"]) for p in opening), 3)
            self.assertTrue(all(p["lag"] == 40000 and p["late"] for p in opening))
            closing, = [p for p in c["pairs"] if not p["lateEntry"]]
            self.assertIs(c["pairs"][-1], closing)
            self.assertEqual(closing["late"], delayed)

    def test_exact_prefix_of_a_larger_hedge_order_does_not_match(self):
        self.api.fill("A", 10, 2)
        self.api.fill("B", 40000, -2, oid=33)
        self.api.fill("B", 41000, -1, oid=33)
        report = self.run_sync()
        self.assertEqual({c["status"] for c in report["cycles"]}, {"UNHEDGED", "UNASSIGNED"})
        self.assertEqual(report["all"]["positions"], {"SOL": -1})

    def test_refuse_ambiguous_nonflat_or_incomplete_histories(self):
        fill = self.api.fill
        for coin, rows in {
            "partial": [("A", 1, 2), ("B", 40000, -1)],
            "two_sources": [("A", 1, 1), ("A1", 1, 1), ("B", 40000, -2)],
            "addition": [("A", 1, 1), ("A", 2, 1), ("B", 40000, -2)],
            "different_orders": [("A", 1, 2), ("B", 40000, -1), ("B", 40000, -1)],
            "other_open": [("A1", 1, 5), ("A2", 2, -5), ("A", 3, 2), ("B", 40000, -2)],
            "intervening": [("A", 1, 2), ("A1", 2, 1), ("A1", 3, -1), ("B", 40000, -2)],
            "closed": [("A", 1, 2), ("A", 2, -2), ("B", 40000, -2)],
            "wrong_sign": [("A", 1, 2), ("B", 40000, 2)],
        }.items():
            for name, at, size in rows:
                fill(name, at, size, coin=coin)
        fill("A1", 1, 1, coin="gap")["startPosition"] = "5"
        fill("A1", 2, -1, coin="gap")
        fill("A", 3, 2, coin="gap")
        fill("B", 40000, -2, coin="gap")
        cycles = self.run_sync()["cycles"]
        self.assertFalse(any(p["lateEntry"] for c in cycles for p in c["pairs"]))
        self.assertEqual(sum(c["status"] == "UNASSIGNED" for c in cycles), 9)

    def test_timely_hedge_and_offset_keep_priority(self):
        fill = self.api.fill
        fill("A", 10, 2)
        fill("A1", 40000, 2)
        fill("B", 40001, -2)
        fill("A", 10, 3, coin="BTC")
        fill("A1", 11, -3, coin="BTC")
        fill("B", 40001, -3, coin="BTC")
        rows = {(c["coin"], c["source"]): c for c in self.run_sync()["cycles"]}
        self.assertEqual(rows["SOL", "A1"]["status"], "MATCHED")
        self.assertEqual(rows["SOL", "A"]["status"], "UNHEDGED")
        self.assertEqual(D(rows["BTC", "A"]["offsetQty"]), 3)
        self.assertEqual(rows["BTC", "B"]["status"], "UNASSIGNED")
