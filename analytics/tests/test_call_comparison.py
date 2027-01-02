from dataclasses import replace
from decimal import Decimal as D
import threading
from unittest.mock import patch

from analytics import calculator, database, live, sync
from analytics.collector import PublicAPI
from analytics.config import load_config
from analytics.tests.fixtures import BASE, CFG, SyncTestCase


class CallComparisonTests(SyncTestCase):
    def setUp(self):
        super().setUp()
        # A2 is external and enters opposite to the leader.
        self.cfg = replace(CFG, wallets=CFG.wallets[:3], observers=CFG.wallets[3:], call_leader="A")
        self.api.fill("A", 10, 1, 60, ".01")
        self.api.fill("A1", 12, 1, 60, ".02")
        self.api.fill("B", 15, -2, 60, ".03")
        self.api.fill("A2", 16, "-.4", 70, "1")
        self.api.fill("A2", 16, "-.6", 70, "2")
        self.api.fill("A", 40_000, -1, 61)
        self.api.fill("A1", 40_001, -1, 61)
        self.api.fill("B", 40_002, 2, 61)
        self.api.fill("A2", 40_003, -5, 75)
        self.api.fund("A2", 40_004, -6, "-50")
        self.api.fill("A2", 40_005, 1, 20, coin="BTC")
        self.api.now = BASE + 60_000
        self.monitor = live.Monitor(self.path, self.cfg, threading.Event())

    def sync_report(self, api=None):
        database.initialize(self.path)
        _, self.added = sync.sync(self.path, self.cfg, api or self.api, self.monitor)
        with database.connect(self.path) as db:
            self.book = database.load_book(db, self.cfg)
        return calculator.report(self.book)

    def test_external_only_in_comparison_and_ignored_after_leader_exit(self):
        self.sync_report()
        with database.connect(self.path) as db, db:
            for w in self.cfg.wallets + self.cfg.observers:
                database.sample(db, database.wallet_id(db, self.cfg, w), "SOL", BASE, 2, "isolated")
        report = self.sync_report()
        calls = report["calls"]
        self.assertEqual((calls["margin"], calls["positions"]), (30, 1))
        comp = calls["comparison"]
        self.assertEqual((comp["margin"], comp["accountCount"]), (65, 2))
        self.assertEqual([w["name"] for w in comp["wallets"]], ["A2"])
        self.assertEqual(comp["wallets"][0]["margin"], 35)
        self.assertEqual(len(comp["rows"]), 2)
        signal, = calls["bySignal"]
        self.assertTrue(all(r["opposite"] and r["signal"] == signal["signal"] for r in comp["rows"]))
        self.assertEqual((signal["margin"], signal["opposite"]["margin"]), (30, 0))
        self.assertEqual([w["name"] for w in signal["wallets"]], ["A1"])
        self.assertEqual(report["all"]["fees"], D(".06"))
        self.assertEqual(report["all"]["funding"], 0)
        self.assertEqual(report["all"]["netLoss"], D(".06"))
        self.assertEqual(report["mirrored"]["cycles"], 2)
        self.assertEqual(report["coins"], ["SOL"])
        self.assertNotIn("A2", report["sources"])
        self.assertNotIn("A2", self.monitor.snapshots)
        self.assertEqual(self.monitor.current()["rows"], [])
        self.assertFalse(calculator.ledger(self.book, wallet="A2"))
        self.assertIsNone(calculator.report(self.book, source="A1")["calls"]["comparison"])
        self.assertFalse(calculator.report(self.book, since=BASE+30)["calls"]["comparison"]["fills"])
        self.assertEqual(self.sync_report(), report)
        self.assertFalse(any(self.added.values()))
        with database.connect(self.path) as db:
            stripped = database.load_book(db, replace(self.cfg, observers=()))
        clean = calculator.report(stripped)
        self.assertIsNone(clean["calls"]["comparison"])
        for key in ("all", "wallets", "contracts", "callPositions", "curve", "mirrored"):
            self.assertEqual(report[key], clean[key])

    def test_failed_comparison_does_not_block_own_fills(self):
        def blocked(kind, user, **args):
            if user == self.cfg.observers[0].address:
                raise OSError("no observer data")
            return self.api(kind, user, **args)
        with self.assertLogs("uvicorn.error", level="WARNING"):
            report = self.sync_report(blocked)
        self.assertEqual(report["all"]["count"], 6)
        self.assertEqual(report["calls"]["comparison"]["stale"], ["A2"])
        self.assertIsNone(report["calls"]["comparison"]["margin"])
        self.assertEqual(self.sync_report()["calls"]["comparison"]["stale"], [])
        self.assertFalse(any(self.added.values()))

    def test_observer_cannot_reuse_source_identity(self):
        f = self.path.with_suffix(".toml")
        text = f"""network = "mainnet"
call_leader = "A"
[hedge]
name = "B"
address = "{CFG.wallets[0].address}"
[[sources]]
name = "A"
address = "{CFG.wallets[1].address}"
[[call_observers]]
name = "outside"
address = "{CFG.wallets[2].address}"
"""
        f.write_text(text, encoding="utf-8")
        self.assertEqual(load_config(f).observer_addresses, {"outside": CFG.wallets[2].address})
        f.write_text(text.replace(CFG.wallets[2].address, CFG.wallets[1].address), encoding="utf-8")
        with self.assertRaises(ValueError):
            load_config(f)


class LeverageChangeTests(SyncTestCase):
    def test_successful_changes_survive_restart_and_future_change_cannot_override_history(self):
        address = CFG.wallets[1].address
        def tx(t, factor, asset=1, **values):
            return dict(time=BASE+t, user=address, action=dict(
                type="updateLeverage", asset=asset, leverage=factor, isCross=False), **values)
        data = {"txs": [tx(60, 10), tx(40, 4), tx(35, 7, error="rejected"), tx(30, 8, asset=99), tx(1, 2)]}
        api = PublicAPI(CFG)
        with patch.object(api, "_public", return_value=data):
            changes = api.leverage_changes(address, ["BTC", "SOL"], BASE+55)
        self.assertEqual(changes, [("SOL", BASE+40, 4, "isolated"), ("SOL", BASE+1, 2, "isolated")])
        self.api.fill("A", 34, 1)
        self.api.fill("A", 36, -1)
        self.api.fill("A", 45, 1)
        self.run_sync()
        for i in range(2):
            with database.connect(self.path) as db, db:
                batch = dict(changes=changes, fills=[], funding=[], orders=[], states={}, alerts=[])
                database.save_batch(db, CFG, CFG.wallets[1], batch, self.api.now)
            database.initialize(self.path)
            result = self.run_sync()
            self.assertEqual(result["all"]["pumpMargin"]["entry"], 75)
            self.assertEqual([f["leverage"] for f in self.book["fills"]], [2, 2, 4])
            self.assertTrue(all(f["leverageFromAction"] for f in self.book["fills"]))
            self.assertEqual(self.book["fills"][0]["marginKind"], "estimated")
            with database.connect(self.path) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM leverage_changes").fetchone()[0], 2)
