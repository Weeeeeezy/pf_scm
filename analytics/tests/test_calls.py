from dataclasses import replace
from decimal import Decimal as D

from analytics import calculator, database, sync
from analytics.tests.fixtures import BASE, CFG, SyncTestCase


class CallTests(SyncTestCase):
    def calls(self, **filters):
        cfg = replace(CFG, call_leader="A")
        _, self.added = sync.sync(self.path, cfg, self.api)
        with database.connect(self.path) as db:
            return calculator.report(database.load_book(db, cfg), **filters)["calls"]

    def setUp(self):
        super().setUp()
        self.api.now = BASE + 200_000
        self.fill = self.api.fill

    def leverage(self, *names):
        self.run_sync()
        with database.connect(self.path) as db, db:
            for name in names:
                wid = db.execute("SELECT id FROM wallets WHERE name=?", (name,)).fetchone()[0]
                database.sample(db, wid, "SOL", BASE, 5, "isolated")

    def test_match_while_source_open_not_hedge_lifetime(self):
        self.fill("A", 100, 1)
        self.fill("B", 110, -1)
        self.fill("A1", 80_000, 3, 60)
        self.fill("A1", 80_100, -1, 200)
        self.fill("A1", 80_200, 1, 70)
        self.fill("A2", 80_300, -1)
        self.fill("A2", 80_400, 2, coin="BTC")
        self.fill("A", 90_000, -1)
        self.fill("A1", 90_000, 6)
        self.fill("A1", 90_010, 2)
        self.leverage("A1")
        calls = self.calls()
        self.assertEqual(calls["positions"], 1)
        self.assertEqual(calls["fills"], 2)
        self.assertEqual(calls["margin"], D(50))
        self.assertEqual([r["addition"] for r in calls["rows"]], [True, False])
        self.assertEqual(self.calls(), calls)
        self.assertFalse(sum(self.added.values()))
        self.assertEqual(self.calls(source="A1", since=BASE+80_100, until=BASE+90_000)["margin"], 14)
        self.assertEqual(self.calls(coin="BTC")["fills"], 0)
        self.assertEqual(self.calls(source="A")["fills"], 0)

    def test_short_call_reversals_and_preexisting_position(self):
        self.fill("A1", 10, 1)
        self.fill("A", 20, 1)
        self.fill("A1", 20, 2)
        self.fill("A", 25, -3)
        self.fill("A1", 30, -5)
        self.fill("A1", 31, 1)
        self.fill("A1", 32, -1)
        self.leverage("A1")
        result = self.calls()
        self.assertEqual([r["qty"] for r in result["rows"]], [-1, -2, 2])
        self.assertEqual(result["margin"], 100)
        self.assertEqual(result["signals"], 2)
        self.assertEqual(result["positions"], 2)

    def test_missing_leverage_never_reduces_the_total_to_zero(self):
        self.fill("A", 1, 5)
        self.fill("A1", 2, 1)
        calls = self.calls()
        self.assertEqual(calls["missing"], 1)
        self.assertIsNone(calls["margin"])
        self.assertEqual(calls["rows"][0]["basis"], "unknown")
        with database.connect(self.path) as db:
            self.assertIsNone(calculator.report(database.load_book(db, CFG))["calls"])

    def test_exclusion_is_independent_of_fills_hedges_and_offline_cache(self):
        self.fill("A", 10, 1)
        self.fill("A1", 15, 2)
        self.fill("A2", 16, 3)
        self.fill("B", 20, -6)
        self.leverage("A1", "A2")
        self.assertEqual(self.calls()["margin"], 100)
        wallets = tuple(replace(w, exclude_from_calls=w.name == "A1") for w in CFG.wallets)
        cfg = replace(CFG, wallets=wallets, call_leader="A")
        with database.connect(self.path) as db:
            report = calculator.report(database.load_book(db, cfg))
        self.assertEqual(report["calls"]["margin"], 60)
        self.assertEqual(report["calls"]["excluded"], ["A1"])
        self.assertEqual(report["all"]["count"], 4)
        self.assertEqual(report["all"]["pumpVolume"], 600)
        self.assertEqual(report["mirrored"]["cycles"], 3)
        self.assertEqual({c["source"] for c in report["cycles"] if c.get("called")}, {"A2"})

    def test_btc_and_excluded_wallet_still_contribute_to_costs_and_pnl(self):
        self.fill("A", 10, 2, 60, ".05")
        self.fill("A1", 15, 1, 60, ".02")
        self.fill("A2", 16, 3, 60, ".07")
        self.fill("B", 20, -6, 60, ".03")
        self.fill("A", 30, -1, 100, ".11", coin="BTC")
        self.fill("B", 31, 1, 101, ".15", coin="BTC")
        self.fill("A", 40, 1, 98, ".12", coin="BTC")
        self.fill("B", 42, -1, 98, ".16", coin="BTC")
        self.api.fund("A1", 50, 1, "-.01")
        self.leverage("A1", "A2")
        before = self.run_sync()
        wallets = tuple(replace(w, exclude_from_calls=w.name == "A1") for w in CFG.wallets)
        cfg = replace(CFG, wallets=wallets, call_leader="A")
        _, added = sync.sync(self.path, cfg, self.api)
        self.assertFalse(sum(added.values()))
        with database.connect(self.path) as db:
            book = database.load_book(db, cfg)
        after = calculator.report(book)
        for key in ("all", "wallets", "mirrored", "contracts", "curve", "other"):
            self.assertEqual(after[key], before[key])
        self.assertEqual(after["all"]["fees"], D(".71"))
        self.assertEqual(after["all"]["funding"], D("-.01"))
        self.assertEqual(after["calls"]["margin"], 36)
        self.assertEqual(calculator.report(book, coin="BTC")["calls"]["fills"], 0)
        self.assertEqual(len(calculator.ledger(book, coin="BTC")), 4)
        self.assertEqual(calculator.report(book, source="A1")["all"]["pumpFees"], D(".02"))
