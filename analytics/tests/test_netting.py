import json
import tempfile
import unittest
from collections import defaultdict
from decimal import Decimal as D
from pathlib import Path

from analytics import calculator, database, live, matcher, sync
from analytics.matcher import check_allocations
from analytics.session import since_start
from analytics.tests.fixtures import BASE, CFG, Exchange


class NettingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.db"
        self.api = Exchange()
        self.api.now = BASE + 120000  # All simulated late receipts are inside the overlap.
        self.fill = self.api.fill

    def replay(self):
        database.initialize(self.path)
        _, self.added = sync.sync(self.path, CFG, self.api)
        with database.connect(self.path) as db:
            self.book = database.load_book(db, CFG)
            self.links = db.execute("SELECT COUNT(*) FROM mirror_matches").fetchone()[0]
        result = calculator.report(self.book)
        # Compare with the receipts themselves, including fractional shares.
        original = {f["uid"]: f for f in self.book["fills"]}
        allocated = defaultdict(lambda: defaultdict(D))
        for c in result["cycles"]:
            for f in c["legs"]:
                key = f.get("parent", f["uid"])
                self.assertEqual(f["price"], original[key]["price"])
                for field in ("qty", "fee", "builder", "closed"):
                    allocated[key][field] += D(f[field])
        self.assertEqual(allocated.keys(), original.keys())
        for key, values in allocated.items():
            for field, amount in values.items():
                self.assertEqual(amount, D(original[key][field]))
        raw = calculator.total(self.book["fills"], self.book["funding"], self.book["marks"])
        for field in raw:
            self.assertEqual(result["all"][field], raw[field], field)
        return result

    def test_one_fill_two_sources_and_restart(self):
        self.fill("A", 10, 2, 60, ".02")
        self.fill("A1", 15, 1, 61, ".01")
        self.fill("B", 25, -3, 62, ".03", builder=".009")
        self.api.fund("B", 30, -3, ".06")
        r = self.replay()
        self.assertEqual(r["mirrored"]["count"], 3)
        self.assertEqual(r["coverage"], 100)
        self.assertEqual(r["mirrored"]["fees"], D(".06"))
        self.assertEqual(r["mirrored"]["net"], 5)
        self.assertEqual(r["contracts"][0]["mirrors"]["all"]["net"], 5)
        self.assertTrue(all(c["shared"] and c["estimated"] for c in r["cycles"]))
        self.assertEqual(r["wallets"][0]["count"], 1)
        self.assertEqual(len(calculator.ledger(self.book, wallet="B")), 1)
        a = calculator.report(self.book, source="A")["mirrored"]
        self.assertEqual(a["hedgeFees"], D(".02"))
        self.assertEqual(a["builder"], D(".006"))
        self.assertEqual(a["net"], 4)
        self.assertEqual(self.links, 2)
        self.assertEqual(self.replay(), r)
        self.assertEqual(self.replay(), r)
        self.assertEqual(sum(self.added.values()), 0)
        self.assertEqual(self.links, 2)

    def test_two_partial_receipts_fractional_fee_and_rebate(self):
        self.fill("A", 10, 1)
        self.fill("A1", 12, 2)
        self.fill("B", 20, -1, 101, "-.000001", oid=1)
        self.fill("B", 25, -2, 102, ".000007", oid=1)
        self.api.fund("B", 30, -3, "-.000002")
        r = self.replay()
        self.assertEqual(r["coverage"], 100)
        self.assertEqual(r["mirrored"]["count"], 4)
        self.assertEqual(r["mirrored"]["net"], D("4.999992"))
        self.assertEqual(r["latency"], 15)
        self.assertEqual(self.links, 4)
        self.assertEqual(self.replay(), r)

    def test_partial_exits_funded_at_open_sizes(self):
        self.fill("A", 1, 4)
        self.fill("B", 2, -4)
        self.fill("A1", 3, 3)
        self.fill("B", 4, -3)
        self.fill("A", 100, -1)
        self.fill("A1", 120, -1)
        self.fill("B", 150, 2, fee=".03")
        self.api.fund("B", 200, -5, "-.05")
        r = self.replay()
        self.assertEqual(r["opened"]["cycles"], 2)
        self.assertEqual(r["mirrored"]["count"], 7)
        self.assertEqual(r["all"]["net"], D("-.08"))
        self.assertEqual(calculator.report(self.book, source="A")["all"]["funding"], D("-.03"))
        self.fill("A", 70000, -3)
        self.fill("A1", 70001, -2)
        self.fill("B", 70020, 5)
        r = self.replay()
        self.assertEqual(r["closed"]["cycles"], 2)
        self.assertEqual(r["closed"]["positions"], {})

    def test_opposite_sources_net_and_reverse_then_flat(self):
        self.fill("A", 100, 3, 99)
        self.fill("A1", 110, -1, 100)
        self.fill("B", 130, -2, 101, ".02")
        self.api.fund("B", 200, -2, ".04")
        r = self.replay()
        self.assertEqual(r["coverage"], 100)
        self.assertEqual(r["mirrored"]["net"], D("5.02"))
        self.assertEqual(r["all"]["count"], 3)
        self.assertFalse(r["alerts"])
        self.assertEqual([D(c["offsetQty"]) for c in r["cycles"]], [1, 1])
        self.assertEqual(calculator.report(self.book, source="A1")["mirrored"]["net"], 0)
        self.fill("A", 50000, -3, 102)
        self.fill("B", 50100, 2, 103)
        self.fill("B", 50200, 1, 104)
        self.api.fund("B", 51000, 1, "-.03")
        r = self.replay()
        self.assertEqual(r["closed"]["cycles"], 1)
        self.assertEqual(r["closed"]["positions"], {})
        self.assertEqual(r["opened"]["funding"], D("-.03"))
        self.assertEqual(r["all"]["net"], r["closed"]["net"] + r["opened"]["net"])
        self.fill("A1", 90000, 1, 101)
        self.fill("B", 90100, -1, 100)
        r = self.replay()
        self.assertEqual(r["closed"]["cycles"], 2)
        self.assertEqual(r["all"]["count"], 8)

    def test_full_offset_without_any_hedge_or_duplicate_turnover(self):
        self.fill("A", 100, 3, 99, ".1")
        self.fill("A1", 110, -3, 100, ".2")
        r = self.replay()
        self.assertEqual(r["coverage"], 100)
        self.assertEqual(r["mirrored"]["count"], 2)
        self.assertEqual(r["mirrored"]["volume"], 597)
        self.assertEqual(r["mirrored"]["net"], D("2.7"))
        self.assertEqual(r["mirrored"]["hedgeFees"], 0)
        self.assertEqual(r["wallets"][0]["count"], 0)
        self.assertIsNone(r["latency"])
        self.assertEqual(self.links, 0)
        self.fill("A", 100000, -3, 110)
        self.fill("A1", 100100, 3, 111)
        self.assertEqual(self.replay()["closed"]["net"], D("-.3"))

    def test_fast_consecutive_batches_do_not_reuse_offset_legs(self):
        # All of these changes fit in the same 30-second search window.
        self.fill("A", 1, 3)
        self.fill("A1", 2, -1)
        self.fill("B", 3, -2)
        self.fill("A", 100, -3)
        self.fill("B", 110, 2)
        self.fill("B", 111, 1)
        self.fill("A1", 120, 1)
        self.fill("B", 125, -1)
        r = self.replay()
        self.assertEqual(r["closed"]["cycles"], 2)
        self.assertEqual(r["coverage"], 100)
        self.assertFalse(r["alerts"])

    def test_consecutive_offsets_then_common_order(self):
        for t, amounts in ((1, (13, -1, -12)), (100, (-2, 20, -18)), (200, (7, 19, -13))):
            for i, size in enumerate(amounts):
                self.fill(("A", "A1", "A2")[i], t + i, size)
        for i, size in enumerate((-8, -4, -1)):
            self.fill("B", 220+i, size)
        r = self.replay()
        self.assertEqual(r["coverage"], 100)
        self.assertFalse(r["alerts"])
        self.assertEqual(r["mirrored"]["count"], 12)
        self.assertEqual(r, self.replay())

    def test_observed_sol_close_with_old_hedges_and_one_unmirrored_add(self):
        # 27 Dec. Times before the last 53s compressed, public IDs removed.
        # Actual prices, quantities and fees, including the two 14.75 exit fills.
        self.api.now = BASE + 200000
        for wallet, ms, qty, px, fee, order in (
            ("A", 10, "1.62", "61.118", ".094060", 1),
            ("B", 5005, "-1.62", "61.122", ".044557", 2),
            ("A1", 10000, ".82", "60.475", ".047109", 3),
            ("B", 12573, "-.82", "60.476", ".022315", 4),
            ("A2", 15000, "12.31", "60.245", ".667454", 5),
            ("B", 17756, "-12.31", "60.244", ".333721", 6),
            ("A2", 60000, "-12.31", "60.150", ".666400", 7),
            ("A2", 95000, "8.16", "60.178", ".441946", 8),
            ("B", 97495, "-8.16", "60.177", ".220969", 9),
            ("A1", 100000, "1.65", "59.965", ".093995", 10),
            ("A", 147448, "-1.62", "60.181", ".092617", 11),
            ("A1", 155404, "-2.47", "60.185", ".141223", 12),
            ("A2", 158915, "-6.64", "60.197", ".359736", 13),
            ("A2", 158915, "-1.52", "60.196", ".082348", 13),
            ("B", 161429, "8.16", "60.225", ".221146", 14),
            ("B", 200000, "9.43", "60.204", ".255475", 15),
            ("B", 200000, "5.32", "60.204", ".144128", 15),
        ):
            self.fill(wallet, ms, qty, px, fee, oid=order)
        r = self.replay()
        self.assertFalse(r["alerts"])
        self.assertEqual(r["all"]["count"], 17)
        self.assertEqual(r["wallets"][0]["count"], 7)
        self.assertEqual(r["mirrored"]["cycles"], 1)
        self.assertEqual(r["mirrored"]["net"], D("-1.564305"))
        self.assertTrue(all(c["end"] and c["net"] is not None for c in r["cycles"]))
        self.assertEqual({c["size"]: (c["status"], D(c["lateQty"])) for c in r["cycles"]},
                         {D("1.62"): ("LATE", D("1.62")), D("2.47"): ("PARTIAL", D(".82")),
                          D("12.31"): ("LATE", D("12.31")), D("8.16"): ("MATCHED", D(0))})
        self.assertEqual(sum(D(f["fee"]) for c in r["cycles"] for f in c["legs"]
                             if f["oid"] == "15"), D(".399603"))
        self.assertEqual(self.replay(), r)
        self.assertFalse(sum(self.added.values()))

    def test_late_partial_reduction_cannot_be_assigned_to_closed_source(self):
        self.fill("A", 1, 3)
        self.fill("B", 30, -3)
        self.fill("A", 100, -3)
        self.fill("B", 50100, 2)
        r = self.replay()
        self.assertEqual(r["all"]["positions"], {"SOL": -1})
        self.assertEqual({c["status"] for c in r["cycles"]}, {"PARTIAL", "UNASSIGNED"})

    def test_same_size_as_two_different_subsets_is_ambiguous(self):
        self.fill("A", 10, 1)
        self.fill("A1", 11, 2)
        self.fill("A2", 12, 3)
        self.fill("B", 30, -3)
        r = self.replay()
        self.assertEqual(r["coverage"], 0)
        self.assertEqual(r["mirrored"]["fees"], 0)
        self.assertEqual(r["wallets"][0]["count"], 1)
        self.assertEqual({c["status"] for c in r["cycles"]}, {"AMBIGUOUS", "UNASSIGNED"})

    def test_closed_pnl_comparison_needs_all_wallets_flat(self):
        self.fill("A", 15, ".82", "60.475", ".047109")
        self.fill("A", 20, "1.65", "59.965", ".093995")
        self.fill("B", 25, "-2.47", "60.20", ".02")
        self.assertEqual(self.replay()["comparison"], [])
        self.fill("A", 50, "-2.47", "60.185", ".141223")["closedPnl"] = ".125229"
        self.fill("B", 60, "2.47", "60.2", ".01")
        r = self.replay()
        comp = r["comparison"][0]
        self.assertEqual(comp["tradeNet"], r["all"]["net"])
        self.assertEqual(comp["difference"], D("-.000029"))
        self.assertEqual(calculator.report(self.book, since=BASE)["comparison"], [])
        self.assertEqual(calculator.report(self.book, source="A")["comparison"], [])

    def test_no_self_hedge_no_cross_coin_or_late_offset(self):
        self.fill("A", 100, 2)
        self.fill("A", 110, -2)
        self.fill("A1", 50000, -2)
        self.fill("A2", 50100, 2, coin="BTC")
        r = self.replay()
        self.assertEqual(r["mirrored"]["count"], 0)
        self.assertEqual(len(r["contracts"]), 2)

    def test_known_start_ignores_initial_lots_and_separates_reversal(self):
        self.fill("A", 10, 3)
        self.fill("B", 20, -4)
        self.fill("A", 100, 2)
        self.fill("A1", 110, 1)
        self.fill("B", 120, -1)

        def replay_session():
            self.replay()
            snapshots = {w.name: live.account_snapshot(self.api("clearinghouseState", w.address, dex=""))
                         for w in CFG.wallets}
            actual = live.compare(CFG, snapshots, True)
            result = since_start(self.book, BASE+50, actual)["rows"][0]
            return actual, result

        actual, row = replay_session()
        self.assertEqual(actual["rows"][0]["delta"], 1)
        self.assertEqual((row["sourceSize"], row["hedgeSize"], row["delta"]), (1, -1, 0))
        self.assertEqual((row["ignored"], row["baseline"]), (5, -4))
        self.fill("A", 200, -7)
        self.fill("B", 300, 2)
        actual, row = replay_session()
        self.assertEqual((row["sourceSize"], row["hedgeSize"], row["delta"]), (-1, 1, 0))
        self.assertEqual(row["ignored"], 0)
        actual["rows"][0]["legs"][0]["size"] = "0"
        self.assertIsNone(since_start(self.book, BASE+50, actual)["rows"][0]["delta"])
        self.assertIn("error", since_start(self.book, self.api.now+1, actual))
        self.assertIn("error", since_start(self.book, BASE+50, dict(actual, fresh=False)))

    def test_legacy_cache_replayed_offline(self):
        self.fill("A", 100, 2)
        self.fill("A1", 102, 1)
        self.fill("B", 130, -3)
        r = self.replay()
        with database.connect(self.path) as db:
            with db:
                cached = json.loads(db.execute("SELECT data FROM reports").fetchone()[0])
                del cached["version"]
                db.execute("UPDATE reports SET data=?", (database.encode(cached),))
                db.execute("DELETE FROM trade_cycles")
            offline = calculator.report(database.load_book(db, CFG))
        self.assertEqual(offline["all"], r["all"])
        self.assertEqual(offline["coverage"], 100)

    def test_bad_split_is_rejected_before_publication(self):
        self.fill("A", 10, 1)
        self.fill("A1", 11, 3)
        self.fill("B", 12, -4, fee=".03")
        self.replay()
        with database.connect(self.path) as db:
            book = matcher.build(CFG, database.journal(db, CFG))
        shared = next(f for f in book["cycles"][0]["legs"] if f["wallet"] == "B")
        shared["fee"] += D(".000001")
        with self.assertRaises(ValueError):
            check_allocations(book["fills"], book["funding"], book["cycles"])

    def test_fast_reentry_does_not_assign_uncertain_hedge_to_previous_cycle(self):
        self.fill("A", 10, 1)
        self.fill("A", 1010, -1)
        self.fill("A", 2510, 1)
        self.fill("B", 2710, -1)
        r = self.replay()
        self.assertEqual(self.links, 0)
        self.assertEqual(r["mirrored"]["count"], 0)
        self.assertEqual([x["status"] for x in r["cycles"]].count("AMBIGUOUS"), 2)
        self.assertIsNotNone(r["cycles"][-1]["end"])

    def test_latency_uses_only_complete_mirrors(self):
        self.fill("A", 5, 1)
        self.fill("B", 605, -1)
        self.fill("A1", 900, 2)
        self.fill("B", 950, -1)
        r = self.replay()
        self.assertEqual(r["latency"], 600)
        self.assertIsNone(calculator.report(self.book, source="A1")["latency"])

    def test_missing_first_receipt_cannot_confirm_flat_or_profit(self):
        self.fill("A", 5, 1)
        self.fill("A", 10, -1, 120)
        self.fill("B", 7, -1)
        self.fill("A1", 20, 2, coin="BTC")
        self.fill("A1", 25, -2, 101, coin="BTC")
        self.replay()
        with database.connect(self.path) as db:
            data = database.journal(db, CFG)
        data["B"]["fills"].clear()
        book = matcher.build(CFG, data)
        r = calculator.report(book)
        self.assertIsNone(r["all"]["net"])
        self.assertIsNone(r["wallets"][0]["net"])
        self.assertIsNone(calculator.report(book, coin="SOL")["all"]["net"])
        self.assertEqual(calculator.report(book, source="A1")["all"]["net"], 2)
        self.assertEqual([c["coin"] for c in r["comparison"]], ["BTC"])
        self.assertEqual(calculator.report(book, coin="BTC")["all"]["net"], 2)

    def test_session_ignores_gaps_outside_main_market(self):
        self.replay()
        self.book["gaps"] = [("A", "other:XYZ")]
        self.assertEqual(since_start(self.book, BASE, {"fresh": True, "rows": []})["rows"], [])

    def test_margin_counts_one_receipt_per_reversal(self):
        legs = [dict(parent="flip", qty="-2", price="50", start="2", leverage=5, historicalEstimate=True),
                dict(parent="flip", qty="-1", price="50", start="0", leverage=5, historicalEstimate=True)]
        result = calculator.margin(legs)
        self.assertEqual(result["historical"], 1)
        self.assertEqual(result["entry"], 10)
        self.assertEqual(result["turnover"], 30)

    def test_order_only_symbol_is_available_to_history_filters(self):
        order = dict(oid=1, coin="ETH", side="B", origSz="3", limitPx="100", orderType="Limit")
        self.api.data["A"]["historicalOrders"].append(dict(order=order, status="canceled", statusTimestamp=BASE+30))
        r = self.replay()
        self.assertEqual(r["coins"], ["ETH"])
        self.assertFalse(r["contracts"])
