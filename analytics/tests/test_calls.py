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
        self.fill("A2", 80_350, -2, 80)
        self.fill("A2", 80_360, 1, 70)  # Partial exit on the opposite side.
        self.fill("A2", 80_400, 2, coin="BTC")
        self.fill("A", 90_000, -1)
        self.fill("A1", 90_000, 6)
        self.fill("A1", 90_010, 2)
        self.leverage("A1", "A2")
        calls = self.calls()
        self.assertEqual((calls["positions"], calls["fills"], calls["margin"]), (2, 4, 102))
        self.assertEqual([(r["source"], r["addition"], r["opposite"]) for r in calls["rows"]],
                         [("A2", True, True), ("A2", False, True), ("A1", True, False), ("A1", False, False)])
        signal, = calls["bySignal"]
        self.assertEqual((signal["leader"], signal["coin"], signal["side"]), ("A", "SOL", "long"))
        self.assertEqual((signal["start"], signal["end"]), (BASE+100, BASE+90_000))
        self.assertEqual({r["signal"] for r in calls["rows"]}, {signal["signal"]})
        self.assertEqual((signal["same"]["margin"], signal["opposite"]["margin"], signal["margin"]),
                         (50, 52, 102))
        self.assertEqual({w["name"]: (w["same"]["margin"], w["opposite"]["margin"]) for w in signal["wallets"]},
                         {"A1": (50, 0), "A2": (0, 52)})
        self.assertEqual(self.calls(), calls)
        self.assertFalse(sum(self.added.values()))
        self.assertEqual(self.calls(source="A1", since=BASE+80_100, until=BASE+90_000)["margin"], 14)
        filtered = self.calls(source="A2", since=BASE+80_350, until=BASE+80_360)
        self.assertEqual((filtered["fills"], filtered["margin"]), (1, 32))
        part, = filtered["bySignal"]
        self.assertEqual((part["signal"], part["opposite"]["margin"]), (signal["signal"], 32))
        self.assertEqual([w["name"] for w in part["wallets"]], ["A2"])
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
        self.assertCountEqual([(s["side"], s["margin"]) for s in result["bySignal"]],
                              [("long", 40), ("short", 60)])

    def test_one_follower_position_across_reopened_calls_and_leader_flip(self):
        self.fill("A", 10, 1)
        self.fill("A1", 11, -1, fee=".01")
        self.fill("A", 12, -1)
        self.fill("A1", 13, -2, fee=".02")  # Between calls.
        self.fill("A", 14, 1)
        self.fill("A1", 14, -3, fee=".03")
        self.fill("A", 15, -2)  # The old long ends exactly as a new short begins.
        self.fill("A1", 15, -4, fee=".04")
        self.fill("A", 16, 1)
        self.fill("A", 17, -1)  # A call without any follower entries.
        self.leverage("A1")
        plain = self.run_sync()
        calls = self.calls()
        self.assertEqual((calls["signals"], calls["positions"], calls["fills"]), (3, 1, 3))
        signals = sorted(calls["bySignal"], key=lambda s: s["start"])
        self.assertEqual([(s["start"] - BASE, s["same"]["margin"], s["opposite"]["margin"]) for s in signals],
                         [(10, 0, 20), (14, 0, 60), (15, 80, 0), (17, 0, 0)])
        self.assertIsNone(signals[-1]["end"])
        self.assertEqual(signals[-1]["wallets"], [])
        self.assertEqual(sum(s["margin"] for s in signals), calls["margin"])
        self.assertEqual(len({s["signal"] for s in signals}), 4)
        self.assertEqual([(r["time"] - BASE, r["leaderSide"], r["opposite"]) for r in calls["rows"]],
                         [(15, "short", False), (14, "long", True), (11, "long", True)])
        with database.connect(self.path) as db:
            report = calculator.report(database.load_book(db, replace(CFG, call_leader="A")))
        self.assertEqual(report["all"], plain["all"])
        self.assertEqual(report["callPositions"]["cycles"], 1)
        self.assertEqual(report["callPositions"]["fees"], D(".10"))
        self.assertEqual(self.calls(), calls)
        self.assertFalse(any(self.added.values()))

    def test_same_millisecond_reopen_selects_only_the_active_call(self):
        for qty in (1, -1, -2):
            self.fill("A", 10, qty)
        self.fill("A1", 10, 3)
        self.leverage("A1")
        calls = self.calls()
        row, = calls["rows"]
        self.assertEqual((row["leaderSide"], row["opposite"], row["margin"]), ("short", True, 60))
        self.assertCountEqual([(s["side"], s["margin"]) for s in calls["bySignal"]],
                              [("long", 0), ("short", 60)])

    def test_missing_leverage_never_reduces_the_total_to_zero(self):
        self.fill("A", 1, 5)
        self.fill("A1", 2, 1)
        self.fill("A2", 3, -1)
        self.leverage("A1")
        calls = self.calls()
        self.assertEqual(calls["missing"], 1)
        self.assertIsNone(calls["margin"])
        self.assertEqual(calls["rows"][0]["basis"], "unknown")
        signal, = calls["bySignal"]
        self.assertEqual(signal["same"]["margin"], 20)
        self.assertIsNone(signal["opposite"]["margin"])
        self.assertIsNone(signal["margin"])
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
